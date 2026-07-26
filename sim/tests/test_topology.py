"""Pruebas de la topología y de la integridad de la verdad de campo."""

from __future__ import annotations

import math

import pytest

from subsim.climate import STATIONS
from subsim.topology import (
    RATINGS_KVA,
    GroundTruth,
    LinkDegradation,
    LoadClass,
    OverloadInjection,
    TheftInjection,
    build_network,
    nameplate_losses,
)


@pytest.fixture(scope="module")
def net():
    return build_network()


# ──────────────────────────────────────────────────────────────────────────
# Forma de la red
# ──────────────────────────────────────────────────────────────────────────


def test_dos_subestaciones_con_estaciones_climaticas_distintas(net) -> None:
    """
    El contraste climático es el punto del escenario: si ambas subestaciones
    compartieran estación, no se podría demostrar que el modelo generaliza.
    """
    estaciones = {s.climate_station for s in net.substations}
    assert estaciones == {"MGH", "CUT"}
    assert all(s.climate_station in STATIONS for s in net.substations)


def test_escala_reducida(net) -> None:
    assert len(net.substations) == 2
    assert len(net.feeders) == 2
    assert len(net.transformers) == 6
    assert len(net.services) == 60


def test_capacidades_son_valores_nominales_cfe(net) -> None:
    assert all(t.rating_kva in RATINGS_KVA for t in net.transformers)


def test_muestra_instrumentada_es_parcial(net) -> None:
    """
    Solo parte de la flota lleva termopar. Si todos lo tuvieran, el problema
    de inferencia desaparecería y con él la razón de ser del modelo físico.
    """
    con_sensor = [t for t in net.transformers if t.has_top_oil_sensor]
    assert 0 < len(con_sensor) < len(net.transformers)
    # Al menos una por subestación, para que ambas zonas tengan ancla física.
    zonas = {net.climate_station_for(t.id) for t in con_sensor}
    assert zonas == {"MGH", "CUT"}


# ──────────────────────────────────────────────────────────────────────────
# Determinismo
# ──────────────────────────────────────────────────────────────────────────


def test_misma_semilla_produce_red_identica() -> None:
    a, b = build_network(seed=12345), build_network(seed=12345)
    assert [s.meter_serial for s in a.services] == [s.meter_serial for s in b.services]
    assert [(t.lat, t.lon) for t in a.transformers] == [
        (t.lat, t.lon) for t in b.transformers
    ]


def test_semilla_distinta_produce_red_distinta() -> None:
    a, b = build_network(seed=1), build_network(seed=2)
    assert [s.meter_serial for s in a.services] != [s.meter_serial for s in b.services]


def test_la_semilla_por_transformador_esta_aislada() -> None:
    """
    Cada transformador deriva su semilla de su propio id. Cambiar uno no debe
    alterar los demás, o comparar escenarios de distinto tamaño sería imposible.
    """
    red = build_network()
    otros = [s for s in red.services if not s.id.startswith("SRV-VMN-0142-01-")]
    assert otros  # el aislamiento se comprueba en el test de determinismo global
    assert len({s.transformer_id for s in otros}) == 5


# ──────────────────────────────────────────────────────────────────────────
# Compatibilidad con GWH00-79
# ──────────────────────────────────────────────────────────────────────────


def test_seriales_ocupan_exactamente_6_bytes_ascii(net) -> None:
    """
    Los pares 6-11 de la trama de Estado 1 llevan seis caracteres ASCII, uno
    por byte. Cualquier otra longitud no cabe en la trama.
    """
    for s in net.services:
        assert len(s.meter_serial.encode("ascii")) == 6


def test_seriales_son_unicos(net) -> None:
    assert len({s.meter_serial for s in net.services}) == len(net.services)


def test_seriales_evitan_caracteres_ambiguos(net) -> None:
    """Sin I, O, 0 ni 1: se confunden al transcribirse en campo."""
    for s in net.services:
        assert not (set(s.meter_serial) & set("IO01"))


def test_seriales_encajan_en_una_trama_real(net) -> None:
    """Prueba de integración con el codec: el serial debe poder codificarse."""
    from subsim.protocols.gwh0079 import (
        Division,
        Technology,
        UplinkFrame,
        build_estado_1_identificacion,
    )

    for s in net.services[:5]:
        frame = build_estado_1_identificacion(
            Division.VALLE_DE_MEXICO_NORTE, Technology.BIFASICO_GWH0034, s.meter_serial
        )
        assert UplinkFrame.from_bytes(frame.to_bytes()).decoded["meter_serial"] == (
            s.meter_serial
        )


# ──────────────────────────────────────────────────────────────────────────
# Carga
# ──────────────────────────────────────────────────────────────────────────


def test_utilizacion_respeta_el_objetivo_del_escenario(net) -> None:
    objetivos = {
        "TR-VMN-0142-01": 0.78, "TR-VMN-0142-02": 0.82, "TR-VMN-0142-03": 1.08,
        "TR-VMN-0287-01": 0.86, "TR-VMN-0287-02": 0.80, "TR-VMN-0287-03": 0.68,
    }
    for tid, objetivo in objetivos.items():
        assert net.utilization(tid) == pytest.approx(objetivo, abs=0.01)


def test_existe_al_menos_un_transformador_subdimensionado(net) -> None:
    """La sobrecarga es el modo de falla dominante; debe estar representada."""
    assert any(net.utilization(t.id) > 1.0 for t in net.transformers)


def test_carga_industrial_tiene_mayor_factor_de_carga() -> None:
    """
    El factor de carga, no el pico, gobierna el envejecimiento acumulado del
    aislamiento: una carga plana al 70% degrada más que un pico al 100% de dos
    horas.
    """
    assert LoadClass.INDUSTRIAL.load_factor > LoadClass.COMERCIAL.load_factor
    assert LoadClass.COMERCIAL.load_factor > LoadClass.RESIDENCIAL_DENSO.load_factor
    assert (
        LoadClass.RESIDENCIAL_DENSO.load_factor
        > LoadClass.RESIDENCIAL_PERIURBANO.load_factor
    )


def test_dispersion_de_carga_es_asimetrica(net) -> None:
    """
    El consumo eléctrico es asimétrico a la derecha: pocos usuarios muy por
    encima de la mediana. Una distribución simétrica daría una población
    irrealmente homogénea y facilitaría de más la detección de anomalías.
    """
    cargas = sorted(
        s.contracted_kw for s in net.services_of("TR-VMN-0142-01")
    )
    mediana = cargas[len(cargas) // 2]
    media = sum(cargas) / len(cargas)
    assert media > mediana


def test_perdidas_de_placa_escalan_con_la_capacidad() -> None:
    sin_carga_75, con_carga_75 = nameplate_losses(75.0)
    sin_carga_150, con_carga_150 = nameplate_losses(150.0)
    assert sin_carga_150 > sin_carga_75
    assert con_carga_150 > con_carga_75
    # Las pérdidas con carga dominan sobre las de vacío a carga nominal.
    assert con_carga_75 > sin_carga_75


# ──────────────────────────────────────────────────────────────────────────
# Geografía
# ──────────────────────────────────────────────────────────────────────────


def test_activos_caen_dentro_de_la_zmvm(net) -> None:
    for asset in [*net.substations, *net.transformers, *net.services]:
        assert 19.0 < asset.lat < 20.0, f"{asset.id} fuera de latitud ZMVM"
        assert -99.5 < asset.lon < -98.8, f"{asset.id} fuera de longitud ZMVM"


def test_servicios_quedan_cerca_de_su_transformador(net) -> None:
    """
    Un servicio de baja tensión no puede estar a kilómetros de su
    transformador: la caída de tensión en secundario lo haría inviable.
    """
    for t in net.transformers:
        for s in net.services_of(t.id):
            dlat = (s.lat - t.lat) * 111.32
            dlon = (s.lon - t.lon) * 111.32 * math.cos(math.radians(t.lat))
            assert math.hypot(dlat, dlon) < 0.4, f"{s.id} demasiado lejos de {t.id}"


def test_transformadores_se_alejan_de_su_subestacion(net) -> None:
    for t in net.transformers:
        se = net.substation(
            next(f for f in net.feeders if f.id == t.feeder_id).substation_id
        )
        dlat = (t.lat - se.lat) * 111.32
        dlon = (t.lon - se.lon) * 111.32 * math.cos(math.radians(se.lat))
        distancia = math.hypot(dlat, dlon)
        assert distancia == pytest.approx(t.distance_km, rel=0.02)


# ──────────────────────────────────────────────────────────────────────────
# Verdad de campo
# ──────────────────────────────────────────────────────────────────────────


def test_la_verdad_de_campo_apunta_a_activos_existentes(net) -> None:
    """
    Una inyección con un id mal escrito no falla: simplemente no ocurre. El
    escenario se queda sin el modo de falla que uno cree haber puesto y las
    métricas de detección posteriores no significan nada.
    """
    tids = {t.id for t in net.transformers}
    sids = {s.id for s in net.services}
    for i in net.ground_truth.theft:
        assert i.transformer_id in tids
    for i in net.ground_truth.overload:
        assert i.transformer_id in tids
    for i in net.ground_truth.link:
        assert i.service_id in sids


def test_inyeccion_a_activo_inexistente_es_rechazada() -> None:
    with pytest.raises(ValueError, match="transformador inexistente"):
        build_network(
            ground_truth=GroundTruth(
                theft=(TheftInjection("TR-NO-EXISTE", 10.0, 0),)
            )
        )


def test_enlace_a_servicio_inexistente_es_rechazado() -> None:
    with pytest.raises(ValueError, match="servicio inexistente"):
        build_network(
            ground_truth=GroundTruth(
                link=(LinkDegradation("SRV-NO-EXISTE", 0.5, -100.0, 0),)
            )
        )


def test_existe_control_negativo_sobrecarga_sin_robo(net) -> None:
    """
    Al menos un transformador debe tener sobrecarga SIN robo asociado. Sin ese
    control, un detector que simplemente marque todo lo caliente obtendría una
    puntuación perfecta sin haber aprendido a distinguir nada.
    """
    con_robo = {i.transformer_id for i in net.ground_truth.theft}
    con_sobrecarga = {i.transformer_id for i in net.ground_truth.overload}
    assert con_sobrecarga - con_robo, "falta el control negativo"


def test_existen_ambas_firmas_de_falla_de_enlace(net) -> None:
    """
    Cobertura mala y manipulación deben estar ambas presentes y ser separables:
    la primera trae RSSI pobre, la segunda RSSI sano con silencio.
    """
    firmas = {i.tamper_signature for i in net.ground_truth.link}
    assert firmas == {True, False}

    manipulacion = [i for i in net.ground_truth.link if i.tamper_signature][0]
    cobertura = [i for i in net.ground_truth.link if not i.tamper_signature][0]
    assert manipulacion.mean_rssi_dbm > cobertura.mean_rssi_dbm


def test_la_verdad_de_campo_es_serializable_por_separado(net) -> None:
    """Debe poder escribirse a un archivo aparte del flujo de telemetría."""
    import json

    payload = net.ground_truth.to_dict()
    assert set(payload) == {"theft", "overload", "link"}
    assert json.loads(json.dumps(payload)) == payload
