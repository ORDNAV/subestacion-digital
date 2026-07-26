"""
Topología georreferenciada de la red simulada.

Dos subestaciones de la División CFE Valle de México Norte, elegidas por su
contraste climático y de carga:

    SE-VMN-01  Azcapotzalco   estación MGH   urbano mixto, residencial-comercial
    SE-VMN-02  Cuautitlán     estación CUT   industrial, periurbano

El contraste es deliberado. MGH y CUT difieren ~2.2 K en media y CUT tiene casi
el doble de rango diurno; si un modelo entrenado en una zona funciona en la otra,
aprendió física y no un microclima.

--------------------------------------------------------------------------
POR QUÉ LA SOBRECARGA Y NO EL AMBIENTE
--------------------------------------------------------------------------

Análisis de las 18 estaciones REDMET con cobertura útil en 2025: la ZMVM
completa alcanzó un máximo de 32.8 °C en todo el año, y la estación más cálida
acumuló 68 horas sobre 30 °C de 8760. A 2 240 m, la cuenca está casi siempre
por debajo del ambiente nominal de IEEE C57.91.

Consecuencia: un transformador a carga nominal en el Valle de México corre más
frío que su punto de diseño. La degradación no la produce el clima, la produce
la sobrecarga sostenida y el desbalance de fases, porque el incremento de punto
caliente sobre el ambiente escala con carga².

Por eso el escenario inyecta sobrecarga como modo de falla primario, y por eso
los transformadores se dimensionan deliberadamente justos respecto a su carga
conectada.

--------------------------------------------------------------------------
VERDAD DE CAMPO Y FUGA DE INFORMACIÓN
--------------------------------------------------------------------------

Las inyecciones (sobrecarga, robo, degradación de enlace) son las etiquetas del
problema. Viven en `GroundTruth`, que se serializa a un archivo SEPARADO del
flujo de telemetría.

Esto no es orden por gusto: si la fracción de carga no medida apareciera en el
mismo payload que consume el modelo, el entrenamiento sería una tautología y las
métricas de validación no significarían nada. El simulador debe poder mentirle
al modelo tan bien como le mentiría la realidad.
"""

from __future__ import annotations

import hashlib
import math
import random
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Iterator

from .climate import STATIONS, Station

# ──────────────────────────────────────────────────────────────────────────
# Enumeraciones alineadas con contracts/openapi.yaml
# ──────────────────────────────────────────────────────────────────────────


class Tariff(Enum):
    """Tarifas CFE aplicables en baja tensión."""

    T1 = "T1"        # Doméstica
    DAC = "DAC"      # Doméstica de alto consumo
    PDBT = "PDBT"    # Pequeña demanda baja tensión
    GDBT = "GDBT"    # Gran demanda baja tensión


class LoadClass(Enum):
    """
    Clase de carga. Determina la forma del perfil diario y su factor de carga.

    El factor de carga (media/pico) es lo que gobierna el estrés térmico
    acumulado: una carga industrial plana al 70% degrada más aislamiento que una
    residencial con pico al 100% dos horas al día.
    """

    RESIDENCIAL_DENSO = "residencial_denso"
    RESIDENCIAL_PERIURBANO = "residencial_periurbano"
    COMERCIAL = "comercial"
    INDUSTRIAL_LIGERO = "industrial_ligero"
    INDUSTRIAL = "industrial"

    @property
    def load_factor(self) -> float:
        """Relación carga media / carga pico típica de la clase."""
        return {
            LoadClass.RESIDENCIAL_DENSO: 0.42,
            LoadClass.RESIDENCIAL_PERIURBANO: 0.35,
            LoadClass.COMERCIAL: 0.58,
            LoadClass.INDUSTRIAL_LIGERO: 0.72,
            LoadClass.INDUSTRIAL: 0.81,
        }[self]

    @property
    def default_tariff(self) -> Tariff:
        return {
            LoadClass.RESIDENCIAL_DENSO: Tariff.T1,
            LoadClass.RESIDENCIAL_PERIURBANO: Tariff.T1,
            LoadClass.COMERCIAL: Tariff.PDBT,
            LoadClass.INDUSTRIAL_LIGERO: Tariff.PDBT,
            LoadClass.INDUSTRIAL: Tariff.GDBT,
        }[self]


class MeterTechnology(Enum):
    """Tecnología del medidor; segundo dígito del índice GWH00-79 (Tabla 5)."""

    MONOFASICO_GWH0034 = "MONOFASICO_GWH0034"
    BIFASICO_GWH0034 = "BIFASICO_GWH0034"
    TRIFASICO_GWH0009 = "TRIFASICO_GWH0009"


#: Capacidades nominales CFE de transformadores de distribución poste-montados.
RATINGS_KVA: tuple[float, ...] = (15.0, 25.0, 37.5, 50.0, 75.0, 112.5, 150.0, 225.0)


# ──────────────────────────────────────────────────────────────────────────
# Activos
# ──────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Substation:
    id: str
    name: str
    lat: float
    lon: float
    hv_kv: float
    mv_kv: float
    capacity_mva: float
    elevation_m: int
    climate_station: str

    def __post_init__(self) -> None:
        if self.climate_station not in STATIONS:
            raise ValueError(
                f"Estación climática desconocida: {self.climate_station}. "
                f"Disponibles: {sorted(STATIONS)}"
            )

    @property
    def station(self) -> Station:
        return STATIONS[self.climate_station]


@dataclass(frozen=True, slots=True)
class Feeder:
    id: str
    substation_id: str
    name: str
    nominal_kv: float
    #: Resistencia y reactancia del tramo troncal, por kilómetro.
    r_ohm_km: float = 0.42
    x_ohm_km: float = 0.38


@dataclass(frozen=True, slots=True)
class Transformer:
    id: str
    feeder_id: str
    name: str
    lat: float
    lon: float
    rating_kva: float
    load_class: LoadClass
    #: Distancia eléctrica sobre el alimentador desde la subestación.
    distance_km: float
    primary_kv: float = 23.0
    secondary_v: float = 220.0
    cooling_class: str = "ONAN"
    #: True si lleva termopar físico de aceite superior.
    #:
    #: Solo una muestra de la flota lo lleva. Estos son los activos que dan
    #: verdad de campo para ajustar el modelo térmico y, una vez ajustado,
    #: sirven como anclas de auditoría: la temperatura medida implica una carga
    #: TOTAL que se puede contrastar contra la carga FACTURADA.
    has_top_oil_sensor: bool = False
    #: Pérdidas de placa, necesarias para IEEE C57.91.
    no_load_loss_kw: float = 0.0
    load_loss_kw: float = 0.0

    def __post_init__(self) -> None:
        if self.rating_kva not in RATINGS_KVA:
            raise ValueError(
                f"{self.id}: capacidad {self.rating_kva} kVA no es un valor "
                f"nominal CFE. Válidos: {RATINGS_KVA}"
            )

    @property
    def loss_ratio(self) -> float:
        """Relación pérdidas con carga / pérdidas sin carga, a carga nominal."""
        if self.no_load_loss_kw <= 0:
            raise ValueError(f"{self.id}: pérdidas sin carga no definidas")
        return self.load_loss_kw / self.no_load_loss_kw


@dataclass(frozen=True, slots=True)
class Service:
    id: str
    transformer_id: str
    meter_serial: str
    rpu: str
    lat: float
    lon: float
    tariff: Tariff
    load_class: LoadClass
    meter_technology: MeterTechnology
    contracted_kw: float
    #: Fase a la que está conectado: 'A', 'B' o 'C'.
    phase: str


# ──────────────────────────────────────────────────────────────────────────
# Verdad de campo
# ──────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class TheftInjection:
    """
    Carga no medida conectada aguas abajo de un transformador.

    `unmetered_kw` calienta el transformador exactamente igual que la carga
    facturada, pero no aparece en ninguna trama GWH00-79. Esa asimetría es
    justamente la señal que el modelo debe aprender a detectar.
    """

    transformer_id: str
    unmetered_kw: float
    start_hour: int
    end_hour: int | None = None
    #: 'constant' o 'nocturnal'. El robo nocturno es más difícil de detectar
    #: porque coincide con el valle de carga.
    pattern: str = "constant"


@dataclass(frozen=True, slots=True)
class OverloadInjection:
    """Transformador dimensionado por debajo de su carga conectada."""

    transformer_id: str
    #: Multiplicador aplicado a la carga agregada. >1 produce sobrecarga.
    load_multiplier: float
    start_hour: int
    end_hour: int | None = None


@dataclass(frozen=True, slots=True)
class LinkDegradation:
    """Degradación del enlace celular de una Tarjeta de Escalamiento."""

    service_id: str
    #: Probabilidad de que una trama no llegue.
    frame_loss_prob: float
    #: RSSI medio en dBm. Por debajo de -110 el enlace es marginal.
    mean_rssi_dbm: float
    start_hour: int
    end_hour: int | None = None
    #: Si True, el enlace calla pero con RSSI sano — patrón de manipulación,
    #: no de cobertura.
    tamper_signature: bool = False


@dataclass(frozen=True, slots=True)
class GroundTruth:
    """
    Etiquetas del escenario. NUNCA se publica junto a la telemetría.

    Se serializa a `ground_truth.json`, separado del flujo que consume el
    modelo. Es lo que permite que las métricas de validación signifiquen algo.
    """

    theft: tuple[TheftInjection, ...] = ()
    overload: tuple[OverloadInjection, ...] = ()
    link: tuple[LinkDegradation, ...] = ()

    def to_dict(self) -> dict[str, list[dict]]:
        return {
            "theft": [asdict(t) for t in self.theft],
            "overload": [asdict(o) for o in self.overload],
            "link": [asdict(l) for l in self.link],
        }


@dataclass(frozen=True, slots=True)
class Network:
    """Red completa más su verdad de campo."""

    scenario_id: str
    seed: int
    substations: tuple[Substation, ...]
    feeders: tuple[Feeder, ...]
    transformers: tuple[Transformer, ...]
    services: tuple[Service, ...]
    ground_truth: GroundTruth = field(default_factory=GroundTruth)

    def services_of(self, transformer_id: str) -> tuple[Service, ...]:
        return tuple(s for s in self.services if s.transformer_id == transformer_id)

    def transformers_of(self, feeder_id: str) -> tuple[Transformer, ...]:
        return tuple(t for t in self.transformers if t.feeder_id == feeder_id)

    def transformer(self, transformer_id: str) -> Transformer:
        for t in self.transformers:
            if t.id == transformer_id:
                return t
        raise KeyError(transformer_id)

    def substation(self, substation_id: str) -> Substation:
        for s in self.substations:
            if s.id == substation_id:
                return s
        raise KeyError(substation_id)

    def climate_station_for(self, transformer_id: str) -> str:
        """Estación REDMET que provee el ambiente de este transformador."""
        transformer = self.transformer(transformer_id)
        feeder = next(f for f in self.feeders if f.id == transformer.feeder_id)
        return self.substation(feeder.substation_id).climate_station

    def connected_kw(self, transformer_id: str) -> float:
        """Suma de la carga contratada aguas abajo."""
        return sum(s.contracted_kw for s in self.services_of(transformer_id))

    def utilization(self, transformer_id: str) -> float:
        """
        Carga conectada sobre capacidad nominal.

        Por encima de 1.0 el transformador está dimensionado por debajo de su
        carga conectada, que es la condición que precede a la sobrecarga real.
        """
        transformer = self.transformer(transformer_id)
        return self.connected_kw(transformer_id) / transformer.rating_kva

    def validate(self) -> None:
        """
        Comprueba la integridad referencial de la red y su verdad de campo.

        La comprobación que más importa es que las inyecciones apunten a
        activos existentes. Una inyección con un id mal escrito no produce
        ningún error visible: simplemente no ocurre, y el escenario queda sin
        el modo de falla que uno cree haber puesto. Eso invalida en silencio
        cualquier métrica de detección que se calcule después.
        """
        transformer_ids = {t.id for t in self.transformers}
        service_ids = {s.id for s in self.services}
        feeder_ids = {f.id for f in self.feeders}
        substation_ids = {s.id for s in self.substations}

        problems: list[str] = []

        for feeder in self.feeders:
            if feeder.substation_id not in substation_ids:
                problems.append(
                    f"Alimentador {feeder.id} referencia subestación inexistente "
                    f"{feeder.substation_id}"
                )
        for transformer in self.transformers:
            if transformer.feeder_id not in feeder_ids:
                problems.append(
                    f"Transformador {transformer.id} referencia alimentador "
                    f"inexistente {transformer.feeder_id}"
                )
        for service in self.services:
            if service.transformer_id not in transformer_ids:
                problems.append(
                    f"Servicio {service.id} referencia transformador inexistente "
                    f"{service.transformer_id}"
                )

        for injection in self.ground_truth.theft:
            if injection.transformer_id not in transformer_ids:
                problems.append(
                    f"Inyección de robo apunta a transformador inexistente "
                    f"{injection.transformer_id}"
                )
        for injection in self.ground_truth.overload:
            if injection.transformer_id not in transformer_ids:
                problems.append(
                    f"Inyección de sobrecarga apunta a transformador inexistente "
                    f"{injection.transformer_id}"
                )
        for injection in self.ground_truth.link:
            if injection.service_id not in service_ids:
                problems.append(
                    f"Degradación de enlace apunta a servicio inexistente "
                    f"{injection.service_id}"
                )

        duplicates = len(self.services) - len({s.meter_serial for s in self.services})
        if duplicates:
            problems.append(
                f"{duplicates} número(s) de medidor duplicado(s): rompen la "
                "identificación en la trama de Estado 1 de GWH00-79"
            )
        for service in self.services:
            if len(service.meter_serial.encode("ascii")) != 6:
                problems.append(
                    f"Servicio {service.id}: el número de medidor "
                    f"{service.meter_serial!r} no ocupa 6 bytes ASCII, que es lo "
                    "que exige la trama GWH00-79"
                )

        if problems:
            raise ValueError(
                "La red no es consistente:\n  - " + "\n  - ".join(problems)
            )


# ──────────────────────────────────────────────────────────────────────────
# Pérdidas de placa
# ──────────────────────────────────────────────────────────────────────────


def nameplate_losses(rating_kva: float) -> tuple[float, float]:
    """
    Pérdidas sin carga y con carga, en kW, para un transformador de distribución.

    Valores representativos de transformadores de distribución en aceite del
    rango CFE. Deben sustituirse por los de placa del fabricante cuando el
    proyecto se ancle a activos reales; están centralizados aquí para que ese
    cambio sea local.
    """
    no_load = 0.0025 * rating_kva + 0.06
    load = 0.0125 * rating_kva + 0.15
    return round(no_load, 4), round(load, 4)


# ──────────────────────────────────────────────────────────────────────────
# Utilidades geográficas
# ──────────────────────────────────────────────────────────────────────────

#: Grados de latitud por kilómetro.
DEG_PER_KM_LAT = 1.0 / 111.32


def _offset(lat: float, lon: float, north_km: float, east_km: float) -> tuple[float, float]:
    """Desplaza una coordenada. Corrige la longitud por el coseno de la latitud."""
    dlat = north_km * DEG_PER_KM_LAT
    dlon = east_km * DEG_PER_KM_LAT / math.cos(math.radians(lat))
    return round(lat + dlat, 6), round(lon + dlon, 6)


def _meter_serial(rng: random.Random) -> str:
    """
    Número de medidor de 6 caracteres ASCII.

    Seis bytes es exactamente lo que llevan los pares 6-11 de la trama de
    Estado 1 de GWH00-79 y los bytes 3-8 del downlink.
    """
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # sin I, O, 0, 1
    return "".join(rng.choice(alphabet) for _ in range(6))


# ──────────────────────────────────────────────────────────────────────────
# Escenario base
# ──────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class TransformerSpec:
    """Especificación declarativa de un transformador dentro del escenario."""

    suffix: str
    rating_kva: float
    load_class: LoadClass
    service_count: int
    distance_km: float
    has_top_oil_sensor: bool = False
    #: Utilización objetivo de carga conectada sobre capacidad nominal.
    target_utilization: float = 0.75


@dataclass(frozen=True, slots=True)
class SubstationSpec:
    substation: Substation
    feeder_id: str
    feeder_name: str
    transformers: tuple[TransformerSpec, ...]


def default_scenario() -> tuple[SubstationSpec, ...]:
    """
    Escenario de referencia: dos subestaciones de Valle de México Norte.

    Azcapotzalco es urbano consolidado con mezcla residencial-comercial;
    Cuautitlán es periurbano industrial, con factores de carga mucho más altos.
    Esa diferencia de factor de carga —no el clima— es la que produce el
    contraste de degradación entre ambas.
    """
    azcapotzalco = Substation(
        id="SE-VMN-01",
        name="SE Azcapotzalco",
        lat=19.4850,
        lon=-99.1840,
        hv_kv=115.0,
        mv_kv=23.0,
        capacity_mva=60.0,
        elevation_m=2240,
        climate_station="MGH",
    )
    cuautitlan = Substation(
        id="SE-VMN-02",
        name="SE Cuautitlán",
        lat=19.7100,
        lon=-99.1900,
        hv_kv=115.0,
        mv_kv=23.0,
        capacity_mva=60.0,
        elevation_m=2260,
        climate_station="CUT",
    )

    return (
        SubstationSpec(
            substation=azcapotzalco,
            feeder_id="ALM-VMN-0142",
            feeder_name="Alimentador Azcapotzalco 0142",
            transformers=(
                TransformerSpec(
                    "01", 75.0, LoadClass.RESIDENCIAL_DENSO, 12, 1.2,
                    target_utilization=0.78,
                ),
                TransformerSpec(
                    "02", 112.5, LoadClass.COMERCIAL, 10, 2.6,
                    has_top_oil_sensor=True, target_utilization=0.82,
                ),
                # Deliberadamente subdimensionado: es el caso de sobrecarga
                # urbana, el modo de falla dominante en el Valle.
                TransformerSpec(
                    "03", 75.0, LoadClass.COMERCIAL, 11, 4.1,
                    target_utilization=1.08,
                ),
            ),
        ),
        SubstationSpec(
            substation=cuautitlan,
            feeder_id="ALM-VMN-0287",
            feeder_name="Alimentador Cuautitlán 0287",
            transformers=(
                TransformerSpec(
                    "01", 150.0, LoadClass.INDUSTRIAL, 6, 1.8,
                    has_top_oil_sensor=True, target_utilization=0.86,
                ),
                TransformerSpec(
                    "02", 112.5, LoadClass.INDUSTRIAL_LIGERO, 9, 3.4,
                    target_utilization=0.80,
                ),
                TransformerSpec(
                    "03", 75.0, LoadClass.RESIDENCIAL_PERIURBANO, 12, 5.7,
                    target_utilization=0.68,
                ),
            ),
        ),
    )


def default_ground_truth() -> GroundTruth:
    """
    Inyecciones del escenario de referencia.

    Diseñadas para cubrir los casos que deben distinguirse entre sí, incluido
    el que NO debe dispararse: TR-VMN-0287-01 tiene sobrecarga sin robo, para
    verificar que el detector no confunde una cosa con la otra.
    """
    return GroundTruth(
        theft=(
            # Robo constante y grande sobre un transformador ya sobrecargado.
            # Debería ser el caso fácil.
            TheftInjection("TR-VMN-0142-03", unmetered_kw=14.0, start_hour=0),
            # Robo nocturno, más difícil: coincide con el valle de carga, donde
            # el margen térmico es mayor y el residual se disimula.
            TheftInjection(
                "TR-VMN-0287-03", unmetered_kw=8.0, start_hour=2160,
                pattern="nocturnal",
            ),
        ),
        overload=(
            # Sobrecarga de verano en el transformador comercial urbano.
            OverloadInjection(
                "TR-VMN-0142-03", load_multiplier=1.22,
                start_hour=2880, end_hour=5040,
            ),
            # Control negativo: sobrecarga industrial SIN robo asociado.
            OverloadInjection(
                "TR-VMN-0287-01", load_multiplier=1.15,
                start_hour=4320, end_hour=6480,
            ),
        ),
        link=(
            # Cobertura mala genuina: RSSI pobre y pérdida alta.
            LinkDegradation(
                "SRV-VMN-0287-03-07", frame_loss_prob=0.35,
                mean_rssi_dbm=-113.0, start_hour=1440,
            ),
            # Firma de manipulación: RSSI sano pero la trama no llega.
            # Es el caso que separa "no hay señal" de "alguien intervino".
            LinkDegradation(
                "SRV-VMN-0142-03-04", frame_loss_prob=0.85,
                mean_rssi_dbm=-71.0, start_hour=3600, tamper_signature=True,
            ),
        ),
    )


# ──────────────────────────────────────────────────────────────────────────
# Construcción
# ──────────────────────────────────────────────────────────────────────────


def build_network(
    scenario_id: str = "vmn-baseline-2025",
    seed: int = 20260726,
    specs: tuple[SubstationSpec, ...] | None = None,
    ground_truth: GroundTruth | None = None,
) -> Network:
    """
    Construye la red completa de forma determinista.

    Con el mismo `scenario_id` y `seed` la topología es idéntica bit a bit,
    incluidas las coordenadas y los números de medidor. Es lo que permite
    comparar corridas y reproducir experimentos.
    """
    specs = specs if specs is not None else default_scenario()
    ground_truth = ground_truth if ground_truth is not None else default_ground_truth()

    substations: list[Substation] = []
    feeders: list[Feeder] = []
    transformers: list[Transformer] = []
    services: list[Service] = []

    for spec in specs:
        substations.append(spec.substation)
        feeders.append(
            Feeder(
                id=spec.feeder_id,
                substation_id=spec.substation.id,
                name=spec.feeder_name,
                nominal_kv=spec.substation.mv_kv,
            )
        )

        # Rumbo del alimentador, estable por subestación.
        bearing = _stable_angle(spec.feeder_id)

        for t_spec in spec.transformers:
            transformer_id = f"TR-{spec.feeder_id.removeprefix('ALM-')}-{t_spec.suffix}"
            # Semilla derivada del id: añadir un transformador no altera los
            # demás, lo que hace comparables escenarios de distinto tamaño.
            rng = random.Random(_derive_seed(seed, transformer_id))

            wobble = math.radians(rng.uniform(-18.0, 18.0))
            angle = bearing + wobble
            lat, lon = _offset(
                spec.substation.lat,
                spec.substation.lon,
                north_km=t_spec.distance_km * math.cos(angle),
                east_km=t_spec.distance_km * math.sin(angle),
            )

            no_load, load_loss = nameplate_losses(t_spec.rating_kva)
            transformers.append(
                Transformer(
                    id=transformer_id,
                    feeder_id=spec.feeder_id,
                    name=f"{spec.substation.name} T{t_spec.suffix}",
                    lat=lat,
                    lon=lon,
                    rating_kva=t_spec.rating_kva,
                    load_class=t_spec.load_class,
                    distance_km=t_spec.distance_km,
                    has_top_oil_sensor=t_spec.has_top_oil_sensor,
                    no_load_loss_kw=no_load,
                    load_loss_kw=load_loss,
                )
            )
            services.extend(
                _build_services(transformer_id, t_spec, lat, lon, rng)
            )

    network = Network(
        scenario_id=scenario_id,
        seed=seed,
        substations=tuple(substations),
        feeders=tuple(feeders),
        transformers=tuple(transformers),
        services=tuple(services),
        ground_truth=ground_truth,
    )
    network.validate()
    return network


def _build_services(
    transformer_id: str,
    spec: TransformerSpec,
    lat: float,
    lon: float,
    rng: random.Random,
) -> Iterator[Service]:
    """
    Genera los servicios de un transformador, dispersos a su alrededor.

    La carga contratada se reparte con dispersión log-normal y luego se
    normaliza para que la suma cumpla `target_utilization`. La log-normal es la
    forma correcta: el consumo eléctrico residencial es fuertemente asimétrico
    a la derecha — unos pocos usuarios consumen mucho más que la mediana — y
    una normal produciría una población irrealmente homogénea.
    """
    target_kw = spec.target_utilization * spec.rating_kva
    raw = [rng.lognormvariate(0.0, 0.55) for _ in range(spec.service_count)]
    scale = target_kw / sum(raw)

    # Radio de dispersión: la carga industrial ocupa predios grandes.
    radius_km = 0.32 if spec.load_class in (
        LoadClass.INDUSTRIAL, LoadClass.INDUSTRIAL_LIGERO
    ) else 0.14

    for index, weight in enumerate(raw, start=1):
        bearing = rng.uniform(0.0, 2.0 * math.pi)
        # Raíz del uniforme: distribución areal uniforme en el disco. Sin ella
        # los servicios se apiñarían cerca del transformador.
        distance = radius_km * math.sqrt(rng.random())
        s_lat, s_lon = _offset(
            lat, lon,
            north_km=distance * math.cos(bearing),
            east_km=distance * math.sin(bearing),
        )

        contracted = round(weight * scale, 3)
        technology = (
            MeterTechnology.TRIFASICO_GWH0009
            if spec.load_class in (LoadClass.INDUSTRIAL, LoadClass.INDUSTRIAL_LIGERO)
            else MeterTechnology.BIFASICO_GWH0034
            if contracted > 4.0
            else MeterTechnology.MONOFASICO_GWH0034
        )
        tariff = (
            Tariff.DAC
            if spec.load_class is LoadClass.RESIDENCIAL_DENSO and contracted > 6.0
            else spec.load_class.default_tariff
        )

        yield Service(
            id=f"SRV-{transformer_id.removeprefix('TR-')}-{index:02d}",
            transformer_id=transformer_id,
            meter_serial=_meter_serial(rng),
            rpu=f"{rng.randrange(10**11, 10**12)}",
            lat=s_lat,
            lon=s_lon,
            tariff=tariff,
            load_class=spec.load_class,
            meter_technology=technology,
            contracted_kw=contracted,
            phase="ABC"[index % 3],
        )


def _derive_seed(seed: int, key: str) -> int:
    """Semilla estable derivada de la global y un identificador."""
    digest = hashlib.blake2b(f"{seed}:{key}".encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big")


def _stable_angle(key: str) -> float:
    """Ángulo reproducible en [0, 2π) a partir de una cadena."""
    digest = hashlib.blake2b(key.encode(), digest_size=4).digest()
    return 2.0 * math.pi * int.from_bytes(digest, "big") / 2**32


__all__ = [
    "RATINGS_KVA",
    "Feeder",
    "GroundTruth",
    "LinkDegradation",
    "LoadClass",
    "MeterTechnology",
    "Network",
    "OverloadInjection",
    "Service",
    "Substation",
    "SubstationSpec",
    "Tariff",
    "TheftInjection",
    "Transformer",
    "TransformerSpec",
    "build_network",
    "default_ground_truth",
    "default_scenario",
    "nameplate_losses",
]
