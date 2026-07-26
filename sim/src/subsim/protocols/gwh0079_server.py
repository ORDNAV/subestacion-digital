"""
Servidor GWH00-79: transporte de la flota de Tarjetas de Escalamiento.

Envuelve `Fleet` en un servicio de red. Toda la lógica de protocolo vive en
`gwh0079.py` y toda la de comportamiento en `gwh0079_fleet.py`; aquí solo hay
transporte y reloj.

--------------------------------------------------------------------------
DOS MODOS DE TRANSPORTE
--------------------------------------------------------------------------

`raw`
    Flujo de bytes puro. Las tramas son de longitud fija —12 bytes uplink,
    8 downlink— así que no hace falta delimitador ni cabecera de longitud.
    Es el modo más fiel al enlace serie de la tarjeta y el más simple de
    consumir desde cualquier lenguaje.

`operator`
    Líneas JSON que imitan el envolvente de la plataforma del operador celular,
    incluida la etiqueta `downlinkData` que menciona la sección 5.4.3 de la
    especificación. Es lo que vería SiNaMed en la realidad: la tarjeta no habla
    con SiNaMed directamente, habla con la plataforma del operador, que reenvía.

El modo `operator` transporta además el RSSI y la latencia, que no caben en la
trama. Por eso es el que debe usar el gateway: sin él se pierde justo la señal
que separa mala cobertura de manipulación.

--------------------------------------------------------------------------
RELOJ
--------------------------------------------------------------------------

`time_factor` acelera el tiempo simulado respecto al de pared. Con 1.0 corre en
tiempo real; con 900.0 un intervalo de reporte de 15 minutos ocurre cada
segundo, que es lo útil para llenar el histórico.

El reloj es explícito y no se deriva de `time.time()` en ningún punto del
modelo: eso es lo que permite reproducir una corrida exactamente.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import math
import random
from dataclasses import dataclass
from typing import Literal

from ..topology import LoadClass, Network, Service
from .gwh0079 import (
    DOWNLINK_FRAME_LEN,
    Division,
    DownlinkFrame,
    FrameLengthError,
    Gwh0079Error,
)
from .gwh0079_fleet import (
    DEFAULT_REPORT_INTERVAL,
    Emission,
    Fleet,
    MeterReading,
    ReadingSource,
)

logger = logging.getLogger(__name__)

DEFAULT_PORT = 20079

TransportMode = Literal["raw", "operator"]


# ──────────────────────────────────────────────────────────────────────────
# Fuente sintética de lecturas
# ──────────────────────────────────────────────────────────────────────────

#: Perfiles diarios normalizados, 24 valores, pico = 1.0.
#:
#: PROVISIONAL. Son formas plausibles por clase de carga, suficientes para
#: ejercitar el servidor de extremo a extremo, pero NO son el modelo de carga
#: definitivo: el real acopla temperatura, día de la semana y estacionalidad, y
#: vive en el simulador de planta. Se marcan aquí para que nadie los confunda
#: con el modelo bueno.
_DAILY_SHAPES: dict[LoadClass, tuple[float, ...]] = {
    LoadClass.RESIDENCIAL_DENSO: (
        0.34, 0.30, 0.28, 0.27, 0.28, 0.34, 0.48, 0.60, 0.55, 0.47, 0.43, 0.42,
        0.45, 0.44, 0.42, 0.44, 0.52, 0.68, 0.88, 1.00, 0.95, 0.80, 0.58, 0.42,
    ),
    LoadClass.RESIDENCIAL_PERIURBANO: (
        0.28, 0.25, 0.23, 0.22, 0.23, 0.31, 0.50, 0.62, 0.52, 0.40, 0.34, 0.32,
        0.34, 0.33, 0.32, 0.35, 0.46, 0.66, 0.90, 1.00, 0.92, 0.74, 0.50, 0.35,
    ),
    LoadClass.COMERCIAL: (
        0.22, 0.20, 0.19, 0.19, 0.20, 0.26, 0.42, 0.66, 0.86, 0.96, 1.00, 0.99,
        0.94, 0.97, 0.99, 0.97, 0.92, 0.85, 0.74, 0.60, 0.45, 0.34, 0.27, 0.24,
    ),
    LoadClass.INDUSTRIAL_LIGERO: (
        0.42, 0.40, 0.39, 0.39, 0.42, 0.58, 0.82, 0.95, 0.99, 1.00, 0.99, 0.94,
        0.88, 0.96, 0.99, 0.97, 0.90, 0.78, 0.64, 0.55, 0.50, 0.47, 0.45, 0.43,
    ),
    LoadClass.INDUSTRIAL: (
        0.62, 0.60, 0.59, 0.59, 0.62, 0.74, 0.90, 0.97, 1.00, 1.00, 0.99, 0.96,
        0.92, 0.97, 1.00, 0.98, 0.94, 0.86, 0.76, 0.71, 0.68, 0.66, 0.64, 0.63,
    ),
}

#: Tensión nominal fase-neutro en baja tensión CFE.
NOMINAL_PHASE_VOLTAGE = 127.0

#: Factor de potencia típico por clase.
_POWER_FACTOR: dict[LoadClass, float] = {
    LoadClass.RESIDENCIAL_DENSO: 0.94,
    LoadClass.RESIDENCIAL_PERIURBANO: 0.93,
    LoadClass.COMERCIAL: 0.90,
    LoadClass.INDUSTRIAL_LIGERO: 0.87,
    LoadClass.INDUSTRIAL: 0.85,
}


class SyntheticReadingSource:
    """
    Fuente de lecturas plausible, para ejercitar el servidor sin planta.

    Se reemplaza por el simulador de planta cuando exista. Cumple
    `ReadingSource`, así que el cambio no toca nada más.
    """

    def __init__(self, interval: dt.timedelta, seed: int = 0) -> None:
        self.interval_hours = interval.total_seconds() / 3600.0
        self._rng = random.Random(seed)

    def read(self, service: Service, ts: dt.datetime) -> MeterReading:
        shape = _DAILY_SHAPES[service.load_class]
        # Interpolación entre horas para que el perfil no tenga escalones.
        hour = ts.hour + ts.minute / 60.0
        lo = shape[int(hour) % 24]
        hi = shape[(int(hour) + 1) % 24]
        factor = lo + (hi - lo) * (hour - int(hour))

        # Fin de semana: la carga comercial e industrial cae; la residencial no.
        if ts.weekday() >= 5 and service.load_class in (
            LoadClass.COMERCIAL, LoadClass.INDUSTRIAL_LIGERO, LoadClass.INDUSTRIAL
        ):
            factor *= 0.55

        kw = service.contracted_kw * factor * self._rng.gauss(1.0, 0.06)
        kw = max(0.0, kw)

        pf = _POWER_FACTOR[service.load_class]
        kvar = kw * math.tan(math.acos(pf))

        phases = 2 if service.meter_technology.value.startswith("BIFASICO") else 1
        phases = 3 if service.meter_technology.value.startswith("TRIFASICO") else phases

        voltage = NOMINAL_PHASE_VOLTAGE * self._rng.gauss(1.0, 0.012)
        p_phase = (kw * 1000.0) / phases
        i_phase = p_phase / (voltage * pf) if voltage > 0 else 0.0

        has_c = phases > 1
        return MeterReading(
            v_a=voltage,
            i_a=i_phase,
            p_a=p_phase,
            v_c=voltage * self._rng.gauss(1.0, 0.004) if has_c else 0.0,
            i_c=i_phase * self._rng.gauss(1.0, 0.05) if has_c else 0.0,
            p_c=p_phase if has_c else 0.0,
            freq_hz=60.0 + self._rng.gauss(0.0, 0.012),
            e_active_delta_kwh=kw * self.interval_hours,
            e_reactive_delta_kvarh=kvar * self.interval_hours,
        )


# ──────────────────────────────────────────────────────────────────────────
# Reloj
# ──────────────────────────────────────────────────────────────────────────


@dataclass
class SimClock:
    """
    Reloj simulado con aceleración configurable.

    No consulta `time.time()` para producir la marca de tiempo del modelo: el
    tiempo simulado avanza en pasos exactos. Eso es lo que hace reproducible una
    corrida — con reloj de pared, dos ejecuciones nunca producirían el mismo
    conjunto de datos.
    """

    start: dt.datetime
    step: dt.timedelta = dt.timedelta(seconds=1)
    time_factor: float = 1.0
    _elapsed: dt.timedelta = dt.timedelta(0)

    def __post_init__(self) -> None:
        if self.time_factor <= 0:
            raise ValueError("time_factor debe ser positivo")

    @property
    def now(self) -> dt.datetime:
        return self.start + self._elapsed

    def advance(self) -> dt.datetime:
        self._elapsed += self.step
        return self.now

    @property
    def wall_delay(self) -> float:
        """Segundos de reloj de pared que debe durar un paso."""
        return self.step.total_seconds() / self.time_factor


# ──────────────────────────────────────────────────────────────────────────
# Servidor
# ──────────────────────────────────────────────────────────────────────────


def encode_operator_envelope(emission: Emission) -> bytes:
    """
    Envolvente JSON de la plataforma del operador celular.

    Lleva la trama en hexadecimal más los metadatos de transporte que no caben
    en ella. Una línea por mensaje, terminada en salto de línea.
    """
    payload = {
        "ts": emission.ts.isoformat(),
        "direction": "uplink",
        "meter_serial": emission.meter_serial,
        "service_id": emission.service_id,
        "hex": emission.hex,
        "checksum_valid": emission.checksum_valid,
        "rssi_dbm": emission.metadata.rssi_dbm,
        "latency_ms": emission.metadata.latency_ms,
    }
    return (json.dumps(payload, separators=(",", ":")) + "\n").encode()


class Gwh0079Server:
    """
    Servidor TCP que emite las tramas de la flota y acepta instrucciones.

    Difunde a todos los clientes conectados. Un cliente lento no bloquea a los
    demás ni al motor de simulación: si su búfer se llena, se le desconecta.
    Es la decisión correcta para telemetría — mejor perder un consumidor que
    frenar la planta entera por su culpa.
    """

    def __init__(
        self,
        network: Network,
        source: ReadingSource | None = None,
        *,
        clock: SimClock | None = None,
        mode: TransportMode = "operator",
        division: Division = Division.VALLE_DE_MEXICO_NORTE,
        report_interval: dt.timedelta = DEFAULT_REPORT_INTERVAL,
        host: str = "0.0.0.0",
        port: int = DEFAULT_PORT,
        max_client_buffer: int = 1 << 20,
    ) -> None:
        self.mode = mode
        self.host = host
        self.port = port
        self.max_client_buffer = max_client_buffer

        self.clock = clock or SimClock(
            start=dt.datetime(2025, 1, 1, tzinfo=dt.timezone(dt.timedelta(hours=-6))),
            step=report_interval,
            time_factor=900.0,
        )
        self.fleet = Fleet(
            network=network,
            source=source or SyntheticReadingSource(report_interval, network.seed),
            division=division,
            report_interval=report_interval,
        )

        self._clients: set[asyncio.StreamWriter] = set()
        self._server: asyncio.Server | None = None
        self._running = False

        self.frames_sent = 0
        self.frames_dropped = 0
        self.downlinks_received = 0

    # ── Ciclo de vida ──

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle_client, self.host, self.port
        )
        self._running = True
        logger.info(
            "Servidor GWH00-79 escuchando en %s:%d, modo %s, %d tarjetas",
            self.host, self.port, self.mode, len(self.fleet.cards),
        )

    async def stop(self) -> None:
        self._running = False
        for writer in list(self._clients):
            writer.close()
        self._clients.clear()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def run(self, until: dt.datetime | None = None) -> None:
        """Bucle principal: avanza el reloj, emite tramas y difunde."""
        if self._server is None:
            await self.start()

        while self._running:
            ts = self.clock.now
            if until is not None and ts >= until:
                break

            for emission in self.fleet.step(ts):
                await self._broadcast(emission)

            self.clock.advance()
            await asyncio.sleep(self.clock.wall_delay)

    # ── Difusión ──

    async def _broadcast(self, emission: Emission) -> None:
        data = (
            emission.raw
            if self.mode == "raw"
            else encode_operator_envelope(emission)
        )
        for writer in list(self._clients):
            try:
                if writer.transport.get_write_buffer_size() > self.max_client_buffer:
                    logger.warning("Cliente lento desconectado: búfer excedido")
                    self._drop_client(writer)
                    self.frames_dropped += 1
                    continue
                writer.write(data)
                await writer.drain()
                self.frames_sent += 1
            except (ConnectionResetError, BrokenPipeError):
                self._drop_client(writer)

    def _drop_client(self, writer: asyncio.StreamWriter) -> None:
        self._clients.discard(writer)
        try:
            writer.close()
        except Exception:  # pragma: no cover - cierre best effort
            pass

    # ── Clientes ──

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = writer.get_extra_info("peername")
        self._clients.add(writer)
        logger.info("Cliente conectado: %s", peer)

        try:
            while self._running:
                # Las instrucciones son de longitud fija: se leen exactamente
                # 8 bytes, sin necesidad de delimitador.
                raw = await reader.readexactly(DOWNLINK_FRAME_LEN)
                await self._handle_downlink(raw, writer)
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass
        except Exception:
            logger.exception("Error atendiendo al cliente %s", peer)
        finally:
            self._drop_client(writer)
            logger.info("Cliente desconectado: %s", peer)

    async def _handle_downlink(self, raw: bytes, writer: asyncio.StreamWriter) -> None:
        """
        Procesa una instrucción entrante.

        Una instrucción malformada se registra y se descarta sin cerrar la
        conexión: un cliente que manda basura no debe poder tirar el canal de
        los demás.
        """
        self.downlinks_received += 1
        try:
            frame = DownlinkFrame.from_bytes(raw)
        except (FrameLengthError, Gwh0079Error, ValueError) as exc:
            logger.warning("Instrucción descartada (%s): %s", exc, raw.hex(" ").upper())
            return

        for response in self.fleet.dispatch(frame):
            emission = Emission(
                ts=self.clock.now,
                service_id=frame.payload.decode("ascii", errors="replace"),
                meter_serial=frame.payload.decode("ascii", errors="replace"),
                frame=response,
                raw=response.to_bytes(),
                metadata=_synthetic_ack_metadata(),
            )
            data = (
                emission.raw
                if self.mode == "raw"
                else encode_operator_envelope(emission)
            )
            writer.write(data)
            await writer.drain()

    # ── Diagnóstico ──

    def status(self) -> dict[str, object]:
        health = self.fleet.health_snapshot()
        return {
            "sim_time": self.clock.now.isoformat(),
            "time_factor": self.clock.time_factor,
            "mode": self.mode,
            "clients": len(self._clients),
            "cards": len(self.fleet.cards),
            "frames_sent": self.frames_sent,
            "frames_dropped": self.frames_dropped,
            "downlinks_received": self.downlinks_received,
            "links_online": sum(1 for h in health if h.state.value == "online"),
            "links_degraded": sum(1 for h in health if h.state.value == "degraded"),
            "links_offline": sum(1 for h in health if h.state.value == "offline"),
            "checksum_errors": sum(h.checksum_errors for h in health),
        }


def _synthetic_ack_metadata():
    from .gwh0079_fleet import NOMINAL_RSSI_DBM, TransportMetadata

    return TransportMetadata(
        rssi_dbm=NOMINAL_RSSI_DBM, latency_ms=250.0, delivered=True, corrupted=False
    )


__all__ = [
    "DEFAULT_PORT",
    "NOMINAL_PHASE_VOLTAGE",
    "Gwh0079Server",
    "SimClock",
    "SyntheticReadingSource",
    "TransportMode",
    "encode_operator_envelope",
]


async def _main() -> None:  # pragma: no cover
    """Punto de entrada para `python -m subsim.protocols.gwh0079_server`."""
    import os

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    from ..topology import build_network

    start = dt.datetime.fromisoformat(
        os.environ.get("SIM_START", "2025-01-01T00:00:00-06:00")
    )
    server = Gwh0079Server(
        build_network(),
        mode=os.environ.get("SIM_MODE", "operator"),  # type: ignore[arg-type]
        host=os.environ.get("SIM_HOST", "0.0.0.0"),
        port=int(os.environ.get("SIM_PORT", DEFAULT_PORT)),
        clock=SimClock(
            start=start,
            step=DEFAULT_REPORT_INTERVAL,
            time_factor=float(os.environ.get("SIM_TIME_FACTOR", "900")),
        ),
    )
    await server.run()


if __name__ == "__main__":  # pragma: no cover
    asyncio.run(_main())
