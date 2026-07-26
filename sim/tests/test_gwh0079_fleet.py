"""
Pruebas de la flota de Tarjetas de Escalamiento y su transporte.

Varias son pruebas de regresión de bugs reales encontrados en el humo inicial.
Están marcadas como tales porque conviene saber que existen por una razón.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest

from subsim.protocols.gwh0079 import (
    Division,
    DownlinkFrame,
    FrameState,
    Technology,
    UplinkFrame,
)
from subsim.protocols.gwh0079_fleet import (
    DEFAULT_REPORT_INTERVAL,
    ENERGY_ROLLOVER,
    MARGINAL_RSSI_DBM,
    NOMINAL_RSSI_DBM,
    Card,
    DiagnosisHint,
    Fleet,
    LinkHealth,
    LinkModel,
    LinkState,
    MeterReading,
    TransportMetadata,
)
from subsim.protocols.gwh0079_server import (
    SimClock,
    SyntheticReadingSource,
    encode_operator_envelope,
)
from subsim.topology import build_network

TZ = dt.timezone(dt.timedelta(hours=-6))
T0 = dt.datetime(2025, 1, 1, tzinfo=TZ)


@pytest.fixture(scope="module")
def network():
    return build_network()


@pytest.fixture
def fleet(network):
    return Fleet(
        network,
        SyntheticReadingSource(DEFAULT_REPORT_INTERVAL, network.seed),
        campaign_start=T0,
    )


def _run(fleet: Fleet, hours: float, start_hour: float = 0.0) -> list:
    ts = T0 + dt.timedelta(hours=start_hour)
    end = T0 + dt.timedelta(hours=start_hour + hours)
    out = []
    while ts < end:
        out.extend(fleet.step(ts))
        ts += dt.timedelta(minutes=15)
    return out


# ──────────────────────────────────────────────────────────────────────────
# Planificación
# ──────────────────────────────────────────────────────────────────────────


def test_todas_las_tarjetas_emiten(fleet) -> None:
    """
    REGRESIÓN. La primera versión calculaba la fase como
    `(segundos_desde_medianoche - offset) % periodo < 1s`. Con pasos de reloj
    iguales al intervalo de reporte, esa expresión es constante por tarjeta y
    solo se cumplía para la que tuviera desfase ~0: emitía 1 de 60 tarjetas.
    """
    emisiones = _run(fleet, hours=6)
    emisores = {e.service_id for e in emisiones}
    assert len(emisores) == len(fleet.cards) == 60


def test_las_rafagas_no_estan_sincronizadas(fleet) -> None:
    """Una flota real no reporta al unísono."""
    emisiones = _run(fleet, hours=2)
    por_instante: dict[dt.datetime, set[str]] = {}
    for e in emisiones:
        por_instante.setdefault(e.ts, set()).add(e.service_id)
    # Ningún instante debería concentrar a toda la flota.
    assert max(len(v) for v in por_instante.values()) < len(fleet.cards)


def test_el_planificador_es_independiente_del_paso(network) -> None:
    """
    Con pasos de 5 y de 15 minutos deben programarse exactamente las mismas
    ráfagas. Si dependiera del paso, el histórico acelerado y el tiempo real
    producirían conjuntos distintos para el mismo periodo, y las corridas
    dejarían de ser comparables.

    Se comparan las horas programadas, no el conteo bruto: cerca del borde de
    la ventana un paso grueso todavía no ha detectado un vencimiento que uno
    fino sí. Esa diferencia es de detección, no de programación.
    """
    def programadas(paso_min: int) -> set[tuple[str, dt.datetime]]:
        f = Fleet(
            network,
            SyntheticReadingSource(DEFAULT_REPORT_INTERVAL, network.seed),
            campaign_start=T0,
        )
        ts, fin = T0, T0 + dt.timedelta(hours=4)
        vistas: set[tuple[str, dt.datetime]] = set()
        while ts < fin:
            for e in f.step(ts):
                vistas.add((e.service_id, e.ts))
            ts += dt.timedelta(minutes=paso_min)
        corte = T0 + dt.timedelta(hours=3)
        return {v for v in vistas if v[1] < corte}

    assert programadas(5) == programadas(15)


def test_la_recuperacion_esta_acotada(network) -> None:
    """
    Un salto grande del reloj no debe volcar un histórico entero de golpe.
    Sin el tope, cambiar `time_factor` en caliente produciría una avalancha.
    """
    f = Fleet(
        network,
        SyntheticReadingSource(DEFAULT_REPORT_INTERVAL, network.seed),
        campaign_start=T0,
    )
    f.step(T0)
    de_golpe = f.step(T0 + dt.timedelta(days=30))
    # 60 tarjetas × 8 slots × ~4 tramas es la cota superior razonable.
    assert len(de_golpe) < 60 * 8 * 5


# ──────────────────────────────────────────────────────────────────────────
# Acumuladores de energía
# ──────────────────────────────────────────────────────────────────────────


def test_el_acumulador_es_monotono(fleet) -> None:
    emisiones = _run(fleet, hours=12)
    sid = "SRV-VMN-0287-01-01"
    lecturas = [
        UplinkFrame.from_bytes(e.raw).decoded["e_active_kwh"]
        for e in emisiones
        if e.service_id == sid
        and e.checksum_valid
        and e.frame.state is FrameState.LECTURA_ACUMULADA
    ]
    assert len(lecturas) > 10
    assert all(b >= a for a, b in zip(lecturas, lecturas[1:]))


def test_la_fraccion_se_arrastra_entre_lecturas() -> None:
    """
    Los registros de la trama son enteros. Truncar en cada intervalo perdería
    hasta 1 kWh por lectura; a 96 lecturas diarias eso deriva el acumulado
    decenas de kWh al mes y arruina el balance energético.
    """
    net = build_network()
    card = Card(
        service=net.services[0],
        division=Division.VALLE_DE_MEXICO_NORTE,
        link=LinkModel("x", seed=1),
    )
    lectura = MeterReading(
        v_a=127.0, i_a=10.0, p_a=1270.0, v_c=0.0, i_c=0.0, p_c=0.0,
        freq_hz=60.0, e_active_delta_kwh=0.4, e_reactive_delta_kvarh=0.0,
    )
    for _ in range(10):
        card.accumulate(lectura)
    # 10 × 0.4 = 4.0 exactos. Truncando cada vez daría 0.
    assert card.e_active_kwh == 4


def test_el_acumulador_da_la_vuelta_en_uint32() -> None:
    net = build_network()
    card = Card(
        service=net.services[0],
        division=Division.VALLE_DE_MEXICO_NORTE,
        link=LinkModel("x", seed=1),
    )
    card.e_active_kwh = ENERGY_ROLLOVER - 2
    card.accumulate(
        MeterReading(127.0, 1.0, 127.0, 0.0, 0.0, 0.0, 60.0, 5.0, 0.0)
    )
    assert card.e_active_kwh == 3
    # Y debe seguir cabiendo en la trama.
    assert len(
        UplinkFrame.from_bytes(
            card.burst(T0, MeterReading(127.0, 1.0, 127.0, 0, 0, 0, 60.0, 0.0, 0.0))[
                -2
            ].to_bytes()
        ).to_bytes()
    ) == 12


# ──────────────────────────────────────────────────────────────────────────
# Composición de la ráfaga
# ──────────────────────────────────────────────────────────────────────────


def test_solo_los_multifasicos_emiten_estado_4(fleet) -> None:
    emisiones = _run(fleet, hours=3)
    for e in emisiones:
        if e.frame.state is FrameState.MEDICION_FASE_C:
            card = fleet.cards[e.service_id]
            assert card.technology.phase_count > 1


def test_la_identificacion_es_diaria_no_por_rafaga(fleet) -> None:
    emisiones = _run(fleet, hours=20)
    ids = [e for e in emisiones if e.frame.state is FrameState.IDENTIFICACION_MEDIDOR]
    lecturas = [e for e in emisiones if e.frame.state is FrameState.LECTURA_ACUMULADA]
    assert 0 < len(ids) <= len(fleet.cards)
    assert len(lecturas) > 10 * len(ids)


def test_toda_trama_entregada_e_intacta_es_decodificable(fleet) -> None:
    for e in _run(fleet, hours=3):
        if e.checksum_valid:
            assert UplinkFrame.from_bytes(e.raw).decoded["verified"] is True


# ──────────────────────────────────────────────────────────────────────────
# Enlace: ventanas temporales
# ──────────────────────────────────────────────────────────────────────────


def test_la_degradacion_respeta_su_ventana(fleet) -> None:
    """
    REGRESIÓN. La primera versión aplicaba las degradaciones desde el instante
    cero, ignorando `start_hour`. El evento detectable no es el estado
    degradado en sí, es la TRANSICIÓN desde el estado sano: sin ella no hay
    nada que detectar.
    """
    _run(fleet, hours=24)
    salud = fleet.health["SRV-VMN-0287-03-07"]  # degrada en h1440
    assert salud.frame_loss_pct < 5.0
    assert salud.diagnosis_hint is DiagnosisHint.UNKNOWN


def test_la_degradacion_se_activa_en_su_hora(fleet) -> None:
    _run(fleet, hours=24)
    fleet.step(T0 + dt.timedelta(hours=1430))
    _run(fleet, hours=30, start_hour=1440)
    salud = fleet.health["SRV-VMN-0287-03-07"]
    assert salud.frame_loss_pct > 20.0


# ──────────────────────────────────────────────────────────────────────────
# Enlace: diagnóstico
# ──────────────────────────────────────────────────────────────────────────


def test_cobertura_mala_se_diagnostica_como_cobertura(fleet) -> None:
    fleet.step(T0)
    fleet.step(T0 + dt.timedelta(hours=1430))
    _run(fleet, hours=36, start_hour=1440)
    salud = fleet.health["SRV-VMN-0287-03-07"]
    assert salud.last_rssi_dbm <= MARGINAL_RSSI_DBM
    assert salud.diagnosis_hint is DiagnosisHint.COVERAGE


def test_manipulacion_se_distingue_por_rssi_sano(fleet) -> None:
    """
    La firma que separa manipulación de cobertura es la discrepancia entre
    capas: transporte sano, aplicación sin dato.
    """
    fleet.step(T0)
    fleet.step(T0 + dt.timedelta(hours=3590))
    _run(fleet, hours=36, start_hour=3600)
    salud = fleet.health["SRV-VMN-0142-03-04"]
    assert salud.last_rssi_dbm > MARGINAL_RSSI_DBM
    assert salud.frame_loss_pct > 50.0
    assert salud.diagnosis_hint is DiagnosisHint.TAMPER_SUSPECTED


def test_un_enlace_lossy_pero_en_linea_igual_se_diagnostica() -> None:
    """
    REGRESIÓN. Con 35% de pérdida, la probabilidad de cuatro fallos
    consecutivos es 1.5%, así que el enlace figura `online` casi siempre. Un
    diagnóstico basado solo en el estado instantáneo dejaría escapar
    exactamente el caso de cobertura intermitente, que es el más común.
    """
    salud = LinkHealth("s", "ABC123", "t")
    ts = T0
    for i in range(100):
        entregada = i % 3 != 0  # ~33% de pérdida
        salud.record_attempt(
            TransportMetadata(-112.0, 2500.0, entregada, False), ts
        )
        ts += dt.timedelta(minutes=15)
    assert salud.state is LinkState.ONLINE
    assert salud.frame_loss_pct > 25.0
    assert salud.diagnosis_hint is DiagnosisHint.COVERAGE


def test_la_salud_usa_ventana_deslizante() -> None:
    """
    Un enlace que estuvo caído y lleva un día sano debe verse sano. Con
    contadores de por vida se vería roto para siempre y el indicador sería
    inútil para operación.
    """
    salud = LinkHealth("s", "ABC123", "t")
    ts = T0
    for _ in range(96):  # 24 h caído
        salud.record_attempt(TransportMetadata(-115.0, 3000.0, False, False), ts)
        ts += dt.timedelta(minutes=15)
    assert salud.frame_loss_pct == 100.0

    for _ in range(96):  # 24 h sano
        salud.record_attempt(TransportMetadata(-75.0, 300.0, True, False), ts)
        ts += dt.timedelta(minutes=15)
    # El corte de la ventana es inclusivo en su extremo, así que puede quedar
    # un intento antiguo dentro. Lo relevante es que el indicador se recupere.
    assert salud.frame_loss_pct < 2.0
    assert salud.state is LinkState.ONLINE


def test_un_enlace_sano_no_produce_diagnostico() -> None:
    salud = LinkHealth("s", "ABC123", "t")
    ts = T0
    for _ in range(50):
        salud.record_attempt(
            TransportMetadata(NOMINAL_RSSI_DBM, 300.0, True, False), ts
        )
        ts += dt.timedelta(minutes=15)
    assert salud.diagnosis_hint is DiagnosisHint.UNKNOWN


def test_trama_corrupta_llega_pero_falla_el_checksum(fleet) -> None:
    """
    La corrupción no es silencio: la trama llega y es evidencia. Debe poder
    inspeccionarse en el canal de diagnóstico.
    """
    fleet.step(T0)
    fleet.step(T0 + dt.timedelta(hours=3590))
    emisiones = _run(fleet, hours=36, start_hour=3600)
    corruptas = [e for e in emisiones if not e.checksum_valid]
    assert corruptas, "el escenario de manipulación debe producir tramas corruptas"
    for e in corruptas:
        assert len(e.raw) == 12
        assert e.metadata.delivered is True


# ──────────────────────────────────────────────────────────────────────────
# Downlink
# ──────────────────────────────────────────────────────────────────────────


def test_solo_responde_la_tarjeta_destinataria(fleet, network) -> None:
    """
    Todas las tarjetas de una división pueden ver el mismo canal. Si respondiera
    cualquiera, una instrucción rompería la flota entera.
    """
    objetivo = network.services[3]
    frame = DownlinkFrame.meter_id_request(
        Division.VALLE_DE_MEXICO_NORTE,
        Technology.BIFASICO_GWH0034,
        objetivo.meter_serial,
    )
    respuestas = fleet.dispatch(frame)
    assert len(respuestas) == 1
    assert respuestas[0].decoded["meter_serial"] == objetivo.meter_serial


def test_serial_desconocido_no_obtiene_respuesta(fleet) -> None:
    frame = DownlinkFrame.meter_id_request(
        Division.VALLE_DE_MEXICO_NORTE, Technology.BIFASICO_GWH0034, "ZZZZZZ"
    )
    assert fleet.dispatch(frame) == []


def test_la_orden_de_relevador_conmuta_el_estado(fleet, network) -> None:
    objetivo = network.services[0]
    card = fleet.cards[objetivo.id]
    assert card.relay_open is False

    frame = DownlinkFrame(
        division=Division.VALLE_DE_MEXICO_NORTE,
        technology=Technology.BIFASICO_GWH0034,
        meter_cmd=FrameState.APERTURA_RELEVADORES.value,
        card_cmd=0x0,
        payload=objetivo.meter_serial.encode("ascii"),
    )
    respuestas = fleet.dispatch(frame)
    assert card.relay_open is True
    # La especificación anexa la lectura activa del momento de la ejecución.
    assert respuestas[0].state is FrameState.LECTURA_ACUMULADA


# ──────────────────────────────────────────────────────────────────────────
# Transporte
# ──────────────────────────────────────────────────────────────────────────


def test_el_envolvente_del_operador_lleva_lo_que_no_cabe_en_la_trama(fleet) -> None:
    """
    RSSI y latencia son de la capa de transporte. Sin ellos no se puede separar
    cobertura de manipulación, así que el gateway debe consumir este modo.
    """
    emision = _run(fleet, hours=1)[0]
    linea = encode_operator_envelope(emision)
    assert linea.endswith(b"\n")

    payload = json.loads(linea)
    assert payload["direction"] == "uplink"
    assert set(payload) >= {
        "ts", "meter_serial", "hex", "checksum_valid", "rssi_dbm", "latency_ms",
    }
    # El hex debe reconstruir la trama exacta.
    assert bytes.fromhex(payload["hex"].replace(" ", "")) == emision.raw


def test_el_reloj_no_consulta_el_reloj_de_pared() -> None:
    """El tiempo simulado avanza en pasos exactos; es lo que hace reproducible."""
    reloj = SimClock(start=T0, step=dt.timedelta(minutes=15), time_factor=900.0)
    assert reloj.now == T0
    reloj.advance()
    assert reloj.now == T0 + dt.timedelta(minutes=15)
    assert reloj.wall_delay == pytest.approx(1.0)


def test_time_factor_invalido_es_rechazado() -> None:
    with pytest.raises(ValueError):
        SimClock(start=T0, time_factor=0.0)


# ──────────────────────────────────────────────────────────────────────────
# Determinismo
# ──────────────────────────────────────────────────────────────────────────


def test_dos_corridas_producen_las_mismas_tramas(network) -> None:
    def corrida():
        f = Fleet(
            network,
            SyntheticReadingSource(DEFAULT_REPORT_INTERVAL, network.seed),
            campaign_start=T0,
        )
        return [e.raw for e in _run(f, hours=6)]

    assert corrida() == corrida()
