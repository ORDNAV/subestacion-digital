"""
Traducción de tramas GWH00-79 a los mensajes del contrato MQTT.

Lógica pura, sin red: entra una emisión decodificada, sale un `(tópico, payload,
qos, retain)`. Todo lo que pueda fallar en el mapeo se prueba sin broker.

--------------------------------------------------------------------------
POR QUÉ SE FUSIONAN LAS TRAMAS
--------------------------------------------------------------------------

Una ráfaga de una tarjeta son tres tramas —Estado 2 (energía), Estado 3 (fase A)
y Estado 4 (fase C)— que describen **la misma muestra del mismo servicio en el
mismo instante**. El esquema `ServiceSample` del contrato tiene todos esos
campos en un solo objeto, así que publicarlas por separado obligaría al
visualizador a reensamblarlas: tres mensajes parciales, tres renders, y la
carga de correlacionar por (servicio, ts) empujada al cliente.

El gateway las fusiona. Reduce el volumen de mensajes a un tercio y entrega
muestras completas.

El costo es que hay que esperar: las tramas de una ráfaga llegan seguidas pero
no simultáneas. El fusionador cierra una muestra cuando llega una trama de otro
instante para el mismo servicio, cuando vence un plazo, o cuando el búfer se
llena. Ninguna muestra se queda dentro indefinidamente.

--------------------------------------------------------------------------
MUESTRAS PARCIALES
--------------------------------------------------------------------------

Si se pierde una trama de la ráfaga, la muestra sale incompleta. Los campos
ausentes se **omiten**, nunca se envían en cero, y la muestra se marca
`quality: uncertain`.

Esto es deliberado y aparece también en el contrato REST: distinguir "sin dato"
de "cero" es la diferencia entre un balance energético correcto y uno que acusa
de robo a un medidor que solo tuvo mala cobertura.
"""

from __future__ import annotations

import datetime as dt
import itertools
from dataclasses import dataclass, field
from typing import Any, Iterator

CONTRACT_VERSION = "1.1.0"

#: Prefijo de los tópicos. Subestación Digital Telemetría.
TOPIC_ROOT = "sdt"
TOPIC_VERSION = "v1"

#: Plazo máximo que una muestra puede esperar a completarse antes de publicarse
#: tal como esté. Generoso frente al tiempo entre tramas de una ráfaga, pero muy
#: por debajo del intervalo de reporte.
COALESCE_TIMEOUT = dt.timedelta(seconds=90)

#: Tope de muestras abiertas. Protege contra un flujo con marcas de tiempo
#: erráticas, que de otro modo haría crecer el búfer sin límite.
MAX_OPEN_SAMPLES = 4096


class Quality:
    """Semántica OPC UA, tal como la declara el contrato."""

    GOOD = "good"
    UNCERTAIN = "uncertain"
    BAD = "bad"
    STALE = "stale"


@dataclass(frozen=True, slots=True)
class Message:
    """Un mensaje listo para publicar."""

    topic: str
    payload: dict[str, Any]
    qos: int = 0
    retain: bool = False


# ──────────────────────────────────────────────────────────────────────────
# Tópicos
# ──────────────────────────────────────────────────────────────────────────


def division_slug(division_name: str) -> str:
    """
    `VALLE_DE_MEXICO_NORTE` -> `valle-de-mexico-norte`.

    El contrato exige minúsculas con guiones para que el nivel del tópico sea
    legible y estable.
    """
    return division_name.lower().replace("_", "-")


class TopicBuilder:
    """
    Construye tópicos a partir de la topología.

    Los niveles usan los mismos identificadores que la API REST, de modo que un
    id obtenido por REST se convierte en tópico sin traducción. Esa simetría es
    lo que permite al visualizador suscribirse a lo que acaba de cargar.
    """

    def __init__(self, network, division_name: str = "VALLE_DE_MEXICO_NORTE") -> None:
        self.division = division_slug(division_name)
        self._service_path: dict[str, tuple[str, str, str]] = {}
        self._transformer_path: dict[str, tuple[str, str]] = {}

        feeder_to_substation = {f.id: f.substation_id for f in network.feeders}
        for transformer in network.transformers:
            substation = feeder_to_substation[transformer.feeder_id]
            self._transformer_path[transformer.id] = (
                substation,
                transformer.feeder_id,
            )
        for service in network.services:
            substation, feeder = self._transformer_path[service.transformer_id]
            self._service_path[service.id] = (
                substation,
                feeder,
                service.transformer_id,
            )

    @property
    def _base(self) -> str:
        return f"{TOPIC_ROOT}/{TOPIC_VERSION}/{self.division}"

    def service(self, service_id: str, channel: str) -> str:
        substation, feeder, transformer = self._service_path[service_id]
        return f"{self._base}/{substation}/{feeder}/{transformer}/{service_id}/{channel}"

    def transformer(self, transformer_id: str, channel: str) -> str:
        substation, feeder = self._transformer_path[transformer_id]
        return f"{self._base}/{substation}/{feeder}/{transformer_id}/{channel}"

    def substation(self, substation_id: str, channel: str) -> str:
        return f"{self._base}/{substation_id}/{channel}"

    def raw(self) -> str:
        return f"{self._base}/raw/gwh0079"

    def system_status(self) -> str:
        return f"{TOPIC_ROOT}/{TOPIC_VERSION}/system/status"

    def substation_ids(self) -> list[str]:
        return sorted({s for s, _ in self._transformer_path.values()})

    def transformer_of(self, service_id: str) -> str:
        return self._service_path[service_id][2]


# ──────────────────────────────────────────────────────────────────────────
# Fusión de ráfagas
# ──────────────────────────────────────────────────────────────────────────


@dataclass
class PartialSample:
    """Muestra en construcción, a la espera de las tramas que faltan."""

    service_id: str
    meter_serial: str
    ts: dt.datetime
    opened_at: dt.datetime
    fields: dict[str, Any] = field(default_factory=dict)
    states: set[int] = field(default_factory=set)
    rssi_dbm: float | None = None
    latency_ms: float | None = None
    #: Estados esperados en una ráfaga completa de esta tarjeta.
    expected_states: frozenset[int] = frozenset({2, 3})

    @property
    def is_complete(self) -> bool:
        return self.expected_states <= self.states

    @property
    def quality(self) -> str:
        return Quality.GOOD if self.is_complete else Quality.UNCERTAIN


class BurstCoalescer:
    """
    Reúne las tramas de una ráfaga en una sola muestra.

    Mantiene una muestra abierta por servicio. Se cierra cuando llega una trama
    de otro instante para ese servicio, cuando vence `timeout`, o cuando el
    número de muestras abiertas supera el tope.
    """

    def __init__(
        self,
        timeout: dt.timedelta = COALESCE_TIMEOUT,
        max_open: int = MAX_OPEN_SAMPLES,
    ) -> None:
        self.timeout = timeout
        self.max_open = max_open
        self._open: dict[str, PartialSample] = {}

    def offer(
        self,
        service_id: str,
        meter_serial: str,
        ts: dt.datetime,
        state: int,
        fields: dict[str, Any],
        expected_states: frozenset[int],
        rssi_dbm: float | None = None,
        latency_ms: float | None = None,
    ) -> Iterator[PartialSample]:
        """
        Añade una trama. Emite las muestras que hayan quedado cerradas.

        Devuelve un iterador en vez de un valor único porque una sola trama
        puede cerrar la muestra anterior de ese servicio *y* además desalojar
        muestras vencidas de otros servicios.
        """
        previous = self._open.get(service_id)
        if previous is not None and previous.ts != ts:
            del self._open[service_id]
            yield previous
            previous = None

        if previous is None:
            previous = PartialSample(
                service_id=service_id,
                meter_serial=meter_serial,
                ts=ts,
                opened_at=ts,
                expected_states=expected_states,
            )
            self._open[service_id] = previous

        previous.fields.update(fields)
        previous.states.add(state)
        if rssi_dbm is not None:
            previous.rssi_dbm = rssi_dbm
        if latency_ms is not None:
            previous.latency_ms = latency_ms

        if previous.is_complete:
            del self._open[service_id]
            yield previous

        yield from self._evict(ts)

    def _evict(self, now: dt.datetime) -> Iterator[PartialSample]:
        """Desaloja muestras vencidas o excedentes."""
        vencidas = [
            sid
            for sid, sample in self._open.items()
            if now - sample.opened_at > self.timeout
        ]
        for sid in vencidas:
            yield self._open.pop(sid)

        # Si aún se excede el tope, se desalojan las más antiguas. Perder la
        # muestra más vieja es preferible a crecer sin límite ante un flujo con
        # marcas de tiempo erráticas.
        while len(self._open) > self.max_open:
            sid = min(self._open, key=lambda k: self._open[k].opened_at)
            yield self._open.pop(sid)

    def drain(self) -> Iterator[PartialSample]:
        """Cierra todo lo pendiente. Para el apagado ordenado."""
        for sample in list(self._open.values()):
            yield sample
        self._open.clear()

    @property
    def open_count(self) -> int:
        return len(self._open)


# ──────────────────────────────────────────────────────────────────────────
# Traductor
# ──────────────────────────────────────────────────────────────────────────

#: Estados de una ráfaga según el número de fases del medidor.
#: Los monofásicos no emiten el Estado 4, así que esperarlo los dejaría
#: eternamente incompletos y marcaría toda su telemetría como `uncertain`.
_EXPECTED_BY_PHASES: dict[int, frozenset[int]] = {
    1: frozenset({2, 3}),
    2: frozenset({2, 3, 4}),
    3: frozenset({2, 3, 4}),
}


class Translator:
    """
    Convierte emisiones GWH00-79 en mensajes del contrato.

    Es el único punto donde el vocabulario de la especificación CFE se traduce
    al del visualizador. Concentrarlo aquí significa que un cambio de la
    especificación no se filtra al resto del sistema.
    """

    def __init__(self, network, division_name: str = "VALLE_DE_MEXICO_NORTE") -> None:
        self.network = network
        self.topics = TopicBuilder(network, division_name)
        self.coalescer = BurstCoalescer()
        self._seq = itertools.count(1)
        self._phases = {
            s.id: _phase_count(s.meter_technology.value) for s in network.services
        }

    # ── Telemetría ──

    def on_frame(self, envelope: dict[str, Any]) -> list[Message]:
        """
        Procesa una línea del envolvente del operador.

        Publica siempre al canal crudo —incluidas las tramas con checksum
        inválido, que es justamente lo que ese canal existe para mostrar— y
        además alimenta el fusionador cuando la trama es válida.
        """
        messages = [self._raw_message(envelope)]

        if not envelope.get("checksum_valid", False):
            return messages

        decoded = envelope.get("decoded") or {}
        state = _state_number(decoded.get("state"))
        if state is None or not decoded.get("verified", False):
            return messages

        service_id = envelope["service_id"]
        ts = dt.datetime.fromisoformat(envelope["ts"])
        fields = _map_fields(state, decoded)

        # El Estado 1 solo confirma identidad; no aporta medición y no debe
        # abrir ni cerrar una muestra.
        if state == 1:
            return messages

        expected = _EXPECTED_BY_PHASES[self._phases.get(service_id, 2)]
        for sample in self.coalescer.offer(
            service_id=service_id,
            meter_serial=envelope["meter_serial"],
            ts=ts,
            state=state,
            fields=fields,
            expected_states=expected,
            rssi_dbm=envelope.get("rssi_dbm"),
            latency_ms=envelope.get("latency_ms"),
        ):
            messages.append(self._service_message(sample))

        return messages

    def flush(self) -> list[Message]:
        """Cierra y publica las muestras pendientes."""
        return [self._service_message(s) for s in self.coalescer.drain()]

    def _service_message(self, sample: PartialSample) -> Message:
        payload: dict[str, Any] = {
            "ts": sample.ts.isoformat(),
            "ingested_ts": dt.datetime.now(dt.timezone.utc).isoformat(),
            "seq": next(self._seq),
            "asset_id": sample.service_id,
            "quality": sample.quality,
            "meter_serial": sample.meter_serial,
            # Estado ancla de la ráfaga. `frame_states` lleva el detalle.
            "frame_state": 2,
            "frame_states": sorted(sample.states),
        }
        if sample.rssi_dbm is not None:
            payload["rssi_dbm"] = sample.rssi_dbm
        # Los campos ausentes se omiten, nunca se rellenan con cero.
        payload.update(sample.fields)

        return Message(
            topic=self.topics.service(sample.service_id, "telemetry"),
            payload=payload,
            qos=0,
            retain=False,
        )

    def _raw_message(self, envelope: dict[str, Any]) -> Message:
        payload = {
            "ts": envelope["ts"],
            "direction": envelope.get("direction", "uplink"),
            "meter_serial": envelope.get("meter_serial"),
            "hex": envelope["hex"],
            "checksum_valid": envelope.get("checksum_valid", False),
        }
        if envelope.get("decode_error"):
            payload["decode_error"] = envelope["decode_error"]
        return Message(topic=self.topics.raw(), payload=payload, qos=0, retain=False)

    # ── Salud ──

    def link_health(self, health) -> Message:
        """
        Estado del enlace. Retenido: el último estado conocido siempre debe
        existir para un suscriptor que acaba de conectarse.
        """
        payload = {
            "ts": dt.datetime.now(dt.timezone.utc).isoformat(),
            "service_id": health.service_id,
            "meter_serial": health.meter_serial,
            "state": health.state.value,
            "frame_loss_pct": health.frame_loss_pct,
            "checksum_errors_1h": health.checksum_errors,
            "consecutive_misses": health.consecutive_misses,
            "diagnosis_hint": health.diagnosis_hint.value,
        }
        if health.last_rssi_dbm is not None:
            payload["rssi_dbm"] = health.last_rssi_dbm
        if health.last_good_frame is not None:
            payload["last_good_frame"] = health.last_good_frame.isoformat()

        return Message(
            topic=self.topics.service(health.service_id, "health"),
            payload=payload,
            qos=1,
            retain=True,
        )

    # ── Ciclo de vida ──

    def birth(self, substation_id: str) -> Message:
        """
        Anuncio de nacimiento, retenido.

        Declara qué métricas se compromete a publicar este publicador, de modo
        que un cliente nuevo sepa qué esperar sin sondear ni adivinar.
        """
        payload = {
            "ts": dt.datetime.now(dt.timezone.utc).isoformat(),
            "publisher_id": f"gateway-gwh0079:{substation_id}",
            "scenario_id": self.network.scenario_id,
            "seed": self.network.seed,
            "contract_version": CONTRACT_VERSION,
            "metrics": [
                {"key": k, "unit": u, "asset_type": "service"}
                for k, u in _SERVICE_METRICS
            ],
        }
        return Message(
            topic=self.topics.substation(substation_id, "birth"),
            payload=payload,
            qos=1,
            retain=True,
        )

    def death(self, substation_id: str, reason: str = "lwt") -> Message:
        """
        Testamento. Se registra como Last Will and Testament al conectar, así
        que el broker lo publica si el gateway muere sin despedirse.
        """
        payload = {
            "ts": dt.datetime.now(dt.timezone.utc).isoformat(),
            "publisher_id": f"gateway-gwh0079:{substation_id}",
            "reason": reason,
        }
        return Message(
            topic=self.topics.substation(substation_id, "death"),
            payload=payload,
            qos=1,
            retain=True,
        )

    def system_status(self, status: str, sim_time: str, time_factor: float) -> Message:
        payload = {
            "ts": dt.datetime.now(dt.timezone.utc).isoformat(),
            "status": status,
            "sim_time": sim_time,
            "time_factor": time_factor,
            "scenario_id": self.network.scenario_id,
            "seed": self.network.seed,
            "contract_version": CONTRACT_VERSION,
        }
        return Message(
            topic=self.topics.system_status(), payload=payload, qos=1, retain=True
        )


# ──────────────────────────────────────────────────────────────────────────
# Mapeo de campos
# ──────────────────────────────────────────────────────────────────────────

_SERVICE_METRICS: tuple[tuple[str, str], ...] = (
    ("e_active_kwh", "kWh"),
    ("e_reactive_kvarh", "kvarh"),
    ("v_a", "V"),
    ("i_a", "A"),
    ("p_a", "W"),
    ("v_c", "V"),
    ("i_c", "A"),
    ("p_c", "W"),
    ("rssi_dbm", "dBm"),
)

_STATE_NUMBERS = {
    "IDENTIFICACION_MEDIDOR": 1,
    "LECTURA_ACUMULADA": 2,
    "MEDICION_FASE_A": 3,
    "MEDICION_FASE_C": 4,
}


def _state_number(name: str | None) -> int | None:
    return _STATE_NUMBERS.get(name) if name else None


def _phase_count(technology: str) -> int:
    if technology.startswith("MONOFASICO"):
        return 1
    if technology.startswith("TRIFASICO"):
        return 3
    return 2


def _map_fields(state: int, decoded: dict[str, Any]) -> dict[str, Any]:
    """
    Extrae los campos del contrato que aporta cada estado.

    Solo se copian claves presentes: una clave ausente en `decoded` no debe
    aparecer en el payload, ni siquiera como `null`.
    """
    if state == 2:
        keys = ("e_active_kwh", "e_reactive_kvarh")
    elif state == 3:
        keys = ("v_a", "i_a", "p_a")
    elif state == 4:
        keys = ("v_c", "i_c", "p_c")
    else:
        return {}
    return {k: decoded[k] for k in keys if k in decoded}


__all__ = [
    "COALESCE_TIMEOUT",
    "CONTRACT_VERSION",
    "BurstCoalescer",
    "Message",
    "PartialSample",
    "Quality",
    "TopicBuilder",
    "Translator",
    "division_slug",
]
