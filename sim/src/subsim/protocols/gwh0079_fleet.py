"""
Flota de Tarjetas de Escalamiento GWH00-79.

Lógica pura, sin E/S: dada una fuente de lecturas y un reloj, produce las tramas
que emitiría una flota real de tarjetas. El servidor de red (`gwh0079_server.py`)
solo la envuelve en un transporte.

Separar así permite probar todo el comportamiento —cadencia, acumulación de
registros, degradación de enlace, respuesta a downlink— sin abrir un socket.

--------------------------------------------------------------------------
DÓNDE VIVE CADA COSA
--------------------------------------------------------------------------

El RSSI **no viaja dentro de la trama**. Ninguno de los cuatro estados
verificados del Apéndice B tiene un campo para él, y no voy a inventarle uno a
la especificación. En la realidad lo reporta el módulo celular en la capa de
transporte —junto al `downlinkData` del operador—, no el medidor. Aquí se
modela igual: `TransportMetadata` acompaña a la trama sin formar parte de ella.

Esto importa para el diagnóstico. La señal que separa mala cobertura de
manipulación es precisamente la discrepancia entre dos capas: RSSI sano
(transporte) con tramas que no llegan o llegan corruptas (aplicación). Si el
RSSI viviera dentro de la trama, esa discrepancia sería imposible de expresar.

--------------------------------------------------------------------------
CADENCIA
--------------------------------------------------------------------------

Cada tarjeta emite una ráfaga por intervalo de reporte (15 min por defecto):

    Estado 2  Lectura Acumulada    siempre
    Estado 3  Medición fase A      siempre
    Estado 4  Medición fase C      solo si el medidor tiene fase C
    Estado 1  Identificación       una vez al día, y al arrancar

Las ráfagas NO están sincronizadas entre tarjetas: cada una tiene un desfase
estable derivado de su número de medidor. Una flota real no reporta al unísono,
y sincronizarlas produciría un patrón de tráfico artificial que además
facilitaría de más el alineamiento temporal del balance energético.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import math
import random
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Iterable, Protocol

from ..topology import MeterTechnology, Network, Service
from .gwh0079 import (
    Division,
    DownlinkFrame,
    FrameState,
    Technology,
    UplinkFrame,
    build_estado_1_identificacion,
    build_estado_2_lectura_acumulada,
    build_estado_3_fase_a,
    build_estado_4_fase_c,
    checksum8_2s,
)

# ──────────────────────────────────────────────────────────────────────────
# Constantes
# ──────────────────────────────────────────────────────────────────────────

#: Intervalo de reporte por defecto.
DEFAULT_REPORT_INTERVAL = dt.timedelta(minutes=15)

#: Periodo de reemisión de la trama de identificación.
IDENTIFICATION_PERIOD = dt.timedelta(days=1)

#: Techo del acumulador de energía. La especificación declara magnitud de
#: 0 a 4 294 967 295 para las lecturas de los bytes 4-11 del Estado 2.
ENERGY_ROLLOVER = 2**32

#: RSSI nominal de un enlace sano, en dBm.
NOMINAL_RSSI_DBM = -78.0

#: Por debajo de este RSSI el enlace es marginal.
MARGINAL_RSSI_DBM = -105.0

#: Tras cuántos intervalos sin trama se declara el enlace fuera de línea.
OFFLINE_AFTER_MISSES = 4

#: Tras cuántos se declara degradado.
DEGRADED_AFTER_MISSES = 2

#: Ventana deslizante sobre la que se calculan las métricas de salud.
HEALTH_WINDOW = dt.timedelta(hours=24)

#: Pérdida de trama por encima de la cual el enlace se considera enfermo,
#: aunque en el instante actual figure en línea.
UNHEALTHY_LOSS_PCT = 8.0


class LinkState(Enum):
    """Estado del enlace. Coincide con la enumeración del contrato."""

    NEVER_SEEN = "never_seen"
    ONLINE = "online"
    DEGRADED = "degraded"
    OFFLINE = "offline"


class DiagnosisHint(Enum):
    """
    Heurística de diagnóstico, NO conclusión.

    `TAMPER_SUSPECTED` requiere confirmación humana: acusar a un usuario con
    base en una heurística de dos variables sería indefendible.
    """

    COVERAGE = "coverage"
    POWER_OUTAGE = "power_outage"
    TAMPER_SUSPECTED = "tamper_suspected"
    UNKNOWN = "unknown"


# ──────────────────────────────────────────────────────────────────────────
# Fuente de lecturas
# ──────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class MeterReading:
    """
    Estado eléctrico instantáneo de un servicio.

    Lo provee el simulador de planta. Las energías son **incrementos** desde la
    lectura anterior, no acumulados: el acumulador vive en la tarjeta, que es
    donde vive en la realidad.
    """

    v_a: float
    i_a: float
    p_a: float
    v_c: float
    i_c: float
    p_c: float
    freq_hz: float
    e_active_delta_kwh: float
    e_reactive_delta_kvarh: float


class ReadingSource(Protocol):
    """
    Fuente de lecturas eléctricas.

    Existe para que la flota no dependa del simulador de planta: en pruebas se
    inyecta una fuente sintética, y en operación el motor real.
    """

    def read(self, service: Service, ts: dt.datetime) -> MeterReading: ...


# ──────────────────────────────────────────────────────────────────────────
# Modelo de enlace celular
# ──────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class TransportMetadata:
    """
    Metadatos que aporta el módulo celular, no el medidor.

    Viajan junto a la trama sin formar parte de ella, igual que en el envolvente
    JSON del operador.
    """

    rssi_dbm: float
    latency_ms: float
    delivered: bool
    corrupted: bool


@dataclass
class LinkModel:
    """
    Enlace celular de una Tarjeta de Escalamiento.

    Modela dos fallas que se parecen en la superficie y hay que poder separar:

    - **Cobertura**: RSSI pobre y pérdida alta. El enlace físico está mal.
    - **Manipulación**: RSSI sano y pérdida alta. El enlace está bien pero el
      dato no llega — alguien intervino la tarjeta o el medidor.

    Además, la manipulación produce tramas corruptas, no solo silencio. Una
    tarjeta intervenida suele emitir basura antes que callar del todo, y esa
    basura es evidencia: llega, falla el checksum y queda registrada.
    """

    service_id: str
    seed: int
    frame_loss_prob: float = 0.004
    mean_rssi_dbm: float = NOMINAL_RSSI_DBM
    tamper_signature: bool = False
    #: Probabilidad de corrupción condicionada a que la trama sí se entregue.
    corruption_prob: float = 0.0
    #: Ventana en que la degradación está activa. Fuera de ella el enlace es
    #: nominal. Modelar la transición importa: el evento detectable no es el
    #: estado degradado en sí, es el CAMBIO desde el estado sano.
    degraded_from: dt.datetime | None = None
    degraded_until: dt.datetime | None = None

    _rng: random.Random = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if not 0.0 <= self.frame_loss_prob <= 1.0:
            raise ValueError(
                f"{self.service_id}: frame_loss_prob debe estar en [0, 1], "
                f"se recibió {self.frame_loss_prob}"
            )
        self._rng = random.Random(_derive_seed(self.seed, f"link:{self.service_id}"))
        if self.tamper_signature and self.corruption_prob == 0.0:
            # Una tarjeta intervenida emite basura antes que callar del todo.
            self.corruption_prob = 0.12

    def is_degraded_at(self, ts: dt.datetime) -> bool:
        if self.degraded_from is None:
            return False
        if ts < self.degraded_from:
            return False
        return self.degraded_until is None or ts < self.degraded_until

    def transmit(self, ts: dt.datetime) -> TransportMetadata:
        """Decide si la trama llega, con qué RSSI y si va corrupta."""
        active = self.is_degraded_at(ts)
        loss = self.frame_loss_prob if active else 0.004
        corruption = self.corruption_prob if active else 0.0
        mean_rssi = self.mean_rssi_dbm if active else NOMINAL_RSSI_DBM

        # Variación diurna leve: la propagación celular empeora con la carga de
        # la celda, que sigue el ciclo de actividad humana.
        hour_factor = math.sin((ts.hour - 3) / 24.0 * 2 * math.pi)
        rssi = mean_rssi + 2.5 * hour_factor + self._rng.gauss(0.0, 1.8)

        delivered = self._rng.random() >= loss
        corrupted = delivered and self._rng.random() < corruption

        # La latencia se dispara cuando la señal es marginal: reintentos de la
        # capa de enlace celular.
        base_latency = 380.0 if rssi > MARGINAL_RSSI_DBM else 2400.0
        latency = max(60.0, self._rng.gauss(base_latency, base_latency * 0.35))

        return TransportMetadata(
            rssi_dbm=round(rssi, 1),
            latency_ms=round(latency, 1),
            delivered=delivered,
            corrupted=corrupted,
        )


@dataclass
class LinkHealth:
    """Salud observada del enlace. Es lo que se publica en el canal `health`."""

    service_id: str
    meter_serial: str
    transformer_id: str
    state: LinkState = LinkState.NEVER_SEEN
    last_good_frame: dt.datetime | None = None
    last_rssi_dbm: float | None = None
    consecutive_misses: int = 0

    #: Ventana deslizante de intentos: (ts, entregada, corrupta).
    #:
    #: Las métricas de salud deben ser recientes, no acumuladas desde el inicio
    #: de los tiempos. Un enlace que estuvo caído un mes y lleva una semana
    #: sano tiene que verse sano; con contadores de por vida se vería roto para
    #: siempre y nadie confiaría en el indicador. El contrato pide
    #: explícitamente `frames_expected_24h`.
    _window: deque[tuple[dt.datetime, bool, bool]] = field(
        default_factory=lambda: deque(maxlen=4096), repr=False
    )
    window: dt.timedelta = HEALTH_WINDOW

    def _prune(self, ts: dt.datetime) -> None:
        cutoff = ts - self.window
        while self._window and self._window[0][0] < cutoff:
            self._window.popleft()

    @property
    def frames_expected(self) -> int:
        return len(self._window)

    @property
    def frames_received(self) -> int:
        return sum(1 for _, delivered, _ in self._window if delivered)

    @property
    def checksum_errors(self) -> int:
        return sum(1 for _, _, corrupted in self._window if corrupted)

    @property
    def frame_loss_pct(self) -> float:
        if not self._window:
            return 0.0
        lost = sum(
            1 for _, delivered, corrupted in self._window if not delivered or corrupted
        )
        return round(100.0 * lost / len(self._window), 2)

    @property
    def diagnosis_hint(self) -> DiagnosisHint:
        """
        Heurística de dos variables: pérdida de dato frente a calidad de señal.

        La lógica es la discrepancia entre capas. Si el transporte informa buena
        señal pero la aplicación no recibe dato, el enlace físico no es el
        problema.

        Se evalúa sobre la tasa de pérdida de la ventana, no sobre el estado
        instantáneo. Un enlace con 35% de pérdida se recupera lo bastante
        seguido como para figurar `online` en cualquier instante dado —la
        probabilidad de cuatro fallos consecutivos es apenas 1.5%— y aun así
        está claramente enfermo. Mirar solo el estado dejaría escapar
        exactamente el caso de cobertura intermitente, que es el más común.

        Nada de esto prueba manipulación: puede ser una tarjeta averiada. Es el
        caso que merece una visita, no una acusación.
        """
        if self.last_rssi_dbm is None:
            return DiagnosisHint.UNKNOWN

        unhealthy = (
            self.frame_loss_pct >= UNHEALTHY_LOSS_PCT
            or self.state in (LinkState.DEGRADED, LinkState.OFFLINE)
            or self.checksum_errors > 0
        )
        if not unhealthy:
            return DiagnosisHint.UNKNOWN

        if self.last_rssi_dbm <= MARGINAL_RSSI_DBM:
            return DiagnosisHint.COVERAGE
        return DiagnosisHint.TAMPER_SUSPECTED

    def record_attempt(self, meta: TransportMetadata, ts: dt.datetime) -> None:
        """Actualiza el estado tras un intento de transmisión."""
        self.last_rssi_dbm = meta.rssi_dbm
        self._window.append((ts, meta.delivered, meta.corrupted))
        self._prune(ts)

        if not meta.delivered or meta.corrupted:
            # Una trama corrupta llegó, pero no aporta dato: cuenta como fallo.
            self.consecutive_misses += 1
        else:
            self.consecutive_misses = 0
            self.last_good_frame = ts

        if self.consecutive_misses >= OFFLINE_AFTER_MISSES:
            self.state = LinkState.OFFLINE
        elif self.consecutive_misses >= DEGRADED_AFTER_MISSES:
            self.state = LinkState.DEGRADED
        elif self.last_good_frame is not None:
            self.state = LinkState.ONLINE


# ──────────────────────────────────────────────────────────────────────────
# Emisión
# ──────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Emission:
    """Una trama producida por la flota, con su contexto de transporte."""

    ts: dt.datetime
    service_id: str
    meter_serial: str
    frame: UplinkFrame
    raw: bytes
    metadata: TransportMetadata

    @property
    def hex(self) -> str:
        return self.raw.hex(" ").upper()

    @property
    def checksum_valid(self) -> bool:
        return checksum8_2s(self.raw[:-1]) == self.raw[-1]


# ──────────────────────────────────────────────────────────────────────────
# Tarjeta
# ──────────────────────────────────────────────────────────────────────────

#: Traducción de la tecnología del catálogo de activos al dígito del índice.
_TECHNOLOGY_MAP: dict[MeterTechnology, Technology] = {
    MeterTechnology.MONOFASICO_GWH0034: Technology.MONOFASICO_GWH0034,
    MeterTechnology.BIFASICO_GWH0034: Technology.BIFASICO_GWH0034,
    MeterTechnology.TRIFASICO_GWH0009: Technology.TRIFASICO_GWH0009,
}


@dataclass
class Card:
    """
    Una Tarjeta de Escalamiento con su medidor.

    Mantiene los acumuladores de energía, que es donde viven en la realidad: el
    medidor cuenta y la tarjeta transmite el acumulado, no el incremento.
    Modelarlo al revés rompería el cálculo de balance, porque el consumidor
    reconstruye consumo por diferencia entre lecturas consecutivas.
    """

    service: Service
    division: Division
    link: LinkModel
    report_interval: dt.timedelta = DEFAULT_REPORT_INTERVAL

    e_active_kwh: int = 0
    e_reactive_kvarh: int = 0
    relay_open: bool = False

    #: Próximo vencimiento de ráfaga. `None` hasta el primer `due_slots`.
    next_due: dt.datetime | None = field(default=None, init=False)

    _last_identification: dt.datetime | None = field(default=None, init=False)
    _active_frac: float = field(default=0.0, init=False)
    _reactive_frac: float = field(default=0.0, init=False)

    @property
    def technology(self) -> Technology:
        return _TECHNOLOGY_MAP[self.service.meter_technology]

    @property
    def has_phase_c(self) -> bool:
        """Solo los medidores de más de una fase emiten el Estado 4."""
        return self.technology.phase_count > 1

    @property
    def offset(self) -> dt.timedelta:
        """
        Desfase estable de esta tarjeta dentro del intervalo de reporte.

        Derivado del número de medidor, así que es reproducible y no cambia
        entre corridas. Una flota real no reporta al unísono.
        """
        digest = hashlib.blake2b(
            self.service.meter_serial.encode(), digest_size=4
        ).digest()
        fraction = int.from_bytes(digest, "big") / 2**32
        return dt.timedelta(seconds=self.report_interval.total_seconds() * fraction)

    def schedule_from(self, start: dt.datetime) -> None:
        """
        Fija el primer vencimiento de esta tarjeta en o después de `start`.

        El vencimiento se ancla a la medianoche del día de arranque más el
        desfase propio, de modo que la retícula de reporte sea estable aunque
        el simulador se detenga y se reanude.
        """
        midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
        period = self.report_interval
        due = midnight + self.offset
        if due < start:
            # Número entero de periodos hasta alcanzar `start`.
            gap = (start - due).total_seconds()
            due += period * math.ceil(gap / period.total_seconds())
        self.next_due = due

    def due_slots(self, ts: dt.datetime, max_catch_up: int = 8) -> list[dt.datetime]:
        """
        Vencimientos que caen en o antes de `ts`, avanzando el planificador.

        Devuelve las **horas programadas**, no el instante del paso. Con un paso
        de reloj igual al intervalo de reporte, estampar la trama con el
        instante del paso colapsaría todos los desfases a la misma marca y la
        flota entera parecería reportar al unísono. Devolver el vencimiento real
        conserva el desfase en el dato aunque el reloj avance a saltos gruesos.

        Devolver una lista en lugar de un booleano hace además al planificador
        independiente del tamaño de paso: con pasos grandes se recuperan varios
        intervalos, con pasos pequeños se devuelve vacío hasta que toque. Esa
        independencia faltaba en la primera versión, donde un desfase más fino
        que el paso resultaba irrepresentable y solo emitía la tarjeta cuyo
        desfase caía casualmente en la retícula.

        `max_catch_up` acota la recuperación: si el reloj salta hacia adelante
        —por una pausa o un cambio de `time_factor`— no se vuelca un histórico
        entero de golpe.
        """
        if self.next_due is None:
            self.schedule_from(ts)

        assert self.next_due is not None
        if ts < self.next_due:
            return []

        gap = (ts - self.next_due).total_seconds()
        count = 1 + int(gap // self.report_interval.total_seconds())

        if count > max_catch_up:
            # Se descarta lo perdido y se reancla al presente.
            self.schedule_from(ts)
            base = self.next_due
            self.next_due = base + self.report_interval
            return [base]

        slots = [self.next_due + self.report_interval * i for i in range(count)]
        self.next_due = self.next_due + self.report_interval * count
        return slots

    def accumulate(self, reading: MeterReading) -> None:
        """
        Suma el incremento a los acumuladores, conservando la parte fraccionaria.

        Los registros de la trama son enteros. Truncar en cada intervalo perdería
        hasta 1 kWh por lectura, lo que a 96 lecturas diarias derivaría el
        acumulado varias decenas de kWh al mes y arruinaría el balance
        energético. La fracción se arrastra.
        """
        self._active_frac += reading.e_active_delta_kwh
        self._reactive_frac += reading.e_reactive_delta_kvarh

        whole_active = int(self._active_frac)
        whole_reactive = int(self._reactive_frac)
        self._active_frac -= whole_active
        self._reactive_frac -= whole_reactive

        self.e_active_kwh = (self.e_active_kwh + whole_active) % ENERGY_ROLLOVER
        self.e_reactive_kvarh = (
            self.e_reactive_kvarh + whole_reactive
        ) % ENERGY_ROLLOVER

    def burst(self, ts: dt.datetime, reading: MeterReading) -> list[UplinkFrame]:
        """Tramas que emite esta tarjeta en un intervalo de reporte."""
        self.accumulate(reading)
        frames: list[UplinkFrame] = []

        if self._last_identification is None or (
            ts - self._last_identification >= IDENTIFICATION_PERIOD
        ):
            frames.append(
                build_estado_1_identificacion(
                    self.division, self.technology, self.service.meter_serial
                )
            )
            self._last_identification = ts

        frames.append(
            build_estado_2_lectura_acumulada(
                self.division,
                self.technology,
                reactive_kvarh=self.e_reactive_kvarh,
                active_kwh=self.e_active_kwh,
            )
        )
        frames.append(
            build_estado_3_fase_a(
                self.division, self.technology,
                voltage=reading.v_a, current=reading.i_a, power=reading.p_a,
            )
        )
        if self.has_phase_c:
            frames.append(
                build_estado_4_fase_c(
                    self.division, self.technology,
                    voltage=reading.v_c, current=reading.i_c, power=reading.p_c,
                )
            )
        return frames

    def handle_downlink(self, frame: DownlinkFrame) -> UplinkFrame | None:
        """
        Procesa una instrucción de SiNaMed.

        Solo responde si el número de medidor de los bytes 3-8 coincide con el
        propio: en la realidad todas las tarjetas de una división pueden ver el
        mismo canal, y responder a una instrucción ajena rompería la flota.
        """
        target = frame.payload.decode("ascii", errors="replace")
        if target != self.service.meter_serial:
            return None

        if frame.meter_cmd == FrameState.IDENTIFICACION_MEDIDOR.value:
            return build_estado_1_identificacion(
                self.division, self.technology, self.service.meter_serial
            )
        if frame.meter_cmd == FrameState.APERTURA_RELEVADORES.value:
            self.relay_open = not self.relay_open
            # La especificación indica que se anexa la lectura activa del
            # momento en que se ejecuta la orden.
            return build_estado_2_lectura_acumulada(
                self.division, self.technology,
                reactive_kvarh=self.e_reactive_kvarh,
                active_kwh=self.e_active_kwh,
            )
        return None


# ──────────────────────────────────────────────────────────────────────────
# Flota
# ──────────────────────────────────────────────────────────────────────────


class Fleet:
    """
    Flota completa de tarjetas de una red.

    Orquesta la emisión, aplica el modelo de enlace y mantiene la salud
    observada de cada servicio.
    """

    def __init__(
        self,
        network: Network,
        source: ReadingSource,
        division: Division = Division.VALLE_DE_MEXICO_NORTE,
        report_interval: dt.timedelta = DEFAULT_REPORT_INTERVAL,
        campaign_start: dt.datetime | None = None,
    ) -> None:
        self.network = network
        self.source = source
        self.division = division
        self.report_interval = report_interval
        #: Origen de tiempo al que se refieren los `start_hour` de la verdad de
        #: campo. Sin él las inyecciones no tendrían cuándo.
        self.campaign_start = campaign_start or dt.datetime(
            2025, 1, 1, tzinfo=dt.timezone(dt.timedelta(hours=-6))
        )

        degradations = {d.service_id: d for d in network.ground_truth.link}

        self.cards: dict[str, Card] = {}
        self.health: dict[str, LinkHealth] = {}

        for service in network.services:
            degradation = degradations.get(service.id)
            link = LinkModel(
                service_id=service.id,
                seed=network.seed,
                frame_loss_prob=(
                    degradation.frame_loss_prob if degradation else 0.004
                ),
                mean_rssi_dbm=(
                    degradation.mean_rssi_dbm if degradation else NOMINAL_RSSI_DBM
                ),
                tamper_signature=bool(degradation and degradation.tamper_signature),
                degraded_from=(
                    self.campaign_start + dt.timedelta(hours=degradation.start_hour)
                    if degradation
                    else None
                ),
                degraded_until=(
                    self.campaign_start + dt.timedelta(hours=degradation.end_hour)
                    if degradation and degradation.end_hour is not None
                    else None
                ),
            )
            self.cards[service.id] = Card(
                service=service,
                division=division,
                link=link,
                report_interval=report_interval,
            )
            self.health[service.id] = LinkHealth(
                service_id=service.id,
                meter_serial=service.meter_serial,
                transformer_id=service.transformer_id,
            )

    def step(self, ts: dt.datetime) -> list[Emission]:
        """
        Avanza la flota un instante y devuelve lo que efectivamente se entregó.

        Las tramas perdidas no se devuelven —no llegaron a ningún lado— pero sí
        se contabilizan en la salud del enlace. Las corruptas sí se devuelven:
        llegaron, y el canal de diagnóstico debe verlas.
        """
        emissions: list[Emission] = []

        for service_id, card in self.cards.items():
            health = self.health[service_id]

            # `scheduled` es la hora que le tocaba a esta tarjeta, no la del
            # paso del reloj: es lo que conserva el desfase de la flota.
            for scheduled in card.due_slots(ts):
                reading = self.source.read(card.service, scheduled)
                for frame in card.burst(scheduled, reading):
                    meta = card.link.transmit(scheduled)
                    health.record_attempt(meta, scheduled)
                    if not meta.delivered:
                        continue

                    raw = bytearray(frame.to_bytes())
                    if meta.corrupted:
                        # Corromper un byte de datos, no el checksum: así el
                        # error es detectable, que es justo lo que debe
                        # demostrarse en el canal de diagnóstico.
                        index = 2 + (int(meta.latency_ms) % 9)
                        raw[index] ^= 0xFF

                    emissions.append(
                        Emission(
                            ts=scheduled,
                            service_id=service_id,
                            meter_serial=card.service.meter_serial,
                            frame=frame,
                            raw=bytes(raw),
                            metadata=meta,
                        )
                    )

        return emissions

    def dispatch(self, frame: DownlinkFrame) -> list[UplinkFrame]:
        """Entrega una instrucción a la flota; responde solo la tarjeta destino."""
        responses = []
        for card in self.cards.values():
            response = card.handle_downlink(frame)
            if response is not None:
                responses.append(response)
        return responses

    def health_snapshot(self) -> list[LinkHealth]:
        return list(self.health.values())

    def cards_of(self, transformer_id: str) -> Iterable[Card]:
        return (
            c for c in self.cards.values() if c.service.transformer_id == transformer_id
        )


def _derive_seed(seed: int, key: str) -> int:
    digest = hashlib.blake2b(f"{seed}:{key}".encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big")


__all__ = [
    "DEFAULT_REPORT_INTERVAL",
    "ENERGY_ROLLOVER",
    "MARGINAL_RSSI_DBM",
    "NOMINAL_RSSI_DBM",
    "Card",
    "DiagnosisHint",
    "Emission",
    "Fleet",
    "LinkHealth",
    "LinkModel",
    "LinkState",
    "MeterReading",
    "ReadingSource",
    "TransportMetadata",
]
