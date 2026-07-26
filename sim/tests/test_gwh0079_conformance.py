"""
Pruebas de conformidad del codec GWH00-79 contra la especificación CFE.

La prueba central es `test_vector_oficial_seccion_5_4_2`: el único vector de
trama completa que la especificación publica con su checksum ya calculado.
Si esa prueba falla, el codec no es conforme y nada aguas abajo es confiable.
"""

from __future__ import annotations

import pytest

from subsim.protocols.gwh0079 import (
    DOWNLINK_FRAME_LEN,
    UPLINK_FRAME_LEN,
    ChecksumError,
    Division,
    DownlinkFrame,
    FrameLengthError,
    FrameState,
    Technology,
    UplinkFrame,
    build_estado_1_identificacion,
    build_estado_2_lectura_acumulada,
    build_estado_3_fase_a,
    checksum8_2s,
    decode_index,
    decode_instruction,
    encode_index,
    encode_instruction,
    verify_checksum,
)

# ──────────────────────────────────────────────────────────────────────────
# Vector oficial
# ──────────────────────────────────────────────────────────────────────────

#: Sección 5.4.2 de CFE GWH00-79. Trama de Estado 2 (Lectura Acumulada) con
#: lectura reactiva = 50 y lectura activa = 500, emitida por una tarjeta de
#: División Valle de México Norte sobre un medidor Bifásico GWH00-34.
VECTOR_OFICIAL = bytes.fromhex("0420FF00000032000001F4B6")


def test_vector_oficial_longitud() -> None:
    assert len(VECTOR_OFICIAL) == UPLINK_FRAME_LEN


def test_vector_oficial_seccion_5_4_2() -> None:
    """
    El checksum publicado por CFE debe reproducirse exactamente.

    Suma de los bytes 1-11 = 0x24A; byte bajo = 0x4A;
    complemento a dos = 0x100 - 0x4A = 0xB6.
    """
    cuerpo, checksum_publicado = VECTOR_OFICIAL[:-1], VECTOR_OFICIAL[-1]
    assert checksum_publicado == 0xB6
    assert checksum8_2s(cuerpo) == 0xB6
    assert verify_checksum(VECTOR_OFICIAL)


def test_vector_oficial_decodifica_a_los_valores_documentados() -> None:
    frame = UplinkFrame.from_bytes(VECTOR_OFICIAL)

    assert frame.division is Division.VALLE_DE_MEXICO_NORTE
    assert frame.technology is Technology.BIFASICO_GWH0034
    assert frame.state is FrameState.LECTURA_ACUMULADA

    # Los valores que la especificación anota entre paréntesis en el ejemplo.
    assert frame.decoded["e_reactive_kvarh"] == 50
    assert frame.decoded["e_active_kwh"] == 500
    assert frame.decoded["verified"] is True


def test_vector_oficial_round_trip_byte_a_byte() -> None:
    """Reconstruir la trama desde los valores semánticos debe dar los mismos bytes."""
    frame = build_estado_2_lectura_acumulada(
        division=Division.VALLE_DE_MEXICO_NORTE,
        technology=Technology.BIFASICO_GWH0034,
        reactive_kvarh=50,
        active_kwh=500,
    )
    assert frame.to_bytes() == VECTOR_OFICIAL
    assert frame.hex() == "04 20 FF 00 00 00 32 00 00 01 F4 B6"


# ──────────────────────────────────────────────────────────────────────────
# Byte de índice — Tablas 3, 4 y 5
# ──────────────────────────────────────────────────────────────────────────


def test_indice_del_ejemplo_de_tabla_3() -> None:
    """La especificación da 0x04 como 'Valle de México Norte, Medidor Bifásico'."""
    assert encode_index(Division.VALLE_DE_MEXICO_NORTE, Technology.BIFASICO_GWH0034) == 0x04
    assert decode_index(0x04) == (
        Division.VALLE_DE_MEXICO_NORTE,
        Technology.BIFASICO_GWH0034,
    )


@pytest.mark.parametrize(
    ("division", "digito"),
    [
        (Division.VALLE_DE_MEXICO_NORTE, 0x0),
        (Division.VALLE_DE_MEXICO_CENTRO, 0x1),
        (Division.VALLE_DE_MEXICO_SUR, 0x2),
        (Division.BAJA_CALIFORNIA, 0x3),
        (Division.CENTRO_OCCIDENTE, 0x7),
        (Division.CENTRO_SUR, 0x8),
        (Division.ORIENTE, 0x9),
        (Division.SURESTE, 0xA),
        (Division.BAJIO, 0xB),
        (Division.GOLFO_CENTRO, 0xC),
        (Division.CENTRO_ORIENTE, 0xD),
    ],
)
def test_tabla_4_divisiones(division: Division, digito: int) -> None:
    assert division.value == digito


@pytest.mark.parametrize(
    ("tech", "digito", "fases"),
    [
        (Technology.MONOFASICO_GWH0009, 0x0, 1),
        (Technology.BIFASICO_GWH0009, 0x1, 2),
        (Technology.TRIFASICO_GWH0009, 0x2, 3),
        (Technology.MONOFASICO_GWH0034, 0x3, 1),
        (Technology.BIFASICO_GWH0034, 0x4, 2),
    ],
)
def test_tabla_5_tecnologias(tech: Technology, digito: int, fases: int) -> None:
    assert tech.value == digito
    assert tech.phase_count == fases


def test_division_no_implementada_falla_ruidosamente() -> None:
    """Los dígitos 4, 5, 6, E y F no están transcritos: deben fallar, no adivinar."""
    with pytest.raises(ValueError, match="División desconocida"):
        decode_index(0xE4)


def test_instruccion_se_parte_en_dos_nibbles() -> None:
    """Nibble alto = comando al medidor, nibble bajo = programación de tarjeta."""
    assert encode_instruction(0x2, 0x0) == 0x20
    assert decode_instruction(0x20) == (0x2, 0x0)
    assert decode_instruction(0x7A) == (0x7, 0xA)


# ──────────────────────────────────────────────────────────────────────────
# Checksum
# ──────────────────────────────────────────────────────────────────────────


def test_checksum_hace_que_la_trama_completa_sume_cero() -> None:
    """Propiedad definitoria del complemento a dos: la suma total es 0 mod 256."""
    assert sum(VECTOR_OFICIAL) % 256 == 0


def test_checksum_de_todo_ceros() -> None:
    assert checksum8_2s(bytes(11)) == 0x00


def test_checksum_detecta_un_bit_volteado() -> None:
    corrupta = bytearray(VECTOR_OFICIAL)
    corrupta[5] ^= 0x01
    assert not verify_checksum(bytes(corrupta))
    with pytest.raises(ChecksumError) as exc:
        UplinkFrame.from_bytes(bytes(corrupta))
    assert exc.value.expected != exc.value.received


def test_trama_corrupta_es_inspeccionable_sin_verificacion() -> None:
    """
    El canal de diagnóstico necesita ver tramas malas, no perderlas.

    Esto es lo que permite distinguir mala cobertura de manipulación.
    """
    corrupta = bytearray(VECTOR_OFICIAL)
    corrupta[10] ^= 0xFF
    frame = UplinkFrame.from_bytes(bytes(corrupta), verify=False)
    assert frame.division is Division.VALLE_DE_MEXICO_NORTE


# ──────────────────────────────────────────────────────────────────────────
# Longitudes
# ──────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("longitud", [0, 1, 11, 13, 24])
def test_uplink_rechaza_longitudes_incorrectas(longitud: int) -> None:
    with pytest.raises(FrameLengthError):
        UplinkFrame.from_bytes(bytes(longitud))


@pytest.mark.parametrize("longitud", [0, 7, 9, 12])
def test_downlink_rechaza_longitudes_incorrectas(longitud: int) -> None:
    with pytest.raises(FrameLengthError):
        DownlinkFrame.from_bytes(bytes(longitud))


# ──────────────────────────────────────────────────────────────────────────
# Estado 1 — Identificación de Medidor
# ──────────────────────────────────────────────────────────────────────────


def test_estado_1_deja_los_pares_3_4_5_en_ff() -> None:
    """La especificación: 'Los pares 3, 4 y 5 se quedan en FF predeterminado'."""
    frame = build_estado_1_identificacion(
        Division.VALLE_DE_MEXICO_NORTE, Technology.BIFASICO_GWH0034, "T42B75"
    )
    assert frame.payload[0:3] == b"\xff\xff\xff"
    assert frame.payload[3:9] == b"T42B75"


def test_estado_1_round_trip() -> None:
    original = build_estado_1_identificacion(
        Division.VALLE_DE_MEXICO_NORTE, Technology.BIFASICO_GWH0034, "T42B75"
    )
    recuperada = UplinkFrame.from_bytes(original.to_bytes())
    assert recuperada.decoded["meter_serial"] == "T42B75"
    assert recuperada.state is FrameState.IDENTIFICACION_MEDIDOR


def test_estado_1_rechaza_serial_de_longitud_incorrecta() -> None:
    with pytest.raises(ValueError, match="6 caracteres ASCII"):
        build_estado_1_identificacion(
            Division.VALLE_DE_MEXICO_NORTE, Technology.BIFASICO_GWH0034, "CORTO"
        )


# ──────────────────────────────────────────────────────────────────────────
# Estado 2 — rangos
# ──────────────────────────────────────────────────────────────────────────


def test_estado_2_admite_el_maximo_uint32_documentado() -> None:
    """La especificación declara magnitud de 0 a 4,294,967,295."""
    frame = build_estado_2_lectura_acumulada(
        Division.VALLE_DE_MEXICO_NORTE,
        Technology.BIFASICO_GWH0034,
        reactive_kvarh=4_294_967_295,
        active_kwh=4_294_967_295,
    )
    recuperada = UplinkFrame.from_bytes(frame.to_bytes())
    assert recuperada.decoded["e_active_kwh"] == 4_294_967_295


def test_estado_2_rechaza_desbordamiento() -> None:
    with pytest.raises(ValueError, match="excede el máximo"):
        build_estado_2_lectura_acumulada(
            Division.VALLE_DE_MEXICO_NORTE,
            Technology.BIFASICO_GWH0034,
            reactive_kvarh=0,
            active_kwh=4_294_967_296,
        )


# ──────────────────────────────────────────────────────────────────────────
# Estado 3 — marcado como provisional
# ──────────────────────────────────────────────────────────────────────────


def test_estado_3_se_marca_como_escala_provisional() -> None:
    """
    La escala de V/I/P no está confirmada con LAPEM. El decodificador debe
    declararlo para que ningún consumidor la trate como conforme.
    """
    frame = build_estado_3_fase_a(
        Division.VALLE_DE_MEXICO_NORTE,
        Technology.BIFASICO_GWH0034,
        voltage=127.4,
        current=12.35,
        power=1573.0,
    )
    decodificada = UplinkFrame.from_bytes(frame.to_bytes())
    assert decodificada.decoded["scale_provisional"] is True
    assert decodificada.decoded["v_a"] == pytest.approx(127.4, abs=0.05)
    assert decodificada.decoded["i_a"] == pytest.approx(12.35, abs=0.005)


# ──────────────────────────────────────────────────────────────────────────
# Estados no transcritos
# ──────────────────────────────────────────────────────────────────────────


def test_estado_no_verificado_no_finge_interpretacion() -> None:
    """
    Los estados 5-14 no están transcritos del Apéndice B. El codec debe
    devolver los bytes crudos y declarar `verified: False` en lugar de
    inventar una interpretación.
    """
    frame = UplinkFrame(
        division=Division.VALLE_DE_MEXICO_NORTE,
        technology=Technology.BIFASICO_GWH0034,
        instruction=encode_instruction(FrameState.ESTADO_09.value, 0x0),
        payload=bytes(range(9)),
    )
    decodificada = UplinkFrame.from_bytes(frame.to_bytes())
    assert decodificada.decoded["verified"] is False
    assert decodificada.decoded["raw_payload_hex"] == "00 01 02 03 04 05 06 07 08"


def test_solo_los_estados_1_a_4_se_declaran_verificados() -> None:
    verificados = {s for s in FrameState if s.is_verified}
    assert verificados == {
        FrameState.IDENTIFICACION_MEDIDOR,
        FrameState.LECTURA_ACUMULADA,
        FrameState.MEDICION_FASE_A,
        FrameState.MEDICION_FASE_C,
    }


# ──────────────────────────────────────────────────────────────────────────
# Downlink
# ──────────────────────────────────────────────────────────────────────────


def test_downlink_lleva_serial_ascii_en_bytes_3_a_8() -> None:
    frame = DownlinkFrame.meter_id_request(
        Division.VALLE_DE_MEXICO_NORTE, Technology.BIFASICO_GWH0034, "T42B75"
    )
    raw = frame.to_bytes()
    assert len(raw) == DOWNLINK_FRAME_LEN
    assert raw[0] == 0x04
    assert raw[2:8] == b"T42B75"


def test_downlink_round_trip() -> None:
    original = DownlinkFrame.meter_id_request(
        Division.VALLE_DE_MEXICO_SUR, Technology.MONOFASICO_GWH0034, "A00913"
    )
    recuperada = DownlinkFrame.from_bytes(original.to_bytes())
    assert recuperada == original


def test_downlink_no_lleva_checksum() -> None:
    """
    La especificación define 8 bytes sin suma de verificación para el downlink.
    Documentado como prueba para que nadie lo 'corrija' por error más adelante.
    """
    frame = DownlinkFrame.meter_id_request(
        Division.VALLE_DE_MEXICO_NORTE, Technology.BIFASICO_GWH0034, "T42B75"
    )
    assert len(frame.to_bytes()) == 8
