"""
Pruebas del parser REDMET contra los archivos reales de 2026.

Se saltan automáticamente si los .xls no están presentes, para que el repo
siga siendo clonable y testeable sin los datos.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from subsim.climate import (
    LOCAL_TZ,
    MISSING_SENTINEL,
    VALID_RANGES,
    ClimateError,
    Provenance,
    RedmetProvider,
    _clean,
    _excel_serial_to_date,
    _hour_to_timestamp,
    _interpolate,
)

DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "climate"

requires_data = pytest.mark.skipif(
    not (DATA_DIR / "2026TMP.xls").exists(),
    reason="Archivos REDMET no presentes en data/climate/",
)


@pytest.fixture(scope="module")
def provider() -> RedmetProvider:
    return RedmetProvider(DATA_DIR, 2026)


# ──────────────────────────────────────────────────────────────────────────
# Conversiones de formato — no requieren los datos
# ──────────────────────────────────────────────────────────────────────────


def test_serial_de_excel_a_fecha() -> None:
    """46023 es el primer FECHA del archivo 2026 y debe ser 2026-01-01."""
    assert _excel_serial_to_date(46023) == dt.date(2026, 1, 1)


def test_hora_redmet_es_fin_de_intervalo() -> None:
    """
    HORA va de 1 a 24 y etiqueta el intervalo que TERMINA en esa hora.

    Confundir esto desplaza toda la serie una hora, lo que en un modelo térmico
    con constante de tiempo de horas produce un sesgo sistemático en el ajuste.
    """
    assert _hour_to_timestamp(dt.date(2026, 1, 1), 1).hour == 0
    assert _hour_to_timestamp(dt.date(2026, 1, 1), 24).hour == 23


@pytest.mark.parametrize("hora", [0, 25, -1])
def test_hora_fuera_de_rango_falla(hora: int) -> None:
    with pytest.raises(ClimateError):
        _hour_to_timestamp(dt.date(2026, 1, 1), hora)


def test_timestamps_llevan_zona_horaria_fija() -> None:
    ts = _hour_to_timestamp(dt.date(2026, 7, 15), 12)
    assert ts.utcoffset() == dt.timedelta(hours=-6)


def test_centinela_menos_99_no_es_temperatura() -> None:
    """-99 es faltante, nunca un valor. Tratarlo como dato arruinaría el ajuste."""
    assert _clean(MISSING_SENTINEL, "TMP") is None
    assert _clean(-99.0, "RH") is None


def test_valores_fuera_de_rango_fisico_se_descartan() -> None:
    """Protege contra fallas de sensor que no usan el centinela."""
    assert _clean(85.0, "TMP") is None      # imposible en el Valle
    assert _clean(150.0, "RH") is None      # >100% no existe
    assert _clean(25.0, "TMP") == 25.0
    for parametro, (lo, hi) in VALID_RANGES.items():
        assert _clean(lo, parametro) == lo
        assert _clean(hi, parametro) == hi


def test_interpolacion_respeta_el_hueco_maximo() -> None:
    base = dt.datetime(2026, 1, 1, tzinfo=LOCAL_TZ)
    serie = {base: 10.0, base + dt.timedelta(hours=2): 20.0}
    objetivo = base + dt.timedelta(hours=1)
    assert _interpolate(serie, objetivo, 3) == pytest.approx(15.0)


def test_no_extrapola_en_hueco_largo() -> None:
    """Sin vecino de un lado devuelve None; extrapolar fabrica tendencias falsas."""
    base = dt.datetime(2026, 1, 1, tzinfo=LOCAL_TZ)
    serie = {base: 10.0}
    assert _interpolate(serie, base + dt.timedelta(hours=1), 3) is None


# ──────────────────────────────────────────────────────────────────────────
# Contra los datos reales
# ──────────────────────────────────────────────────────────────────────────


@requires_data
def test_cobertura_es_enero_febrero_2026(provider: RedmetProvider) -> None:
    lo, hi = provider.coverage()
    assert lo == dt.datetime(2026, 1, 1, 0, tzinfo=LOCAL_TZ)
    assert hi == dt.datetime(2026, 3, 1, 0, tzinfo=LOCAL_TZ)


@requires_data
def test_serie_horaria_continua_sin_huecos_de_indice(provider: RedmetProvider) -> None:
    lo, hi = provider.coverage()
    muestras = provider.series(lo, hi)
    assert len(muestras) == 1416          # 59 días × 24 h
    for anterior, siguiente in zip(muestras, muestras[1:]):
        assert siguiente.ts - anterior.ts == dt.timedelta(hours=1)


@requires_data
def test_estacion_primaria_no_requiere_relleno(provider: RedmetProvider) -> None:
    """MGH tiene 100% de cobertura: toda muestra debe ser medida."""
    lo, hi = provider.coverage()
    muestras = provider.series(lo, hi)
    assert all(m.provenance is Provenance.MEASURED for m in muestras)
    assert all(m.station == "MGH" for m in muestras)


@requires_data
def test_temperaturas_en_rango_plausible_de_invierno(provider: RedmetProvider) -> None:
    lo, hi = provider.coverage()
    temps = [m.temp_c for m in provider.series(lo, hi) if m.temp_c is not None]
    assert -5.0 < min(temps) < 10.0
    assert 25.0 < max(temps) < 35.0
    assert 12.0 < sum(temps) / len(temps) < 22.0


@requires_data
def test_ciclo_diurno_tiene_la_fase_correcta(provider: RedmetProvider) -> None:
    """
    El mínimo debe caer de madrugada y el máximo por la tarde.

    Es la prueba que atrapa un desplazamiento de índice horario, que de otro
    modo pasaría desapercibido y sesgaría el ajuste del modelo térmico.
    """
    lo, hi = provider.coverage()
    por_hora: dict[int, list[float]] = {}
    for m in provider.series(lo, hi):
        if m.temp_c is not None:
            por_hora.setdefault(m.ts.hour, []).append(m.temp_c)

    medias = {h: sum(v) / len(v) for h, v in por_hora.items()}
    hora_min = min(medias, key=medias.__getitem__)
    hora_max = max(medias, key=medias.__getitem__)

    assert 4 <= hora_min <= 8, f"Mínimo diurno en hora {hora_min}, se esperaba madrugada"
    assert 14 <= hora_max <= 18, f"Máximo diurno en hora {hora_max}, se esperaba tarde"


@requires_data
def test_correccion_de_sesgo_entre_estaciones(provider: RedmetProvider) -> None:
    """
    CUT corre notablemente más frío que MGH: sitio más abierto, enfriamiento
    radiativo nocturno más fuerte. Sustituir sin corregir metería un escalón
    de varios kelvin en la serie.
    """
    sesgo = provider.station_bias_c
    assert sesgo["MGH"] == 0.0
    assert 2.0 < sesgo["CUT"] < 5.0
    assert abs(sesgo["MER"]) < 1.5


@requires_data
def test_la_ventana_no_tiene_estres_termico(provider: RedmetProvider) -> None:
    """
    Hallazgo documentado, no un defecto.

    IEEE C57.91 usa 30 °C como ambiente de referencia. En enero-febrero el
    ambiente nunca lo alcanza, así que el factor de envejecimiento se queda muy
    por debajo de 1 y la pérdida de vida del aislamiento es despreciable.

    Esta prueba fija ese hecho: si algún día pasa, es que se cargó el archivo
    de la temporada cálida y la narrativa térmica ya es viable.
    """
    lo, hi = provider.coverage()
    assert provider.report(lo, hi)["hours_above_30c"] == 0


@requires_data
def test_reporte_de_calidad(provider: RedmetProvider) -> None:
    lo, hi = provider.coverage()
    rep = provider.report(lo, hi)
    assert rep["samples"] == 1416
    assert rep["provenance_pct"]["measured"] == 100.0
    assert rep["provenance_pct"]["missing"] == 0.0


@requires_data
def test_rango_invertido_falla(provider: RedmetProvider) -> None:
    lo, _ = provider.coverage()
    with pytest.raises(ClimateError):
        provider.series(lo, lo - dt.timedelta(hours=1))


@requires_data
def test_estacion_inexistente_falla_ruidosamente() -> None:
    with pytest.raises(ClimateError, match="no presentes"):
        RedmetProvider(DATA_DIR, 2026, station_chain=("ZZZ",))
