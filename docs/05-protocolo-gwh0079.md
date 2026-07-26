# 05 — Protocolo CFE GWH00-79

Referencia de implementación del codec y estado de conformidad.

**Documento normativo:** *Tarjeta de Escalamiento para Medidores de Energía
Eléctrica con Puerto de Escalamiento*, CFE GWH00-79, Rev. 200708.
<https://lapem.cfe.gob.mx/normas/pdfs/n/GWH00-79.pdf>

## Qué es

Una tarjeta IoT celular (CAT-M / NB-IoT) que se inserta en el puerto de 12 pines
del medidor y reporta a **SiNaMed**, el Sistema Nacional de Medición de CFE.

No es un protocolo de subestación: opera en baja tensión, del lado del cliente.
El transporte real va encapsulado en JSON de la plataforma del operador celular,
que reenvía a SiNaMed.

## Estructura de trama

### Uplink — tarjeta hacia SiNaMed, 12 bytes

```
┌────────┬────────┬───────────────────────────┬──────────┐
│ Byte 1 │ Byte 2 │        Bytes 3-11         │ Byte 12  │
│ Índice │ Conf.  │          Datos            │ CheckSum │
│        │ Instr. │        (9 bytes)          │ 8 2s cpl │
└────────┴────────┴───────────────────────────┴──────────┘
```

### Downlink — SiNaMed hacia la tarjeta, 8 bytes

```
┌────────┬────────┬───────────────────────────┐
│ Byte 1 │ Byte 2 │        Bytes 3-8          │
│ Índice │ Instr. │  Datos de la Instrucción  │
│        │        │        (6 bytes)          │
└────────┴────────┴───────────────────────────┘
```

**El downlink no lleva checksum.** La especificación define ocho bytes y la
integridad se delega a la capa de transporte celular. Hay una prueba
automatizada que fija este hecho, para que nadie lo "corrija" por error más
adelante.

### Byte de índice

Nibble alto = división (Tabla 4), nibble bajo = tecnología del medidor (Tabla 5).

```
0x04  =  0        4
         │        └─ Medidor Bifásico especificación GWH00-34
         └────────── División Valle de México Norte
```

### Byte de instrucción

Nibble alto = comando dirigido al medidor. Nibble bajo = instrucción de
programación dirigida a la tarjeta.

## Tabla 4 — Divisiones

| Dígito | División | Dígito | División |
|---|---|---|---|
| 0 | Valle de México Norte | 9 | Oriente |
| 1 | Valle de México Centro | A | Sureste |
| 2 | Valle de México Sur | B | Bajío |
| 3 | Baja California | C | Golfo Centro |
| 7 | Centro Occidente | D | Centro Oriente |
| 8 | Centro Sur | | |

**Faltan los dígitos 4, 5, 6, E y F.** No se capturaron en la extracción del
PDF. `decode_index` lanza excepción si aparecen, en lugar de adivinar.

## Tabla 5 — Tecnología del medidor

| Dígito | Tecnología | Fases |
|---|---|---|
| 0 | Monofásico GWH00-09 | 1 |
| 1 | Bifásico GWH00-09 | 2 |
| 2 | Trifásico GWH00-09 | 3 |
| 3 | Monofásico GWH00-34 | 1 |
| 4 | Bifásico GWH00-34 | 2 |

## Checksum

`CheckSum8` con complemento a dos: se suman los bytes módulo 256 y se toma el
complemento a dos del resultado.

```python
def checksum8_2s(data: bytes) -> int:
    return (-sum(data)) & 0xFF
```

Propiedad definitoria, útil como aserción: **la suma de la trama completa,
incluido el checksum, es 0 módulo 256.**

## Vector oficial de conformidad

La sección 5.4.2 de la especificación publica una trama completa con su checksum
ya calculado. Es el único vector de prueba disponible y es la prueba central del
codec: **si falla, nada aguas abajo es confiable.**

```
04 20 FF 00 00 00 32 00 00 01 F4 B6
│  │  │  └─────┬────┘ └─────┬────┘ └─ CheckSum8 2s = 0xB6
│  │  │        │            └──────── Lectura activa   = 500
│  │  │        └───────────────────── Lectura reactiva = 50
│  │  └────────────────────────────── Relleno 0xFF
│  └───────────────────────────────── Instrucción 0x20 → Estado 2
└──────────────────────────────────── Índice 0x04 → VM Norte, Bifásico GWH00-34
```

Verificación aritmética:

```
suma bytes 1-11 = 0x24A  →  byte bajo = 0x4A  →  0x100 − 0x4A = 0xB6  ✓
```

El codec reproduce esta trama **byte a byte** desde valores semánticos, y la
decodifica a los valores documentados.

## Estados verificados (Apéndice B)

Cuatro de los catorce declarados están confirmados contra el texto.

### Estado 1 — Identificación de Medidor

```
Índice │ Conf.Instr │ FF FF FF │ ID (6 bytes ASCII) │ CheckSum
```

Los pares 3, 4 y 5 quedan en `0xFF` predeterminado. El identificador ocupa los
pares 6 al 11, un carácter ASCII por byte.

Consecuencia de diseño: **todo número de medidor del sistema debe ocupar
exactamente 6 bytes ASCII.** El generador de topología lo garantiza y hay
pruebas que lo verifican en ambos lados.

### Estado 2 — Lectura Acumulada

```
Índice │ Conf.Instr │ FF │ reactiva (uint32 BE) │ activa (uint32 BE) │ CheckSum
```

Magnitud declarada: 0 a 4 294 967 295. Es el estado del vector oficial y el que
alimenta el balance energético.

### Estados 3 y 4 — Medición de fase A y fase C

```
Índice │ Conf.Instr │ V (3 bytes) │ I (3 bytes) │ P (3 bytes) │ CheckSum
```

**La escala es provisional.** Ver la sección de huecos abiertos.

La especificación documenta los Estados 3 y 4 como fases A y C. La fase B
presumiblemente vive en uno de los estados no transcritos.

## Estados no verificados

Los estados 5 a 14 no se transcribieron del Apéndice B. El decodificador
devuelve los nueve bytes crudos con:

```json
{ "verified": false,
  "reason": "layout_no_transcrito_de_apendice_b",
  "raw_payload_hex": "00 01 02 03 04 05 06 07 08" }
```

**No se inventa interpretación.** Un consumidor que reciba `verified: false`
sabe que no debe confiar en un mapeo que no se hizo.

Del Estado 7 se conoce parcialmente el comportamiento por el texto: corresponde
a apertura de relevadores, y la especificación indica que se anexa la lectura
activa del momento en que se ejecuta la orden. Está implementado en el manejo
de downlink.

## Huecos abiertos — preguntas para LAPEM

Tres puntos que solo CFE puede cerrar. Hasta entonces **no se puede declarar
conformidad completa.**

### 1. Estados 5 a 14 del Apéndice B

Falta el layout de diez de los catorce estados. Sin ellos no se puede emitir ni
interpretar la telemetría completa que la tarjeta es capaz de producir.

**Impacto actual:** bajo. Los cuatro verificados cubren energía, tensión,
corriente, potencia e identificación, que es todo lo que el balance energético
necesita.

### 2. Dígitos 4, 5, 6, E y F de la Tabla 4

Cinco divisiones CFE sin código conocido.

**Impacto actual:** nulo para Valle de México Norte (dígito 0). Bloqueante para
desplegar en otras divisiones.

### 3. Escala de V, I y P en los Estados 3 y 4

**Éste es el más importante.** La especificación describe respuestas del medidor
en ASCII con 6 bytes por magnitud, pero la trama empaqueta **3 bytes binarios**
por magnitud. La conversión entre ambos no está documentada.

Hoy se usa un factor provisional centralizado en `ESCALA_PROVISIONAL`:

```python
ESCALA_PROVISIONAL = {
    "voltage": 0.1,    # 3 bytes → volts, décimas
    "current": 0.01,   # 3 bytes → amperes, centésimas
    "power":   1.0,    # 3 bytes → watts
}
```

Las muestras que lo usan se marcan con `scale_provisional: true`.

**Impacto actual:** el Estado 2 (energía) es exacto y es lo que alimenta el
balance energético, así que el producto principal no está afectado. Las
magnitudes instantáneas sí lo están.

**Por qué se dejó fallar en lugar de estimar.** Un dataset con escalas
inventadas envenenaría el entrenamiento del modelo de forma indetectable: las
series se verían plausibles, el modelo convergería, y los parámetros físicos
quedarían mal por un factor constante. Preferimos un hueco declarado a un dato
falso silencioso. Ver [ADR-017](02-decisiones-de-diseno.md#adr-017).

Corregirlo es cambiar una constante.

## Estado de conformidad

| Elemento | Estado |
|---|---|
| Longitud de trama uplink (12 B) | Verificado |
| Longitud de trama downlink (8 B), sin checksum | Verificado |
| Composición del byte de índice | Verificado |
| Composición del byte de instrucción | Verificado |
| Algoritmo CheckSum8 2s complement | **Verificado contra vector oficial** |
| Tabla 4, dígitos 0-3 y 7-D | Verificado |
| Tabla 4, dígitos 4, 5, 6, E, F | **Pendiente** |
| Tabla 5 completa | Verificado |
| Estados 1, 2, 3, 4 | Verificado |
| Estados 5-14 | **Pendiente** |
| Escala V/I/P Estados 3 y 4 | **Provisional** |
| Timeout de 500 ms | Verificado |

## Comportamiento de la flota

### Cadencia

Cada tarjeta emite una ráfaga por intervalo de reporte, 15 minutos por defecto:

| Estado | Cuándo |
|---|---|
| 2 — Lectura Acumulada | Siempre |
| 3 — Medición fase A | Siempre |
| 4 — Medición fase C | Solo si el medidor tiene más de una fase |
| 1 — Identificación | Una vez al día y al arrancar |

Las ráfagas **no están sincronizadas** entre tarjetas. Cada una tiene un desfase
estable derivado de su número de medidor. Una flota real no reporta al unísono,
y sincronizarlas facilitaría de más el alineamiento temporal del balance
energético — haciendo el simulador más fácil que la realidad.

### Acumuladores

El acumulador vive en la tarjeta, no en el simulador: el medidor cuenta y la
tarjeta transmite el acumulado, no el incremento. El consumidor reconstruye
consumo por diferencia entre lecturas consecutivas.

La parte fraccionaria **se arrastra** entre lecturas. Ver
[ADR-020](02-decisiones-de-diseno.md#adr-020).

Da la vuelta en 2³² conforme a la magnitud declarada.

### Direccionamiento del downlink

Una tarjeta solo responde si el número de medidor de los bytes 3-8 coincide con
el propio. En la realidad todas las tarjetas de una división pueden ver el mismo
canal; si respondiera cualquiera, una sola instrucción rompería la flota entera.

## Transporte

### Modo `raw`

Flujo de bytes puro. Las tramas son de longitud fija, así que no hace falta
delimitador ni cabecera de longitud: se lee de 12 en 12. Es el modo más fiel al
enlace de la tarjeta y el más simple de consumir desde cualquier lenguaje.

### Modo `operator`

Líneas JSON que imitan el envolvente de la plataforma del operador celular,
incluida la etiqueta `downlinkData` que menciona la sección 5.4.3.

```json
{"ts":"2025-01-01T00:09:08-06:00","direction":"uplink",
 "meter_serial":"SLRBK9","service_id":"SRV-VMN-0142-01-01",
 "hex":"04 20 FF 00 00 00 01 00 00 00 03 D9","checksum_valid":true,
 "rssi_dbm":-77.5,"latency_ms":509.2}
```

**El gateway debe usar este modo.** Transporta el RSSI y la latencia, que no
caben en la trama y sin los cuales el diagnóstico de enlace es imposible. Ver
[ADR-018](02-decisiones-de-diseno.md#adr-018).
