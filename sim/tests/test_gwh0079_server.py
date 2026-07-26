"""
Pruebas de integración del servidor GWH00-79 sobre socket real.

Levantan el servidor en un puerto efímero y hablan con él por TCP, para
comprobar que el transporte no rompe nada de lo que las pruebas de la flota ya
verifican en memoria.
"""

from __future__ import annotations

import asyncio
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
from subsim.protocols.gwh0079_server import Gwh0079Server, SimClock
from subsim.topology import build_network

TZ = dt.timezone(dt.timedelta(hours=-6))
T0 = dt.datetime(2025, 1, 1, tzinfo=TZ)

pytestmark = pytest.mark.asyncio


async def _serve(mode: str = "operator", time_factor: float = 400.0):
    """Levanta el servidor en un puerto libre y devuelve (servidor, tarea)."""
    network = build_network()
    server = Gwh0079Server(
        network,
        mode=mode,
        host="127.0.0.1",
        port=0,  # el sistema asigna
        clock=SimClock(
            start=T0, step=dt.timedelta(minutes=15), time_factor=time_factor
        ),
    )
    await server.start()
    task = asyncio.create_task(server.run(until=T0 + dt.timedelta(days=2)))
    return network, server, task


def _port(server: Gwh0079Server) -> int:
    assert server._server is not None
    return server._server.sockets[0].getsockname()[1]


async def _shutdown(server: Gwh0079Server, task: asyncio.Task) -> None:
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    await server.stop()


# ──────────────────────────────────────────────────────────────────────────
# Modo operator
# ──────────────────────────────────────────────────────────────────────────


async def test_el_servidor_emite_lineas_json_decodificables() -> None:
    network, server, task = await _serve()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", _port(server))
        lineas = [
            json.loads(await asyncio.wait_for(reader.readline(), timeout=5.0))
            for _ in range(10)
        ]
        writer.close()
    finally:
        await _shutdown(server, task)

    seriales = {s.meter_serial for s in network.services}
    for payload in lineas:
        assert payload["direction"] == "uplink"
        assert payload["meter_serial"] in seriales
        raw = bytes.fromhex(payload["hex"].replace(" ", ""))
        assert len(raw) == 12
        if payload["checksum_valid"]:
            assert UplinkFrame.from_bytes(raw).decoded["verified"] is True


async def test_las_marcas_de_tiempo_conservan_el_desfase_de_la_flota() -> None:
    """
    REGRESIÓN. Estampar la trama con el instante del paso del reloj, en lugar
    de con su hora programada, colapsaba todos los desfases a la misma marca y
    la flota entera parecía reportar al unísono.
    """
    _, server, task = await _serve()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", _port(server))
        marcas = set()
        for _ in range(40):
            payload = json.loads(
                await asyncio.wait_for(reader.readline(), timeout=5.0)
            )
            marcas.add(payload["ts"])
        writer.close()
    finally:
        await _shutdown(server, task)

    assert len(marcas) > 1, "todas las tramas llegaron con la misma marca de tiempo"


async def test_el_envolvente_lleva_metadatos_de_transporte() -> None:
    """RSSI y latencia no caben en la trama; sin ellos no hay diagnóstico."""
    _, server, task = await _serve()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", _port(server))
        payload = json.loads(await asyncio.wait_for(reader.readline(), timeout=5.0))
        writer.close()
    finally:
        await _shutdown(server, task)

    assert -140.0 < payload["rssi_dbm"] < -30.0
    assert payload["latency_ms"] > 0.0


# ──────────────────────────────────────────────────────────────────────────
# Modo raw
# ──────────────────────────────────────────────────────────────────────────


async def test_modo_raw_emite_tramas_de_longitud_fija() -> None:
    """
    Las tramas son de longitud fija, así que el flujo no necesita delimitador
    ni cabecera de longitud. Leer de 12 en 12 debe bastar.
    """
    _, server, task = await _serve(mode="raw")
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", _port(server))
        tramas = [
            await asyncio.wait_for(reader.readexactly(12), timeout=5.0)
            for _ in range(10)
        ]
        writer.close()
    finally:
        await _shutdown(server, task)

    validas = 0
    for raw in tramas:
        assert len(raw) == 12
        try:
            UplinkFrame.from_bytes(raw)
            validas += 1
        except Exception:
            pass  # las corruptas son legítimas en el flujo
    assert validas >= 8, "demasiadas tramas no alineadas: el flujo perdió sincronía"


# ──────────────────────────────────────────────────────────────────────────
# Downlink
# ──────────────────────────────────────────────────────────────────────────


async def test_el_servidor_procesa_una_instruccion_downlink() -> None:
    network, server, task = await _serve(time_factor=200.0)
    objetivo = network.services[7]
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", _port(server))
        await asyncio.sleep(0.1)

        frame = DownlinkFrame.meter_id_request(
            Division.VALLE_DE_MEXICO_NORTE,
            Technology.BIFASICO_GWH0034,
            objetivo.meter_serial,
        )
        assert len(frame.to_bytes()) == 8
        writer.write(frame.to_bytes())
        await writer.drain()

        # La respuesta llega mezclada con la telemetría en curso.
        encontrada = None
        for _ in range(400):
            payload = json.loads(
                await asyncio.wait_for(reader.readline(), timeout=5.0)
            )
            raw = bytes.fromhex(payload["hex"].replace(" ", ""))
            if not payload["checksum_valid"]:
                continue
            decoded = UplinkFrame.from_bytes(raw)
            if (
                decoded.state is FrameState.IDENTIFICACION_MEDIDOR
                and decoded.decoded["meter_serial"] == objetivo.meter_serial
            ):
                encontrada = decoded
                break
        writer.close()
    finally:
        recibidos = server.downlinks_received
        await _shutdown(server, task)

    assert recibidos == 1
    assert encontrada is not None, "no llegó la identificación del medidor destino"


async def test_una_instruccion_malformada_no_tira_la_conexion() -> None:
    """
    Un cliente que manda basura no debe poder tirar el canal de los demás.
    """
    _, server, task = await _serve(time_factor=200.0)
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", _port(server))
        await asyncio.sleep(0.1)

        # Índice con división no implementada (dígito 0xE de la Tabla 4).
        writer.write(bytes([0xE4, 0x10, 0x41, 0x41, 0x41, 0x41, 0x41, 0x41]))
        await writer.drain()
        await asyncio.sleep(0.2)

        # El canal debe seguir vivo y emitiendo.
        payload = json.loads(await asyncio.wait_for(reader.readline(), timeout=5.0))
        assert payload["direction"] == "uplink"
        writer.close()
    finally:
        await _shutdown(server, task)


# ──────────────────────────────────────────────────────────────────────────
# Difusión
# ──────────────────────────────────────────────────────────────────────────


async def test_varios_clientes_reciben_la_misma_telemetria() -> None:
    _, server, task = await _serve()
    try:
        a_r, a_w = await asyncio.open_connection("127.0.0.1", _port(server))
        b_r, b_w = await asyncio.open_connection("127.0.0.1", _port(server))
        await asyncio.sleep(0.15)

        a = [
            json.loads(await asyncio.wait_for(a_r.readline(), timeout=5.0))["hex"]
            for _ in range(15)
        ]
        b = [
            json.loads(await asyncio.wait_for(b_r.readline(), timeout=5.0))["hex"]
            for _ in range(15)
        ]
        a_w.close()
        b_w.close()
    finally:
        await _shutdown(server, task)

    # Ambos leen del mismo flujo difundido; deben solaparse fuertemente.
    assert set(a) & set(b)


async def test_el_estado_del_servidor_es_consistente() -> None:
    _, server, task = await _serve()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", _port(server))
        for _ in range(10):
            await asyncio.wait_for(reader.readline(), timeout=5.0)
        estado = server.status()
        writer.close()
    finally:
        await _shutdown(server, task)

    assert estado["cards"] == 60
    assert estado["clients"] == 1
    assert estado["frames_sent"] >= 10
    assert estado["mode"] == "operator"
    assert (
        estado["links_online"] + estado["links_degraded"] + estado["links_offline"]
        <= 60
    )
