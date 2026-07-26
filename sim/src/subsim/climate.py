"""
Forcing climático a partir de datos REDMET reales.

REDMET es la Red de Meteorología y Radiación Solar del SIMAT (Sistema de
Monitoreo Atmosférico de la Ciudad de México). Mide temperatura, humedad
relativa, velocidad y dirección de viento en estaciones distribuidas por la
ZMVM, y publica archivos anuales por parámetro.

    https://datos.cdmx.gob.mx/dataset/redmet

--------------------------------------------------------------------------
FORMATO DE LOS ARCHIVOS
--------------------------------------------------------------------------

Un archivo .xls (OLE2 heredado) por parámetro y por año: `2026TMP.xls`,
`2026RH.xls`, `2026WSP.xls`, `2026WDR.xls`. Cada uno con una sola hoja:

    FECHA   HORA   ACO   AJM   AJU   BJU   ...      <- 2 + 28 columnas
    46023   1      8.1   9.7   -99   14.0  ...
    46023   2      6.8   8.6   -99   13.3  ...

  - `FECHA`: número de serie de Excel, época 1899-12-30.
  - `HORA`: 1 a 24. La hora `h` corresponde al intervalo que TERMINA en `h`,
    es decir a la marca de tiempo `h-1:00` hora local.
  - Columnas 3+: clave de estación de tres letras.
  - `-99` es el centinela de dato faltante. NUNCA es una temperatura válida.

Hora local = America/Mexico_City = UTC-6 fijo. México suprimió el horario de
verano en 2022, así que no hay saltos de DST en el índice.

--------------------------------------------------------------------------
POLÍTICA DE HUECOS
--------------------------------------------------------------------------

Ningún valor rellenado se presenta como medición. Cada muestra lleva su
procedencia en `Provenance`, que se propaga hasta el campo `quality` del
contrato MQTT. El orden de resolución es:

  1. `MEASURED`    — dato de la estación primaria.
  2. `INTERPOLATED`— hueco de hasta `MAX_INTERP_HOURS` horas, interpolado
                     linealmente entre vecinos válidos.
  3. `SUBSTITUTED` — hueco largo, tomado de la siguiente estación de la cadena
                     de respaldo con corrección de sesgo por diferencia de
                     medias en el traslape.
  4. `MISSING`     — no se pudo resolver. Se propaga como `None`, no como cero.

Rellenar en silencio es la forma más fácil de envenenar el entrenamiento de un
modelo físico: el modelo aprende el artefacto del relleno en lugar de la física.
"""

from __future__ import annotations

import datetime as dt
import statistics
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Iterator, Sequence

# ──────────────────────────────────────────────────────────────────────────
# Constantes del formato REDMET
# ──────────────────────────────────────────────────────────────────────────

#: Época de los números de serie de fecha de Excel.
EXCEL_EPOCH = dt.date(1899, 12, 30)

#: Centinela de dato faltante en los archivos REDMET.
MISSING_SENTINEL = -99.0

#: Zona horaria de operación. Fija desde la supresión del horario de verano.
LOCAL_UTC_OFFSET = dt.timedelta(hours=-6)
LOCAL_TZ = dt.timezone(LOCAL_UTC_OFFSET, name="America/Mexico_City")

#: Huecos de hasta esta duración se interpolan; más largos se sustituyen.
MAX_INTERP_HOURS = 3

#: Rangos de validez física. Un valor fuera de rango se trata como faltante
#: aunque no sea el centinela: protege contra fallas de sensor no marcadas.
VALID_RANGES: dict[str, tuple[float, float]] = {
    "TMP": (-15.0, 50.0),    # °C
    "RH": (0.0, 100.0),      # %
    "WSP": (0.0, 40.0),      # m/s
    "WDR": (0.0, 360.0),     # grados
}

PARAMETERS = ("TMP", "RH", "WSP", "WDR")


class Provenance(Enum):
    """Origen de cada muestra. Se propaga al campo `quality` del contrato."""

    MEASURED = "measured"
    INTERPOLATED = "interpolated"
    SUBSTITUTED = "substituted"
    MISSING = "missing"

    @property
    def contract_quality(self) -> str:
        """Traduce a la enumeración `quality` de asyncapi.yaml."""
        return {
            Provenance.MEASURED: "good",
            Provenance.INTERPOLATED: "uncertain",
            Provenance.SUBSTITUTED: "uncertain",
            Provenance.MISSING: "bad",
        }[self]


@dataclass(frozen=True, slots=True)
class Station:
    """Estación REDMET con su ubicación y la división CFE que le corresponde."""

    code: str
    name: str
    lat: float
    lon: float
    elevation_m: int


#: Estaciones relevantes para División Valle de México Norte.
#:
#: La selección se hizo por cobertura real en el archivo 2026: solo seis
#: estaciones tienen los cuatro parámetros por encima del 98.9%
#: (CUT, MGH, UAX, MER, PED, BJU), y de ellas únicamente MGH y CUT están en
#: la mitad norte de la ZMVM.
#:
#: Coordenadas aproximadas al centroide de la alcaldía o municipio sede;
#: sustituir por las oficiales del SIMAT si se requiere precisión geodésica.
STATIONS: dict[str, Station] = {
    "MGH": Station("MGH", "Miguel Hidalgo", 19.4041, -99.2025, 2354),
    "CUT": Station("CUT", "Cuautitlán", 19.7222, -99.1986, 2260),
    "MER": Station("MER", "Merced", 19.4246, -99.1195, 2245),
    "SAG": Station("SAG", "San Agustín", 19.5330, -99.0300, 2241),
    "BJU": Station("BJU", "Benito Juárez", 19.3714, -99.1587, 2250),
    "PED": Station("PED", "Pedregal", 19.3252, -99.2041, 2326),
    "UAX": Station("UAX", "UAM Xochimilco", 19.3046, -99.1039, 2250),
}

#: Cadena de resolución por defecto para Valle de México Norte.
#:
#: MGH es la primaria porque colinda directamente con Azcapotzalco, donde se
#: ubica la subestación simulada, y tiene 100% de cobertura en los cuatro
#: parámetros. CUT y MER son respaldos.
VMN_STATION_CHAIN: tuple[str, ...] = ("MGH", "CUT", "MER")


class ClimateError(Exception):
    """Error del módulo climático."""


@dataclass(frozen=True, slots=True)
class ClimateSample:
    """Una hora de forcing climático con su procedencia."""

    ts: dt.datetime
    temp_c: float | None
    rh_pct: float | None
    wind_ms: float | None
    wind_dir_deg: float | None
    provenance: Provenance
    station: str | None

    @property
    def is_usable(self) -> bool:
        """True si hay al menos temperatura, que es lo que exige el modelo térmico."""
        return self.temp_c is not None


# ──────────────────────────────────────────────────────────────────────────
# Interfaz
# ──────────────────────────────────────────────────────────────────────────


class ClimateProvider(ABC):
    """
    Fuente de forcing climático horario.

    Existe para que el simulador no dependa de que los datos REDMET estén
    presentes: la implementación sintética permite arrancar sin red, y el
    intercambio es de una línea.
    """

    @abstractmethod
    def series(self, start: dt.datetime, end: dt.datetime) -> list[ClimateSample]:
        """Muestras horarias en `[start, end)`, ordenadas y sin huecos de índice."""

    @abstractmethod
    def coverage(self) -> tuple[dt.datetime, dt.datetime]:
        """Rango temporal disponible."""


# ──────────────────────────────────────────────────────────────────────────
# Lectura de los archivos REDMET
# ──────────────────────────────────────────────────────────────────────────


def _excel_serial_to_date(serial: float) -> dt.date:
    return EXCEL_EPOCH + dt.timedelta(days=int(serial))


def _hour_to_timestamp(date: dt.date, hora: int) -> dt.datetime:
    """
    Convierte (FECHA, HORA) de REDMET a marca de tiempo con zona.

    REDMET numera las horas de 1 a 24, donde `h` etiqueta el intervalo que
    termina en `h`. La marca de tiempo del inicio del intervalo es `h-1`.
    """
    if not 1 <= hora <= 24:
        raise ClimateError(f"HORA fuera de rango 1-24: {hora}")
    return dt.datetime(date.year, date.month, date.day, hora - 1, tzinfo=LOCAL_TZ)


def _clean(value: object, parameter: str) -> float | None:
    """Aplica el centinela y el rango de validez física."""
    if not isinstance(value, (int, float)):
        return None
    v = float(value)
    if v == MISSING_SENTINEL:
        return None
    lo, hi = VALID_RANGES[parameter]
    if not lo <= v <= hi:
        return None
    return v


def _read_parameter_file(path: Path, parameter: str) -> dict[str, dict[dt.datetime, float]]:
    """
    Lee un archivo REDMET y devuelve `{estacion: {timestamp: valor}}`.

    Se importa `xlrd` de forma diferida para que el módulo se pueda importar
    en entornos donde solo se use el proveedor sintético.
    """
    try:
        import xlrd
    except ImportError as exc:  # pragma: no cover
        raise ClimateError(
            "Se requiere `xlrd` para leer los .xls heredados de REDMET. "
            "Instalar con: pip install xlrd"
        ) from exc

    if not path.exists():
        raise ClimateError(f"No se encontró el archivo REDMET: {path}")

    sheet = xlrd.open_workbook(str(path)).sheet_by_index(0)
    header = [sheet.cell_value(0, c) for c in range(sheet.ncols)]

    if header[:2] != ["FECHA", "HORA"]:
        raise ClimateError(
            f"Cabecera inesperada en {path.name}: se esperaba "
            f"['FECHA', 'HORA', ...], se encontró {header[:2]}"
        )

    out: dict[str, dict[dt.datetime, float]] = {
        str(header[c]): {} for c in range(2, sheet.ncols)
    }

    for row in range(1, sheet.nrows):
        date = _excel_serial_to_date(sheet.cell_value(row, 0))
        ts = _hour_to_timestamp(date, int(sheet.cell_value(row, 1)))
        for col in range(2, sheet.ncols):
            value = _clean(sheet.cell_value(row, col), parameter)
            if value is not None:
                out[str(header[col])][ts] = value

    return out


# ──────────────────────────────────────────────────────────────────────────
# Proveedor REDMET
# ──────────────────────────────────────────────────────────────────────────


class RedmetProvider(ClimateProvider):
    """
    Forcing climático a partir de los archivos anuales de REDMET.

    Resuelve huecos mediante interpolación corta y sustitución entre estaciones
    con corrección de sesgo, y etiqueta cada muestra con su procedencia.
    """

    def __init__(
        self,
        directory: Path | str,
        year: int,
        station_chain: Sequence[str] = VMN_STATION_CHAIN,
    ) -> None:
        self.directory = Path(directory)
        self.year = year
        self.station_chain = tuple(station_chain)
        if not self.station_chain:
            raise ClimateError("La cadena de estaciones no puede estar vacía.")

        self._data: dict[str, dict[str, dict[dt.datetime, float]]] = {}
        for parameter in PARAMETERS:
            path = self.directory / f"{year}{parameter}.xls"
            self._data[parameter] = _read_parameter_file(path, parameter)

        available = set(self._data["TMP"])
        unknown = [s for s in self.station_chain if s not in available]
        if unknown:
            raise ClimateError(
                f"Estaciones no presentes en los archivos: {unknown}. "
                f"Disponibles: {sorted(available)}"
            )

        self._bias: dict[str, float] = self._compute_bias()

    # ── Corrección de sesgo entre estaciones ──

    def _compute_bias(self) -> dict[str, float]:
        """
        Sesgo de temperatura de cada estación de respaldo respecto a la primaria.

        Se calcula sobre las horas en que ambas reportan. Sustituir CUT por MGH
        sin corregir metería un escalón de varios kelvin en la serie: CUT es un
        sitio más abierto, con enfriamiento radiativo nocturno mucho más fuerte.
        """
        primary = self._data["TMP"][self.station_chain[0]]
        bias = {self.station_chain[0]: 0.0}
        for code in self.station_chain[1:]:
            other = self._data["TMP"][code]
            overlap = [(primary[t] - other[t]) for t in primary.keys() & other.keys()]
            bias[code] = statistics.mean(overlap) if overlap else 0.0
        return bias

    @property
    def station_bias_c(self) -> dict[str, float]:
        """Sesgo aplicado a cada estación de respaldo, en kelvin. Diagnóstico."""
        return dict(self._bias)

    # ── Interfaz ──

    def coverage(self) -> tuple[dt.datetime, dt.datetime]:
        stamps = self._data["TMP"][self.station_chain[0]].keys()
        if not stamps:
            raise ClimateError(
                f"La estación primaria {self.station_chain[0]} no tiene datos de "
                "temperatura en el archivo."
            )
        return min(stamps), max(stamps) + dt.timedelta(hours=1)

    def series(self, start: dt.datetime, end: dt.datetime) -> list[ClimateSample]:
        if start >= end:
            raise ClimateError(f"Rango vacío o invertido: {start} -> {end}")
        return [self._sample(ts) for ts in _hourly_range(start, end)]

    def _sample(self, ts: dt.datetime) -> ClimateSample:
        temp, provenance, station = self._resolve_temperature(ts)
        return ClimateSample(
            ts=ts,
            temp_c=temp,
            rh_pct=self._resolve_simple("RH", ts),
            wind_ms=self._resolve_simple("WSP", ts),
            wind_dir_deg=self._resolve_simple("WDR", ts),
            provenance=provenance,
            station=station,
        )

    def _resolve_temperature(
        self, ts: dt.datetime
    ) -> tuple[float | None, Provenance, str | None]:
        """Aplica la política de huecos documentada en el encabezado del módulo."""
        primary = self.station_chain[0]
        series = self._data["TMP"][primary]

        if ts in series:
            return series[ts], Provenance.MEASURED, primary

        interpolated = _interpolate(series, ts, MAX_INTERP_HOURS)
        if interpolated is not None:
            return interpolated, Provenance.INTERPOLATED, primary

        for code in self.station_chain[1:]:
            backup = self._data["TMP"][code]
            if ts in backup:
                return backup[ts] + self._bias[code], Provenance.SUBSTITUTED, code

        return None, Provenance.MISSING, None

    def _resolve_simple(self, parameter: str, ts: dt.datetime) -> float | None:
        """
        Resolución para los parámetros secundarios.

        Sin corrección de sesgo: humedad y viento no alimentan el modelo térmico
        directamente, y una corrección mal justificada sería peor que el hueco.
        La dirección de viento nunca se interpola — promediar 350° y 10° da 180°,
        que es exactamente el sentido contrario.
        """
        for code in self.station_chain:
            series = self._data[parameter].get(code, {})
            if ts in series:
                return series[ts]
        if parameter != "WDR":
            series = self._data[parameter].get(self.station_chain[0], {})
            return _interpolate(series, ts, MAX_INTERP_HOURS)
        return None

    # ── Diagnóstico ──

    def report(self, start: dt.datetime, end: dt.datetime) -> dict[str, object]:
        """Resumen de calidad del periodo. Útil para validar antes de simular."""
        samples = self.series(start, end)
        counts = {p: 0 for p in Provenance}
        for s in samples:
            counts[s.provenance] += 1
        temps = [s.temp_c for s in samples if s.temp_c is not None]
        n = len(samples)
        return {
            "samples": n,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "provenance_pct": {p.value: round(100 * c / n, 2) for p, c in counts.items()},
            "temp_min_c": min(temps) if temps else None,
            "temp_mean_c": round(statistics.mean(temps), 2) if temps else None,
            "temp_max_c": max(temps) if temps else None,
            "hours_above_30c": sum(1 for t in temps if t > 30.0),
            "station_bias_c": {k: round(v, 2) for k, v in self._bias.items()},
        }


# ──────────────────────────────────────────────────────────────────────────
# Utilidades
# ──────────────────────────────────────────────────────────────────────────


def _hourly_range(start: dt.datetime, end: dt.datetime) -> Iterator[dt.datetime]:
    ts = start
    step = dt.timedelta(hours=1)
    while ts < end:
        yield ts
        ts += step


def _interpolate(
    series: dt.datetime | dict[dt.datetime, float],
    ts: dt.datetime,
    max_hours: int,
) -> float | None:
    """
    Interpolación lineal entre los vecinos válidos más cercanos.

    Devuelve None si el hueco excede `max_hours` en cualquiera de los dos lados,
    en vez de extrapolar. Extrapolar en el borde de un hueco largo es cómo se
    fabrican tendencias que no existen.
    """
    assert isinstance(series, dict)
    if not series:
        return None

    before = after = None
    for offset in range(1, max_hours + 1):
        delta = dt.timedelta(hours=offset)
        if before is None and (ts - delta) in series:
            before = (ts - delta, series[ts - delta])
        if after is None and (ts + delta) in series:
            after = (ts + delta, series[ts + delta])
        if before and after:
            break

    if not (before and after):
        return None

    (t0, v0), (t1, v1) = before, after
    span = (t1 - t0).total_seconds()
    weight = (ts - t0).total_seconds() / span
    return v0 + (v1 - v0) * weight


__all__ = [
    "LOCAL_TZ",
    "MAX_INTERP_HOURS",
    "MISSING_SENTINEL",
    "PARAMETERS",
    "STATIONS",
    "VMN_STATION_CHAIN",
    "ClimateError",
    "ClimateProvider",
    "ClimateSample",
    "Provenance",
    "RedmetProvider",
    "Station",
]
