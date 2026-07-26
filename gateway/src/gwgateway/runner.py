"""
Gateway: consume el flujo GWH00-79 y publica en MQTT según el contrato.

    servidor GWH00-79  --TCP/JSON-->  gateway  --MQTT-->  visualizador web

El gateway es el único punto donde el vocabulario de la especificación CFE se
traduce al del contrato. Todo lo que sabe de tramas de 12 bytes muere aquí.

--------------------------------------------------------------------------
UNA CONEXIÓN MQTT POR SUBESTACIÓN
--------------------------------------------------------------------------

El Last Will and Testament es una propiedad **de la conexión**, no del mensaje:
un cliente MQTT solo puede registrar un testamento. Como el contrato define un
`death` por subestación, un único cliente no podría cumplirlo — si el gateway
muriese, el broker publicaría la muerte de una subestación y dejaría a la otra
figurando viva para siempre.

Por eso hay un cliente por subestación, cada uno con su propio testamento. Es
el mismo modelo que usa Sparkplug B con sus Edge Nodes. El costo es un par de
conexiones TCP; el beneficio es que el estado de vida que ve el visualizador es
correcto incluso ante una caída abrupta.

Los canales sin subestación —el crudo y el estado del sistema— salen por el
cliente de la primera subestación, que actúa como primario.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiomqtt

from .translate import Message, Translator

# El gateway reutiliza el codec y la topología del simulador.
_SIM_SRC = Path(__file__).resolve().parents[3] / "sim" / "src"
if str(_SIM_SRC) not in sys.path:  # pragma: no cover
    sys.path.insert(0, str(_SIM_SRC))

from subsim.protocols.gwh0079 import (  # noqa: E402
    ChecksumError,
    Gwh0079Error,
    UplinkFrame,
)
from subsim.topology import build_network  # noqa: E402

logger = logging.getLogger(__name__)

DEFAULT_BROKER_HOST = "localhost"
DEFAULT_BROKER_PORT = 1883
DEFAULT_SOURCE_HOST = "localhost"
DEFAULT_SOURCE_PORT = 20079

#: Cada cuánto se republica la salud de los enlaces. El contrato la define como
#: retenida y con latido; sin el latido, un enlace que nunca cambia de estado
#: no volvería a anunciarse jamás.
HEALTH_HEARTBEAT = dt.timedelta(minutes=5)


# ──────────────────────────────────────────────────────────────────────────
# Decodificación del envolvente
# ──────────────────────────────────────────────────────────────────────────


def decode_envelope(line: bytes) -> dict[str, Any] | None:
    """
    Convierte una línea del operador en un envolvente enriquecido.

    Añade la clave `decoded` con la interpretación de la trama. Una trama con
    checksum inválido NO se descarta: se marca y se deja pasar, porque el canal
    crudo existe precisamente para exhibirla. Descartarla aquí borraría la
    evidencia de manipulación antes de que nadie la viera.
    """
    try:
        envelope = json.loads(line)
    except json.JSONDecodeError:
        logger.warning("Línea no es JSON válido, descartada: %r", line[:80])
        return None

    if "hex" not in envelope:
        logger.warning("Envolvente sin campo `hex`, descartado")
        return None

    try:
        raw = bytes.fromhex(envelope["hex"].replace(" ", ""))
    except ValueError:
        envelope["checksum_valid"] = False
        envelope["decode_error"] = "hex_invalido"
        return envelope

    try:
        frame = UplinkFrame.from_bytes(raw)
    except ChecksumError as exc:
        envelope["checksum_valid"] = False
        envelope["decode_error"] = (
            f"checksum: esperado 0x{exc.expected:02X}, recibido 0x{exc.received:02X}"
        )
        return envelope
    except (Gwh0079Error, ValueError) as exc:
        envelope["checksum_valid"] = False
        envelope["decode_error"] = str(exc)
        return envelope

    envelope["checksum_valid"] = True
    envelope["decoded"] = frame.decoded
    return envelope


# ──────────────────────────────────────────────────────────────────────────
# Publicación
# ──────────────────────────────────────────────────────────────────────────


def substation_of_topic(topic: str) -> str | None:
    """
    Extrae la subestación del tópico.

    Estructura: `sdt/v1/{division}/{substation}/...`. Los canales `raw` y
    `system` no tienen subestación y devuelven None.
    """
    parts = topic.split("/")
    if len(parts) < 4:
        return None
    if parts[2] == "system" or parts[3] in ("raw", "system"):
        return None
    return parts[3]


class MqttFanout:
    """
    Un cliente MQTT por subestación, cada uno con su propio testamento.

    Enruta cada mensaje al cliente que corresponde a su subestación. Los
    mensajes sin subestación salen por el cliente primario.
    """

    def __init__(
        self,
        translator: Translator,
        host: str = DEFAULT_BROKER_HOST,
        port: int = DEFAULT_BROKER_PORT,
    ) -> None:
        self.translator = translator
        self.host = host
        self.port = port
        self.substations = translator.topics.substation_ids()
        if not self.substations:
            raise ValueError("La topología no tiene subestaciones")
        self._clients: dict[str, aiomqtt.Client] = {}
        self._stack: contextlib.AsyncExitStack | None = None
        self.published = 0

    @property
    def primary(self) -> str:
        return self.substations[0]

    async def __aenter__(self) -> MqttFanout:
        self._stack = contextlib.AsyncExitStack()
        await self._stack.__aenter__()

        for substation in self.substations:
            death = self.translator.death(substation, reason="lwt")
            client = aiomqtt.Client(
                hostname=self.host,
                port=self.port,
                identifier=f"gw-gwh0079-{substation}",
                will=aiomqtt.Will(
                    topic=death.topic,
                    payload=json.dumps(death.payload).encode(),
                    qos=death.qos,
                    retain=death.retain,
                ),
            )
            await self._stack.enter_async_context(client)
            self._clients[substation] = client

        # El nacimiento se publica después de registrar el testamento: así
        # nunca existe una ventana en la que el publicador figure vivo sin
        # tener quién anuncie su muerte.
        for substation in self.substations:
            await self.publish(self.translator.birth(substation))

        logger.info(
            "Gateway conectado a %s:%d con %d publicadores",
            self.host, self.port, len(self._clients),
        )
        return self

    async def __aexit__(self, *exc: object) -> None:
        # Despedida ordenada: se publica la muerte explícita antes de cerrar,
        # para que el estado quede correcto también cuando el apagado es limpio.
        with contextlib.suppress(Exception):
            for substation in self.substations:
                await self.publish(self.translator.death(substation, reason="shutdown"))
        if self._stack is not None:
            await self._stack.__aexit__(*exc)
        self._clients.clear()

    async def publish(self, message: Message) -> None:
        substation = substation_of_topic(message.topic) or self.primary
        client = self._clients.get(substation) or self._clients[self.primary]
        await client.publish(
            message.topic,
            payload=json.dumps(message.payload, separators=(",", ":")).encode(),
            qos=message.qos,
            retain=message.retain,
        )
        self.published += 1

    async def publish_all(self, messages: list[Message]) -> None:
        for message in messages:
            await self.publish(message)


# ──────────────────────────────────────────────────────────────────────────
# Pipeline
# ──────────────────────────────────────────────────────────────────────────


@dataclass
class GatewayStats:
    lines_read: int = 0
    frames_decoded: int = 0
    checksum_failures: int = 0
    samples_published: int = 0
    messages_published: int = 0


class Gateway:
    """Conecta el servidor GWH00-79 con el broker MQTT."""

    def __init__(
        self,
        network=None,
        *,
        source_host: str = DEFAULT_SOURCE_HOST,
        source_port: int = DEFAULT_SOURCE_PORT,
        broker_host: str = DEFAULT_BROKER_HOST,
        broker_port: int = DEFAULT_BROKER_PORT,
    ) -> None:
        self.network = network if network is not None else build_network()
        self.translator = Translator(self.network)
        self.source_host = source_host
        self.source_port = source_port
        self.broker_host = broker_host
        self.broker_port = broker_port
        self.stats = GatewayStats()
        self._running = False

    async def run(self, max_lines: int | None = None) -> GatewayStats:
        """
        Bucle principal. `max_lines` acota la corrida, para pruebas.
        """
        self._running = True
        async with MqttFanout(
            self.translator, self.broker_host, self.broker_port
        ) as fanout:
            reader, writer = await asyncio.open_connection(
                self.source_host, self.source_port
            )
            logger.info(
                "Gateway leyendo de %s:%d", self.source_host, self.source_port
            )
            try:
                while self._running:
                    if max_lines is not None and self.stats.lines_read >= max_lines:
                        break
                    line = await reader.readline()
                    if not line:
                        break
                    self.stats.lines_read += 1

                    envelope = decode_envelope(line)
                    if envelope is None:
                        continue
                    if envelope.get("checksum_valid"):
                        self.stats.frames_decoded += 1
                    else:
                        self.stats.checksum_failures += 1

                    messages = self.translator.on_frame(envelope)
                    await fanout.publish_all(messages)
                    self.stats.samples_published += sum(
                        1 for m in messages if m.topic.endswith("/telemetry")
                    )
            finally:
                # Lo que quedó a medio fusionar se publica igual, marcado como
                # incompleto. Perder muestras en el apagado sesgaría el
                # histórico justo en los bordes de cada corrida.
                await fanout.publish_all(self.translator.flush())
                self.stats.messages_published = fanout.published
                writer.close()
                with contextlib.suppress(Exception):
                    await writer.wait_closed()

        return self.stats

    def stop(self) -> None:
        self._running = False


async def main() -> None:  # pragma: no cover
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    import os

    gateway = Gateway(
        source_host=os.environ.get("SOURCE_HOST", DEFAULT_SOURCE_HOST),
        source_port=int(os.environ.get("SOURCE_PORT", DEFAULT_SOURCE_PORT)),
        broker_host=os.environ.get("BROKER_HOST", DEFAULT_BROKER_HOST),
        broker_port=int(os.environ.get("BROKER_PORT", DEFAULT_BROKER_PORT)),
    )
    stats = await gateway.run()
    logger.info("Gateway terminado: %s", stats)


if __name__ == "__main__":  # pragma: no cover
    asyncio.run(main())


__all__ = [
    "Gateway",
    "GatewayStats",
    "MqttFanout",
    "decode_envelope",
    "substation_of_topic",
]
