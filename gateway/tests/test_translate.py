"""Pruebas del traductor GWH00-79 → contrato MQTT. Lógica pura, sin broker."""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sim" / "src"))

from gwgateway.runner import decode_envelope, substation_of_topic  # noqa: E402
from gwgateway.translate import (  # noqa: E402
    BurstCoalescer,
    Quality,
    TopicBuilder,
    Translator,
    division_slug,
)
from subsim.topology import build_network  # noqa: E402

TZ = dt.timezone(dt.timedelta(hours=-6))
T0 = dt.datetime(2025, 1, 1, tzinfo=TZ)

#: Vector oficial de la especificación: Estado 2, reactiva 50, activa 500.
VECTOR_OFICIAL = "04 20 FF 00 00 00 32 00 00 01 F4 B6"


@pytest.fixture(scope="module")
def network():
    return build_network()


@pytest.fixture
def translator(network):
    return Translator(network)


def _envelope(hex_frame: str, service_id: str, serial: str, ts: dt.datetime) -> bytes:
    return json.dumps(
        {
            "ts": ts.isoformat(),
            "direction": "uplink",
            "meter_serial": serial,
            "service_id": service_id,
            "hex": hex_frame,
            "rssi_dbm": -78.5,
            "latency_ms": 320.0,
        }
    ).encode()


# ──────────────────────────────────────────────────────────────────────────
# Tópicos
# ──────────────────────────────────────────────────────────────────────────


def test_el_slug_de_division_es_minusculas_con_guiones() -> None:
    assert division_slug("VALLE_DE_MEXICO_NORTE") == "valle-de-mexico-norte"


def test_el_topico_refleja_la_jerarquia_del_contrato(network) -> None:
    topics = TopicBuilder(network)
    topico = topics.service("SRV-VMN-0142-01-01", "telemetry")
    assert topico == (
        "sdt/v1/valle-de-mexico-norte/SE-VMN-01/ALM-VMN-0142/"
        "TR-VMN-0142-01/SRV-VMN-0142-01-01/telemetry"
    )


def test_los_niveles_usan_los_mismos_ids_que_la_api_rest(network) -> None:
    """
    Simetría deliberada: un id obtenido por REST debe convertirse en tópico sin
    traducción. Es lo que permite al visualizador suscribirse a lo que acaba de
    cargar del catálogo.
    """
    topics = TopicBuilder(network)
    for service in network.services:
        partes = topics.service(service.id, "telemetry").split("/")
        assert partes[-2] == service.id
        assert partes[-3] == service.transformer_id


def test_los_canales_sin_subestacion_se_identifican() -> None:
    assert substation_of_topic("sdt/v1/valle-de-mexico-norte/raw/gwh0079") is None
    assert substation_of_topic("sdt/v1/system/status") is None
    assert (
        substation_of_topic("sdt/v1/valle-de-mexico-norte/SE-VMN-01/birth")
        == "SE-VMN-01"
    )


# ──────────────────────────────────────────────────────────────────────────
# Decodificación del envolvente
# ──────────────────────────────────────────────────────────────────────────


def test_decodifica_el_vector_oficial() -> None:
    envelope = decode_envelope(_envelope(VECTOR_OFICIAL, "SRV-X", "ABC123", T0))
    assert envelope is not None
    assert envelope["checksum_valid"] is True
    assert envelope["decoded"]["e_active_kwh"] == 500
    assert envelope["decoded"]["e_reactive_kvarh"] == 50


def test_una_trama_corrupta_no_se_descarta() -> None:
    """
    El canal crudo existe para exhibirla. Descartarla en el gateway borraría la
    evidencia de manipulación antes de que nadie la viera.
    """
    corrupta = VECTOR_OFICIAL.replace("F4", "F5")
    envelope = decode_envelope(_envelope(corrupta, "SRV-X", "ABC123", T0))
    assert envelope is not None
    assert envelope["checksum_valid"] is False
    assert "checksum" in envelope["decode_error"]


def test_hex_invalido_se_marca_sin_reventar() -> None:
    envelope = decode_envelope(_envelope("ZZ ZZ", "SRV-X", "ABC123", T0))
    assert envelope is not None
    assert envelope["decode_error"] == "hex_invalido"


def test_linea_no_json_se_descarta_sin_reventar() -> None:
    assert decode_envelope(b"esto no es json\n") is None


def test_envolvente_sin_hex_se_descarta() -> None:
    assert decode_envelope(json.dumps({"ts": T0.isoformat()}).encode()) is None


# ──────────────────────────────────────────────────────────────────────────
# Fusión de ráfagas
# ──────────────────────────────────────────────────────────────────────────


def test_una_rafaga_completa_produce_una_sola_muestra(translator, network) -> None:
    servicio = next(
        s for s in network.services if s.meter_technology.value.startswith("BIFASICO")
    )
    ts = T0
    tramas = [
        ("04 20 FF 00 00 00 32 00 00 01 F4 B6", 2),
        ("04 30 00 04 F9 00 01 CC 00 02 26 DA", 3),
        ("04 40 00 04 F7 00 01 B6 00 02 26 E2", 4),
    ]
    telemetria = []
    for hex_frame, _ in tramas:
        env = decode_envelope(
            _envelope(hex_frame, servicio.id, servicio.meter_serial, ts)
        )
        telemetria += [
            m for m in translator.on_frame(env) if m.topic.endswith("/telemetry")
        ]

    assert len(telemetria) == 1
    payload = telemetria[0].payload
    assert payload["quality"] == Quality.GOOD
    assert payload["frame_states"] == [2, 3, 4]
    # Energía del Estado 2 y magnitudes de los Estados 3 y 4, en un solo objeto.
    assert payload["e_active_kwh"] == 500
    assert "v_a" in payload and "v_c" in payload


def test_una_rafaga_incompleta_sale_marcada_uncertain(translator, network) -> None:
    """
    Si se pierde una trama, la muestra sale parcial. Los campos ausentes se
    omiten, nunca se envían en cero: distinguir "sin dato" de "cero" es lo que
    evita acusar de robo a un medidor que solo tuvo mala cobertura.
    """
    servicio = next(
        s for s in network.services if s.meter_technology.value.startswith("BIFASICO")
    )
    # Solo el Estado 2, y luego una trama del siguiente instante que la cierra.
    for ts in (T0, T0 + dt.timedelta(minutes=15)):
        env = decode_envelope(
            _envelope(VECTOR_OFICIAL, servicio.id, servicio.meter_serial, ts)
        )
        mensajes = translator.on_frame(env)
        telemetria = [m for m in mensajes if m.topic.endswith("/telemetry")]
        if telemetria:
            payload = telemetria[0].payload
            assert payload["quality"] == Quality.UNCERTAIN
            assert payload["frame_states"] == [2]
            assert "v_a" not in payload
            assert "i_a" not in payload
            return
    pytest.fail("la muestra parcial nunca se cerró")


def test_los_monofasicos_no_esperan_el_estado_4(translator, network) -> None:
    """
    REGRESIÓN de diseño. Un medidor monofásico nunca emite el Estado 4.
    Esperarlo lo dejaría eternamente incompleto y marcaría toda su telemetría
    como `uncertain`, contaminando el indicador de calidad de la flota entera.
    """
    servicio = next(
        s
        for s in network.services
        if s.meter_technology.value.startswith("MONOFASICO")
    )
    telemetria = []
    for hex_frame in (
        "04 20 FF 00 00 00 32 00 00 01 F4 B6",
        "04 30 00 04 F9 00 01 CC 00 02 26 DA",
    ):
        env = decode_envelope(
            _envelope(hex_frame, servicio.id, servicio.meter_serial, T0)
        )
        telemetria += [
            m for m in translator.on_frame(env) if m.topic.endswith("/telemetry")
        ]

    assert len(telemetria) == 1
    assert telemetria[0].payload["quality"] == Quality.GOOD
    assert telemetria[0].payload["frame_states"] == [2, 3]


def test_el_estado_1_no_abre_ni_cierra_muestra(translator, network) -> None:
    """La identificación confirma identidad; no aporta medición."""
    servicio = network.services[0]
    env = decode_envelope(
        _envelope("04 10 FF FF FF 53 4C 52 42 4B 39 38", servicio.id, "SLRBK9", T0)
    )
    mensajes = translator.on_frame(env)
    assert not [m for m in mensajes if m.topic.endswith("/telemetry")]
    assert translator.coalescer.open_count == 0


def test_el_fusionador_desaloja_muestras_vencidas() -> None:
    """Ninguna muestra puede quedarse dentro indefinidamente."""
    coalescer = BurstCoalescer(timeout=dt.timedelta(seconds=30))
    list(
        coalescer.offer(
            "SRV-A", "AAA111", T0, 2, {"e_active_kwh": 1}, frozenset({2, 3, 4})
        )
    )
    assert coalescer.open_count == 1

    salidas = list(
        coalescer.offer(
            "SRV-B", "BBB222", T0 + dt.timedelta(minutes=5), 2,
            {"e_active_kwh": 2}, frozenset({2, 3, 4}),
        )
    )
    assert any(s.service_id == "SRV-A" for s in salidas)


def test_el_fusionador_acota_las_muestras_abiertas() -> None:
    """Un flujo con marcas erráticas no debe hacer crecer el búfer sin límite."""
    coalescer = BurstCoalescer(timeout=dt.timedelta(days=365), max_open=5)
    for i in range(50):
        list(
            coalescer.offer(
                f"SRV-{i}", "AAA111", T0, 2, {"e_active_kwh": i},
                frozenset({2, 3, 4}),
            )
        )
    assert coalescer.open_count <= 5


def test_drain_publica_lo_pendiente(translator, network) -> None:
    """
    Perder muestras a medio fusionar en el apagado sesgaría el histórico justo
    en los bordes de cada corrida.
    """
    servicio = network.services[0]
    env = decode_envelope(
        _envelope(VECTOR_OFICIAL, servicio.id, servicio.meter_serial, T0)
    )
    translator.on_frame(env)
    pendientes = translator.flush()
    assert len(pendientes) == 1
    assert pendientes[0].payload["quality"] == Quality.UNCERTAIN


# ──────────────────────────────────────────────────────────────────────────
# Envolvente del contrato
# ──────────────────────────────────────────────────────────────────────────


def test_la_telemetria_lleva_el_envolvente_completo(translator, network) -> None:
    servicio = network.services[0]
    for hex_frame in (
        "04 20 FF 00 00 00 32 00 00 01 F4 B6",
        "04 30 00 04 F9 00 01 CC 00 02 26 DA",
        "04 40 00 04 F7 00 01 B6 00 02 26 E2",
    ):
        env = decode_envelope(
            _envelope(hex_frame, servicio.id, servicio.meter_serial, T0)
        )
        mensajes = [
            m for m in translator.on_frame(env) if m.topic.endswith("/telemetry")
        ]
    payload = mensajes[0].payload
    assert set(payload) >= {"ts", "ingested_ts", "seq", "asset_id", "quality"}
    assert payload["asset_id"] == servicio.id


def test_la_secuencia_es_monotona(translator, network) -> None:
    """Un salto indica pérdida; un retroceso, reinicio del publicador."""
    seqs = []
    for i, servicio in enumerate(network.services[:6]):
        ts = T0 + dt.timedelta(minutes=15 * i)
        for hex_frame in (
            "04 20 FF 00 00 00 32 00 00 01 F4 B6",
            "04 30 00 04 F9 00 01 CC 00 02 26 DA",
            "04 40 00 04 F7 00 01 B6 00 02 26 E2",
        ):
            env = decode_envelope(
                _envelope(hex_frame, servicio.id, servicio.meter_serial, ts)
            )
            for m in translator.on_frame(env):
                if m.topic.endswith("/telemetry"):
                    seqs.append(m.payload["seq"])
    assert seqs == sorted(seqs)
    assert len(set(seqs)) == len(seqs)


def test_el_canal_crudo_recibe_toda_trama(translator, network) -> None:
    servicio = network.services[0]
    for hex_frame in (VECTOR_OFICIAL, VECTOR_OFICIAL.replace("F4", "F5")):
        env = decode_envelope(
            _envelope(hex_frame, servicio.id, servicio.meter_serial, T0)
        )
        crudos = [m for m in translator.on_frame(env) if "/raw/" in m.topic]
        assert len(crudos) == 1
        assert crudos[0].payload["hex"] == hex_frame


# ──────────────────────────────────────────────────────────────────────────
# QoS y retención según el contrato
# ──────────────────────────────────────────────────────────────────────────


def test_la_telemetria_va_qos0_sin_retener(translator, network) -> None:
    """Alta frecuencia; una muestra perdida es inocua y retenerla engañaría."""
    servicio = network.services[0]
    for hex_frame in (
        "04 20 FF 00 00 00 32 00 00 01 F4 B6",
        "04 30 00 04 F9 00 01 CC 00 02 26 DA",
        "04 40 00 04 F7 00 01 B6 00 02 26 E2",
    ):
        env = decode_envelope(
            _envelope(hex_frame, servicio.id, servicio.meter_serial, T0)
        )
        mensajes = [
            m for m in translator.on_frame(env) if m.topic.endswith("/telemetry")
        ]
    assert mensajes[0].qos == 0
    assert mensajes[0].retain is False


def test_birth_y_death_van_qos1_retenidos(translator) -> None:
    """Un suscriptor nuevo debe recibirlos de inmediato."""
    for mensaje in (translator.birth("SE-VMN-01"), translator.death("SE-VMN-01")):
        assert mensaje.qos == 1
        assert mensaje.retain is True


def test_el_birth_declara_las_metricas_prometidas(translator) -> None:
    payload = translator.birth("SE-VMN-01").payload
    claves = {m["key"] for m in payload["metrics"]}
    assert {"e_active_kwh", "v_a", "rssi_dbm"} <= claves
    assert payload["contract_version"] == "1.1.0"
    # Escenario y semilla permiten reproducir exactamente lo que se publicó.
    assert payload["seed"] == translator.network.seed
