"""
Codec para la especificación CFE GWH00-79.

    "Tarjeta de Escalamiento para Medidores de Energía Eléctrica con Puerto
     de Escalamiento" — CFE GWH00-79, Rev. 200708

Referencia: https://lapem.cfe.gob.mx/normas/pdfs/n/GWH00-79.pdf

--------------------------------------------------------------------------
ESTRUCTURA DEL PROTOCOLO
--------------------------------------------------------------------------

UPLINK (Tarjeta de Escalamiento -> SiNaMed), 12 bytes:

    +-------+-------+---------------------------+----------+
    | Byte 1| Byte 2|        Bytes 3-11         | Byte 12  |
    | Índice| Conf. |          Datos            | CheckSum |
    |       | Instr.|         (9 bytes)         | 8 2s cpl |
    +-------+-------+---------------------------+----------+

DOWNLINK (SiNaMed -> Tarjeta de Escalamiento), 8 bytes:

    +-------+-------+---------------------------+
    | Byte 1| Byte 2|        Bytes 3-8          |
    | Índice| Instr.|   Datos de la Instrucción |
    |       |       |         (6 bytes)         |
    +-------+-------+---------------------------+

BYTE ÍNDICE (Tabla 3): nibble alto = División (Tabla 4),
                       nibble bajo  = Tecnología del medidor (Tabla 5).

    Ejemplo de la especificación: 0x04 = Valle de México Norte, Bifásico GWH00-34

BYTE INSTRUCCIÓN (Tabla 6/11): nibble alto = comando al medidor,
                               nibble bajo = instrucción de programación a la tarjeta.

--------------------------------------------------------------------------
ESTADO DE VERIFICACIÓN
--------------------------------------------------------------------------

Lo que está verificado contra el texto de la especificación:
  - Longitudes de trama (12 uplink / 8 downlink)
  - Composición del byte índice y las Tablas 4 y 5
  - Algoritmo de checksum (CheckSum8 2s complement), validado contra el
    vector de ejemplo de la sección 5.4.2
  - Layout de los Estados 1, 2, 3 y 4 (Apéndice B)
  - Timeout de 500 ms por defecto para respuesta del medidor

Lo que NO está verificado y se marca como provisional:
  - Los Estados 5 a 14 del Apéndice B. Se implementa un decodificador genérico
    que preserva los 9 bytes de datos crudos sin interpretarlos.
  - Los dígitos 4, 5, 6, E y F de la Tabla 4 (divisiones no capturadas en la
    extracción del PDF).
  - La escala exacta de V/I/P en los Estados 3 y 4. La especificación indica
    formato de respuesta ASCII del medidor con 6 bytes por magnitud, pero el
    empaquetado a 3 bytes binarios por magnitud en la trama implica una
    conversión cuya escala debe confirmarse con CFE antes de producción.
    Ver ESCALA_PROVISIONAL más abajo.

Cualquier cosa marcada provisional debe cerrarse con LAPEM antes de que estos
datos se presenten como conformes.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, ClassVar

# ──────────────────────────────────────────────────────────────────────────
# Constantes de la especificación
# ──────────────────────────────────────────────────────────────────────────

UPLINK_FRAME_LEN = 12
DOWNLINK_FRAME_LEN = 8

#: Bytes 3-11 del uplink. Nueve bytes de carga útil.
UPLINK_PAYLOAD_LEN = 9

#: Bytes 3-8 del downlink.
DOWNLINK_PAYLOAD_LEN = 6

#: Sección 5.4.1: tiempo de espera por defecto para respuesta del medidor.
DEFAULT_METER_TIMEOUT_MS = 500

#: Relleno usado en los campos no aplicables (p. ej. pares 3-5 del Estado 1).
PAD = 0xFF

#: Factor provisional de escala para V/I/P en Estados 3 y 4. PENDIENTE DE
#: CONFIRMACIÓN CON LAPEM. Se centraliza aquí para que el cambio sea de una línea.
ESCALA_PROVISIONAL: dict[str, float] = {
    "voltage": 0.1,   # 3 bytes -> Volts, décimas
    "current": 0.01,  # 3 bytes -> Amperes, centésimas
    "power": 1.0,     # 3 bytes -> Watts
}


class Division(Enum):
    """Tabla 4 — Primer dígito del byte de índice. División CFE."""

    VALLE_DE_MEXICO_NORTE = 0x0
    VALLE_DE_MEXICO_CENTRO = 0x1
    VALLE_DE_MEXICO_SUR = 0x2
    BAJA_CALIFORNIA = 0x3
    CENTRO_OCCIDENTE = 0x7
    CENTRO_SUR = 0x8
    ORIENTE = 0x9
    SURESTE = 0xA
    BAJIO = 0xB
    GOLFO_CENTRO = 0xC
    CENTRO_ORIENTE = 0xD
    # Dígitos 4, 5, 6, E, F: no capturados en la extracción. Pendientes.


class Technology(Enum):
    """Tabla 5 — Segundo dígito del byte de índice. Tecnología del medidor."""

    MONOFASICO_GWH0009 = 0x0
    BIFASICO_GWH0009 = 0x1
    TRIFASICO_GWH0009 = 0x2
    MONOFASICO_GWH0034 = 0x3
    BIFASICO_GWH0034 = 0x4

    @property
    def phase_count(self) -> int:
        return {0x0: 1, 0x1: 2, 0x2: 3, 0x3: 1, 0x4: 2}[self.value]


class FrameState(Enum):
    """
    Apéndice B — Mensajes de estado, Tarjeta de Escalamiento hacia SiNaMed.

    La especificación declara 14 tipos. Los cuatro primeros están verificados
    contra el texto; el resto se decodifica de forma genérica.
    """

    IDENTIFICACION_MEDIDOR = 1
    LECTURA_ACUMULADA = 2
    MEDICION_FASE_A = 3
    MEDICION_FASE_C = 4
    ESTADO_05 = 5
    ESTADO_06 = 6
    APERTURA_RELEVADORES = 7
    ESTADO_08 = 8
    ESTADO_09 = 9
    ESTADO_10 = 10
    ESTADO_11 = 11
    ESTADO_12 = 12
    ESTADO_13 = 13
    ESTADO_14 = 14

    @property
    def is_verified(self) -> bool:
        """True si el layout está confirmado contra el texto de la especificación."""
        return self.value in (1, 2, 3, 4)


class Gwh0079Error(Exception):
    """Error base del codec."""


class FrameLengthError(Gwh0079Error):
    """La trama no tiene la longitud que exige la especificación."""


class ChecksumError(Gwh0079Error):
    """
    El CheckSum8 2s-complement no cuadra.

    Relevante operativamente: una tasa alta de estos errores con RSSI sano es
    señal de manipulación, no de mala cobertura.
    """

    def __init__(self, expected: int, received: int, raw: bytes) -> None:
        self.expected = expected
        self.received = received
        self.raw = raw
        super().__init__(
            f"CheckSum inválido: esperado 0x{expected:02X}, "
            f"recibido 0x{received:02X} en trama {raw.hex(' ').upper()}"
        )


# ──────────────────────────────────────────────────────────────────────────
# Checksum
# ──────────────────────────────────────────────────────────────────────────


def checksum8_2s(data: bytes) -> int:
    """
    CheckSum8 con complemento a 2, según la sección 5.4.2.

    Se suman los bytes módulo 256 y se toma el complemento a dos del resultado.
    Propiedad útil: la suma de la trama completa, incluido el checksum, es 0.

    Validado contra el vector de ejemplo de la especificación:

        04 20 FF 00 00 00 32 00 00 01 F4 -> B6

    >>> hex(checksum8_2s(bytes.fromhex("0420FF000000320000 01F4".replace(" ", ""))))
    '0xb6'
    """
    return (-sum(data)) & 0xFF


def verify_checksum(frame: bytes) -> bool:
    """True si el checksum del último byte concuerda con el resto de la trama."""
    if len(frame) < 2:
        return False
    return checksum8_2s(frame[:-1]) == frame[-1]


# ──────────────────────────────────────────────────────────────────────────
# Byte de índice
# ──────────────────────────────────────────────────────────────────────────


def encode_index(division: Division, technology: Technology) -> int:
    """Compone el byte de índice: nibble alto = división, nibble bajo = tecnología."""
    return ((division.value & 0x0F) << 4) | (technology.value & 0x0F)


def decode_index(byte: int) -> tuple[Division, Technology]:
    """Descompone el byte de índice. Lanza ValueError si algún nibble es desconocido."""
    hi, lo = (byte >> 4) & 0x0F, byte & 0x0F
    try:
        division = Division(hi)
    except ValueError as exc:
        raise ValueError(
            f"División desconocida 0x{hi:X} en byte de índice 0x{byte:02X}. "
            "Los dígitos 4, 5, 6, E y F de la Tabla 4 no están implementados."
        ) from exc
    try:
        technology = Technology(lo)
    except ValueError as exc:
        raise ValueError(
            f"Tecnología desconocida 0x{lo:X} en byte de índice 0x{byte:02X}."
        ) from exc
    return division, technology


def encode_instruction(meter_cmd: int, card_cmd: int) -> int:
    """
    Compone el byte de instrucción.

    El nibble alto lleva el comando dirigido al medidor y el nibble bajo la
    instrucción de programación dirigida a la tarjeta de escalamiento.
    """
    if not (0 <= meter_cmd <= 0xF and 0 <= card_cmd <= 0xF):
        raise ValueError("Cada mitad del byte de instrucción debe caber en un nibble.")
    return (meter_cmd << 4) | card_cmd


def decode_instruction(byte: int) -> tuple[int, int]:
    """Devuelve (comando_medidor, instruccion_tarjeta)."""
    return (byte >> 4) & 0x0F, byte & 0x0F


# ──────────────────────────────────────────────────────────────────────────
# Enteros big-endian de ancho arbitrario
# ──────────────────────────────────────────────────────────────────────────


def _pack_uint(value: int, width: int) -> bytes:
    """Empaqueta un entero sin signo big-endian en `width` bytes."""
    if value < 0:
        raise ValueError(f"Valor negativo no representable: {value}")
    max_val = (1 << (8 * width)) - 1
    if value > max_val:
        raise ValueError(
            f"Valor {value} excede el máximo de {max_val} para {width} bytes"
        )
    return value.to_bytes(width, "big")


def _unpack_uint(data: bytes) -> int:
    return int.from_bytes(data, "big")


# ──────────────────────────────────────────────────────────────────────────
# Tramas
# ──────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class UplinkFrame:
    """
    Trama de 12 bytes de la Tarjeta de Escalamiento hacia SiNaMed.

    `payload` son los 9 bytes crudos (bytes 3-11). Los campos interpretados
    viven en `decoded`, que se llena según el estado de la trama.
    """

    division: Division
    technology: Technology
    instruction: int
    payload: bytes

    LENGTH: ClassVar[int] = UPLINK_FRAME_LEN

    @property
    def decoded(self) -> dict[str, Any]:
        """
        Campos interpretados según el estado de la trama.

        Se calcula bajo demanda en lugar de rellenarse solo al deserializar.
        La versión anterior era un campo que únicamente `from_bytes` poblaba, de
        modo que una trama construida con `build_estado_*` tenía `decoded`
        vacío — un error silencioso para quien la inspeccionara sin pasar por
        bytes.
        """
        return _decode_payload(self)

    def __post_init__(self) -> None:
        if len(self.payload) != UPLINK_PAYLOAD_LEN:
            raise FrameLengthError(
                f"El payload de uplink debe ser de {UPLINK_PAYLOAD_LEN} bytes, "
                f"se recibieron {len(self.payload)}"
            )
        if not 0 <= self.instruction <= 0xFF:
            raise ValueError("La instrucción debe caber en un byte.")

    @property
    def index_byte(self) -> int:
        return encode_index(self.division, self.technology)

    @property
    def state(self) -> FrameState | None:
        """
        Estado de la trama, derivado del nibble alto de la instrucción.

        Devuelve None si el valor no corresponde a ninguno de los 14 estados
        declarados — caso que debe registrarse, no descartarse en silencio.
        """
        meter_cmd, _ = decode_instruction(self.instruction)
        try:
            return FrameState(meter_cmd)
        except ValueError:
            return None

    def to_bytes(self) -> bytes:
        """Serializa la trama completa de 12 bytes, checksum incluido."""
        body = bytes([self.index_byte, self.instruction]) + self.payload
        return body + bytes([checksum8_2s(body)])

    def hex(self) -> str:
        """Representación hexadecimal legible, como aparece en la especificación."""
        return self.to_bytes().hex(" ").upper()

    @classmethod
    def from_bytes(cls, raw: bytes, *, verify: bool = True) -> UplinkFrame:
        """
        Deserializa una trama de 12 bytes.

        Con `verify=False` se omite la comprobación de checksum, lo que permite
        inspeccionar tramas corruptas en el canal de diagnóstico en lugar de
        perderlas.
        """
        if len(raw) != UPLINK_FRAME_LEN:
            raise FrameLengthError(
                f"La trama de uplink debe ser de {UPLINK_FRAME_LEN} bytes, "
                f"se recibieron {len(raw)}"
            )
        if verify:
            expected = checksum8_2s(raw[:-1])
            if expected != raw[-1]:
                raise ChecksumError(expected, raw[-1], raw)

        division, technology = decode_index(raw[0])
        return cls(
            division=division,
            technology=technology,
            instruction=raw[1],
            payload=raw[2:11],
        )


@dataclass(frozen=True, slots=True)
class DownlinkFrame:
    """
    Trama de 8 bytes de SiNaMed hacia la Tarjeta de Escalamiento.

    Nótese que la especificación NO define checksum para el downlink: los 8 bytes
    son índice + instrucción + 6 bytes de datos. La integridad se delega a la
    capa de transporte celular.
    """

    division: Division
    technology: Technology
    meter_cmd: int
    card_cmd: int
    payload: bytes

    LENGTH: ClassVar[int] = DOWNLINK_FRAME_LEN

    def __post_init__(self) -> None:
        if len(self.payload) != DOWNLINK_PAYLOAD_LEN:
            raise FrameLengthError(
                f"El payload de downlink debe ser de {DOWNLINK_PAYLOAD_LEN} bytes, "
                f"se recibieron {len(self.payload)}"
            )

    def to_bytes(self) -> bytes:
        return (
            bytes(
                [
                    encode_index(self.division, self.technology),
                    encode_instruction(self.meter_cmd, self.card_cmd),
                ]
            )
            + self.payload
        )

    def hex(self) -> str:
        return self.to_bytes().hex(" ").upper()

    @classmethod
    def from_bytes(cls, raw: bytes) -> DownlinkFrame:
        if len(raw) != DOWNLINK_FRAME_LEN:
            raise FrameLengthError(
                f"La trama de downlink debe ser de {DOWNLINK_FRAME_LEN} bytes, "
                f"se recibieron {len(raw)}"
            )
        division, technology = decode_index(raw[0])
        meter_cmd, card_cmd = decode_instruction(raw[1])
        return cls(
            division=division,
            technology=technology,
            meter_cmd=meter_cmd,
            card_cmd=card_cmd,
            payload=raw[2:8],
        )

    @classmethod
    def meter_id_request(
        cls, division: Division, technology: Technology, meter_serial: str
    ) -> DownlinkFrame:
        """
        Construye una petición dirigida a un medidor concreto.

        Los bytes 3-8 llevan el número de medidor: seis caracteres ASCII, un
        byte por dígito (sección 5.4.3).
        """
        encoded = meter_serial.encode("ascii")
        if len(encoded) != DOWNLINK_PAYLOAD_LEN:
            raise ValueError(
                f"El número de medidor debe ser de exactamente "
                f"{DOWNLINK_PAYLOAD_LEN} caracteres ASCII, se recibió "
                f"{meter_serial!r} ({len(encoded)} bytes)"
            )
        return cls(
            division=division,
            technology=technology,
            meter_cmd=FrameState.IDENTIFICACION_MEDIDOR.value,
            card_cmd=0x0,
            payload=encoded,
        )


# ──────────────────────────────────────────────────────────────────────────
# Constructores de estado (Apéndice B)
# ──────────────────────────────────────────────────────────────────────────


def build_estado_1_identificacion(
    division: Division, technology: Technology, meter_serial: str
) -> UplinkFrame:
    """
    Estado 1 — Identificación de Medidor.

    Layout: los pares 3, 4 y 5 quedan en 0xFF; el ID ocupa los pares 6 al 11,
    un carácter ASCII por byte.
    """
    encoded = meter_serial.encode("ascii")
    if len(encoded) != 6:
        raise ValueError(
            f"El número de medidor debe ser de 6 caracteres ASCII, "
            f"se recibió {meter_serial!r}"
        )
    payload = bytes([PAD, PAD, PAD]) + encoded
    return UplinkFrame(
        division=division,
        technology=technology,
        instruction=encode_instruction(FrameState.IDENTIFICACION_MEDIDOR.value, 0x0),
        payload=payload,
    )


def build_estado_2_lectura_acumulada(
    division: Division,
    technology: Technology,
    reactive_kvarh: int,
    active_kwh: int,
) -> UplinkFrame:
    """
    Estado 2 — Lectura Acumulada.

    Layout: byte 3 = 0xFF, bytes 4-7 = lectura reactiva (uint32 BE),
    bytes 8-11 = lectura activa (uint32 BE). Magnitud de 0 a 4 294 967 295.

    Este es el estado del vector de ejemplo de la especificación:

        04 20 FF 00 00 00 32 00 00 01 F4 B6
              ^^ ^^^^^^^^^^^ ^^^^^^^^^^^ ^^
              |  reactiva=50 activa=500  checksum
              relleno
    """
    payload = (
        bytes([PAD])
        + _pack_uint(reactive_kvarh, 4)
        + _pack_uint(active_kwh, 4)
    )
    return UplinkFrame(
        division=division,
        technology=technology,
        instruction=encode_instruction(FrameState.LECTURA_ACUMULADA.value, 0x0),
        payload=payload,
    )


def _build_medicion_fase(
    state: FrameState,
    division: Division,
    technology: Technology,
    voltage: float,
    current: float,
    power: float,
) -> UplinkFrame:
    """
    Estados 3 y 4 — V, I y P de una fase, tres bytes por magnitud.

    La escala aplicada es PROVISIONAL; ver ESCALA_PROVISIONAL.
    """
    payload = (
        _pack_uint(round(voltage / ESCALA_PROVISIONAL["voltage"]), 3)
        + _pack_uint(round(current / ESCALA_PROVISIONAL["current"]), 3)
        + _pack_uint(round(power / ESCALA_PROVISIONAL["power"]), 3)
    )
    return UplinkFrame(
        division=division,
        technology=technology,
        instruction=encode_instruction(state.value, 0x0),
        payload=payload,
    )


def build_estado_3_fase_a(
    division: Division,
    technology: Technology,
    voltage: float,
    current: float,
    power: float,
) -> UplinkFrame:
    """Estado 3 — VOLTAJE A, CORRIENTE A, POTENCIA A."""
    return _build_medicion_fase(
        FrameState.MEDICION_FASE_A, division, technology, voltage, current, power
    )


def build_estado_4_fase_c(
    division: Division,
    technology: Technology,
    voltage: float,
    current: float,
    power: float,
) -> UplinkFrame:
    """Estado 4 — VOLTAJE C, CORRIENTE C, POTENCIA C."""
    return _build_medicion_fase(
        FrameState.MEDICION_FASE_C, division, technology, voltage, current, power
    )


# ──────────────────────────────────────────────────────────────────────────
# Decodificación de carga útil
# ──────────────────────────────────────────────────────────────────────────


def _decode_payload(frame: UplinkFrame) -> dict[str, Any]:
    """
    Interpreta los 9 bytes de datos según el estado de la trama.

    Los estados no verificados devuelven el payload crudo bajo la clave
    `raw_payload_hex` junto con `verified: False`, de modo que el consumidor
    sepa que no debe confiar en una interpretación que no se hizo.
    """
    state = frame.state
    payload = frame.payload

    if state is None:
        return {
            "verified": False,
            "reason": "estado_desconocido",
            "raw_payload_hex": payload.hex(" ").upper(),
        }

    if state is FrameState.IDENTIFICACION_MEDIDOR:
        return {
            "verified": True,
            "state": state.name,
            "meter_serial": payload[3:9].decode("ascii", errors="replace"),
        }

    if state is FrameState.LECTURA_ACUMULADA:
        return {
            "verified": True,
            "state": state.name,
            "e_reactive_kvarh": _unpack_uint(payload[1:5]),
            "e_active_kwh": _unpack_uint(payload[5:9]),
        }

    if state in (FrameState.MEDICION_FASE_A, FrameState.MEDICION_FASE_C):
        phase = "a" if state is FrameState.MEDICION_FASE_A else "c"
        return {
            "verified": True,
            "state": state.name,
            "scale_provisional": True,
            f"v_{phase}": _unpack_uint(payload[0:3]) * ESCALA_PROVISIONAL["voltage"],
            f"i_{phase}": _unpack_uint(payload[3:6]) * ESCALA_PROVISIONAL["current"],
            f"p_{phase}": _unpack_uint(payload[6:9]) * ESCALA_PROVISIONAL["power"],
        }

    return {
        "verified": False,
        "state": state.name,
        "reason": "layout_no_transcrito_de_apendice_b",
        "raw_payload_hex": payload.hex(" ").upper(),
    }


__all__ = [
    "DEFAULT_METER_TIMEOUT_MS",
    "DOWNLINK_FRAME_LEN",
    "ESCALA_PROVISIONAL",
    "UPLINK_FRAME_LEN",
    "ChecksumError",
    "Division",
    "DownlinkFrame",
    "FrameLengthError",
    "FrameState",
    "Gwh0079Error",
    "Technology",
    "UplinkFrame",
    "build_estado_1_identificacion",
    "build_estado_2_lectura_acumulada",
    "build_estado_3_fase_a",
    "build_estado_4_fase_c",
    "checksum8_2s",
    "decode_index",
    "decode_instruction",
    "encode_index",
    "encode_instruction",
    "verify_checksum",
]
