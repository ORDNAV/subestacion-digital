"""
Integración del gateway contra un broker MQTT real.

Usa `amqtt`, un broker en Python puro, para no depender de Docker en las
pruebas. El comportamiento que se verifica —retención, QoS, testamento— es del
protocolo, no de la implementación del broker.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import sys
from pathlib import Path

import aiomqtt
import pytest
from amqtt.broker import Broker

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sim" / "src"))

from gwgateway.runner import Gateway, MqttFanout  # noqa: E402
from gwgateway.translate import Translator  # noqa: E402
from subsim.protocols.gwh0079_server import Gwh0079Server, SimClock  # noqa: E402
from subsim.topology import build_network  # noqa: E402

pytestmark = pytest.mark.asyncio

TZ = dt.timezone(dt.timedelta(hours=-6))
T0 = dt.datetime(2025, 1, 1, tzinfo=TZ)


@pytest.fixture
async def broker():
    port = 18830
    b = Broker(
        {
            "listeners": {"default": {"type": "tcp", "bind": f"127.0.0.1:{port}"}},
            "sys_interval": 0,
            "auth": {"allow-anonymous": True},
            "topic-check": {"enabled": False},
        }
    )
    await b.start()
    try:
        yield port
    finally:
        with contextlib.suppress(Exception):
            await b.shutdown()


@pytest.fixture(scope="module")
def network():
    return build_network()


class Spy:
    """Suscriptor que acumula lo publicado."""

    def __init__(self) -> None:
        self.messages: list[tuple[str, dict]] = []
        self._task: asyncio.Task | None = None

    async def start(self, port: int, pattern: str = "sdt/#") -> None:
        ready = asyncio.Event()

        async def loop() -> None:
            async with aiomqtt.Client(
                "127.0.0.1", port, identifier="spy"
            ) as client:
                await client.subscribe(pattern, qos=1)
                ready.set()
                async for message in client.messages:
                    self.messages.append(
                        (str(message.topic), json.loads(message.payload))
                    )

        self._task = asyncio.create_task(loop())
        await asyncio.wait_for(ready.wait(), timeout=5.0)

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    def topics_ending(self, suffix: str) -> list[tuple[str, dict]]:
        return [(t, p) for t, p in self.messages if t.endswith(suffix)]


# ──────────────────────────────────────────────────────────────────────────
# Ciclo de vida
# ──────────────────────────────────────────────────────────────────────────


async def test_hay_un_birth_por_subestacion(broker, network) -> None:
    spy = Spy()
    await spy.start(broker)
    translator = Translator(network)
    async with MqttFanout(translator, "127.0.0.1", broker):
        await asyncio.sleep(0.4)
    await asyncio.sleep(0.3)
    await spy.stop()

    births = spy.topics_ending("/birth")
    subestaciones = {p["publisher_id"] for _, p in births}
    assert len(subestaciones) == len(network.substations) == 2


async def test_el_death_se_publica_al_apagar_ordenadamente(broker, network) -> None:
    spy = Spy()
    await spy.start(broker)
    async with MqttFanout(Translator(network), "127.0.0.1", broker):
        await asyncio.sleep(0.3)
    await asyncio.sleep(0.4)
    await spy.stop()

    deaths = spy.topics_ending("/death")
    assert len(deaths) == 2
    assert all(p["reason"] == "shutdown" for _, p in deaths)


async def test_el_birth_queda_retenido_para_un_suscriptor_tardio(
    broker, network
) -> None:
    """
    Un cliente que se conecta después debe recibirlo de inmediato. Sin
    retención tendría que esperar al siguiente arranque del gateway para saber
    qué métricas existen.
    """
    async with MqttFanout(Translator(network), "127.0.0.1", broker):
        await asyncio.sleep(0.3)

        tardio = Spy()
        await tardio.start(broker, "sdt/v1/+/+/birth")
        await asyncio.sleep(0.5)
        await tardio.stop()

    assert tardio.topics_ending("/birth"), "el birth retenido no llegó"


async def test_cada_subestacion_registra_su_propio_testamento(
    broker, network
) -> None:
    """
    El LWT es una propiedad de la CONEXIÓN: un cliente solo puede registrar un
    testamento. Con un único cliente para dos subestaciones, una caída abrupta
    dejaría a la segunda figurando viva para siempre.
    """
    fanout = MqttFanout(Translator(network), "127.0.0.1", broker)
    async with fanout:
        assert len(fanout._clients) == len(fanout.substations) == 2
        # Cada cliente tiene identidad propia, requisito para testamento propio.
        assert len({id(c) for c in fanout._clients.values()}) == 2


# ──────────────────────────────────────────────────────────────────────────
# Extremo a extremo
# ──────────────────────────────────────────────────────────────────────────


async def test_el_pipeline_completo_entrega_telemetria(broker, network) -> None:
    server = Gwh0079Server(
        network,
        mode="operator",
        host="127.0.0.1",
        port=0,
        clock=SimClock(
            start=T0, step=dt.timedelta(minutes=15), time_factor=600.0
        ),
    )
    await server.start()
    port = server._server.sockets[0].getsockname()[1]
    task = asyncio.create_task(server.run(until=T0 + dt.timedelta(days=1)))

    spy = Spy()
    await spy.start(broker)

    gateway = Gateway(
        network,
        source_host="127.0.0.1",
        source_port=port,
        broker_host="127.0.0.1",
        broker_port=broker,
    )
    stats = await gateway.run(max_lines=200)

    await asyncio.sleep(0.6)
    task.cancel()
    with contextlib.suppress(Exception):
        await server.stop()
    await spy.stop()

    telemetria = spy.topics_ending("/telemetry")
    crudos = [(t, p) for t, p in spy.messages if "/raw/" in t]

    assert stats.lines_read == 200
    assert stats.checksum_failures == 0
    assert telemetria, "no llegó telemetría"
    assert len(crudos) > len(telemetria), "el canal crudo debe llevar más mensajes"

    # La fusión debe reducir el volumen: ~3 tramas por muestra.
    assert len(telemetria) < len(crudos) / 2


async def test_los_topicos_publicados_siguen_el_contrato(broker, network) -> None:
    server = Gwh0079Server(
        network,
        mode="operator",
        host="127.0.0.1",
        port=0,
        clock=SimClock(start=T0, step=dt.timedelta(minutes=15), time_factor=600.0),
    )
    await server.start()
    port = server._server.sockets[0].getsockname()[1]
    task = asyncio.create_task(server.run(until=T0 + dt.timedelta(days=1)))

    spy = Spy()
    await spy.start(broker)
    gateway = Gateway(
        network,
        source_host="127.0.0.1",
        source_port=port,
        broker_host="127.0.0.1",
        broker_port=broker,
    )
    await gateway.run(max_lines=150)
    await asyncio.sleep(0.6)
    task.cancel()
    with contextlib.suppress(Exception):
        await server.stop()
    await spy.stop()

    ids_servicio = {s.id for s in network.services}
    ids_transformador = {t.id for t in network.transformers}

    for topico, payload in spy.topics_ending("/telemetry"):
        partes = topico.split("/")
        assert partes[0] == "sdt" and partes[1] == "v1"
        assert partes[2] == "valle-de-mexico-norte"
        assert partes[-2] in ids_servicio
        assert partes[-3] in ids_transformador
        # El envolvente obligatorio del contrato.
        assert set(payload) >= {"ts", "seq", "asset_id", "quality"}
        assert payload["asset_id"] == partes[-2]
        assert payload["quality"] in ("good", "uncertain", "bad", "stale")


async def test_la_salud_del_enlace_se_publica_retenida(broker, network) -> None:
    from subsim.protocols.gwh0079_fleet import Fleet, DEFAULT_REPORT_INTERVAL
    from subsim.protocols.gwh0079_server import SyntheticReadingSource

    fleet = Fleet(
        network,
        SyntheticReadingSource(DEFAULT_REPORT_INTERVAL, network.seed),
        campaign_start=T0,
    )
    ts = T0
    for _ in range(20):
        fleet.step(ts)
        ts += dt.timedelta(minutes=15)

    translator = Translator(network)
    spy = Spy()
    await spy.start(broker)
    async with MqttFanout(translator, "127.0.0.1", broker) as fanout:
        for health in fleet.health_snapshot()[:5]:
            mensaje = translator.link_health(health)
            assert mensaje.qos == 1
            assert mensaje.retain is True
            await fanout.publish(mensaje)
        await asyncio.sleep(0.5)
    await asyncio.sleep(0.3)
    await spy.stop()

    salud = spy.topics_ending("/health")
    assert len(salud) >= 5
    for _, payload in salud:
        assert payload["state"] in ("online", "degraded", "offline", "never_seen")
        assert payload["diagnosis_hint"] in (
            "coverage", "power_outage", "tamper_suspected", "unknown",
        )
