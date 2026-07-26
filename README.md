# Subestación Digital — Simulador SCADA para Gemelo Digital

> **Documentación completa en [`docs/`](docs/README.md)** — decisiones de
> diseño, arquitectura, hallazgos de datos, referencia del protocolo, estado y
> pendientes. Si vas a retomar el proyecto o tocar código, empieza por
> [`docs/02-decisiones-de-diseno.md`](docs/02-decisiones-de-diseno.md): varias
> cosas que parecen simplificables son deliberadas.

Simulador de una subestación de distribución CFE (División **Valle de México
Norte**) que emite telemetría por los mismos protocolos que usaría el sistema
real, para dos propósitos:

1. Validar la ingesta de un visualizador web 3D georreferenciado.
2. Generar datos con suficiente fidelidad física para entrenar modelos
   *physics-informed* de mantenimiento predictivo.

## Estado actual

| Componente | Estado | Nota |
|---|---|---|
| Contrato REST (`contracts/openapi.yaml`) | **Listo, v1.0.0** | Congelado. El equipo web puede empezar. |
| Contrato MQTT (`contracts/asyncapi.yaml`) | **Listo, v1.0.0** | Congelado. |
| Codec GWH00-79 | **Listo, 47 pruebas verdes** | Validado contra el vector oficial de CFE. |
| Servidor GWH00-79 | Pendiente | |
| Outstation DNP3 | Pendiente | |
| Simulador de planta | Pendiente | |
| Forcing climático | **Bloqueado** | Ver "Datos climáticos". |
| Pipeline de ingesta | Pendiente | |

## Alcance de la topología (escala reducida)

Escala deliberadamente pequeña para verificar el modelado antes de escalar:

- 1 subestación 115/23 kV — `SE-VMN-01`, zona Azcapotzalco
- 1 alimentador de 23 kV — `ALM-VMN-0142`
- 6 transformadores de distribución 23 kV / 220-127 V (75, 112.5 y 150 kVA)
- ~60 servicios de baja tensión, cada uno con Tarjeta de Escalamiento GWH00-79
- 3 meses de histórico (abril–junio 2026: temporada seca-caliente del Valle,
  que es cuando el estrés térmico es máximo) + streaming continuo

Una vez validado, la misma configuración escala a 4 alimentadores / 40
transformadores / 1200 servicios cambiando un archivo de escenario.

## Sobre el codec GWH00-79

La especificación CFE GWH00-79 no es un protocolo de subestación: define la
**Tarjeta de Escalamiento**, una interfaz IoT celular que reporta datos de
medidores de baja tensión hacia SiNaMed. Aquí se usa para el lado BT del
transformador; el lado MT habla DNP3.

**Verificado contra el texto de la especificación:**

- Trama de uplink de 12 bytes: `Índice | Confirmación Instrucción | Datos(9) | CheckSum`
- Trama de downlink de 8 bytes: `Índice | Instrucción | Datos(6)` — **sin checksum**
- Byte de índice: nibble alto = División (Tabla 4), nibble bajo = Tecnología (Tabla 5)
- Byte de instrucción: nibble alto = comando al medidor, nibble bajo = programación de tarjeta
- CheckSum8 complemento a 2
- Estados 1, 2, 3 y 4 del Apéndice B
- Timeout de 500 ms

**Vector oficial** (sección 5.4.2), usado como prueba de conformidad:

```
04 20 FF 00 00 00 32 00 00 01 F4 B6
│  │  │  └──────┬──┘ └──────┬──┘ └─ CheckSum8 2s = 0xB6
│  │  │         │           └─ Lectura activa   = 500 kWh
│  │  │         └─ Lectura reactiva = 50 kvarh
│  │  └─ Relleno 0xFF
│  └─ Instrucción 0x20 → Estado 2, Lectura Acumulada
└─ Índice 0x04 → Valle de México Norte, Bifásico GWH00-34
```

La suma de los doce bytes es 0 mod 256; esa propiedad se prueba explícitamente.

**Provisional — requiere confirmación con LAPEM antes de declarar conformidad:**

- Estados 5 a 14 del Apéndice B: no transcritos. El codec devuelve los bytes
  crudos con `verified: False` en lugar de inventar una interpretación.
- Dígitos 4, 5, 6, E y F de la Tabla 4 (divisiones): `decode_index` falla
  ruidosamente si aparecen, en vez de adivinar.
- Escala de V/I/P en los Estados 3 y 4. La especificación describe respuestas
  ASCII de 6 bytes por magnitud desde el medidor, pero la trama empaqueta 3
  bytes binarios por magnitud. La conversión está centralizada en
  `ESCALA_PROVISIONAL` para que corregirla sea de una línea.

Este es el punto que más conviene cerrar temprano: son tres preguntas concretas
a LAPEM y desbloquean la conformidad completa.

## Datos climáticos

Datos **reales** de REDMET (Red de Meteorología y Radiación Solar del SIMAT,
CDMX) cargados y validados: `2026TMP.xls`, `2026RH.xls`, `2026WSP.xls`,
`2026WDR.xls` en `data/climate/`.

**Formato.** Un .xls heredado (OLE2) por parámetro y año. `FECHA` es serial de
Excel (época 1899-12-30), `HORA` va de 1 a 24 etiquetando el intervalo que
*termina* en esa hora, y `-99` es el centinela de faltante. Zona local
UTC-6 fija — México no aplica horario de verano desde 2022.

**Estación elegida: MGH (Miguel Hidalgo).** De las 28 estaciones del archivo,
solo seis tienen los cuatro parámetros por encima del 98.9% (CUT, MGH, UAX,
MER, PED, BJU), y de ellas únicamente MGH y CUT están en la mitad norte de la
ZMVM. MGH colinda directamente con Azcapotzalco y tiene **100% de cobertura**
en los cuatro parámetros. Cadena de respaldo: CUT → MER.

Varias estaciones del norte que se esperarían útiles están vacías en este
archivo: TLA, XAL, FAC y SFE reportan 0% en todo, y GAM solo 1.7% en
temperatura.

**Resultado de la carga:** 1416 muestras horarias, 100% medidas, cero
interpolación, cero sustitución, cero huecos de índice.

```
Cobertura : 2026-01-01T00:00-06:00 → 2026-03-01T00:00-06:00
T          : min 5.3 °C | media 16.7 °C | max 28.8 °C
Sesgo      : CUT −3.41 K vs MGH | MER −0.32 K vs MGH
Horas >30°C: 0
```

El sesgo de CUT es físicamente coherente: sitio periurbano más abierto, con
enfriamiento radiativo nocturno más fuerte. Se corrige antes de sustituir; un
escalón de 3.4 K metido sin corregir contaminaría el ajuste del modelo térmico.

### Ventana de trabajo: año completo 2025

Se usa **2025 completo** (8760 horas, 99.65% medidas, 0.31% interpoladas,
0.05% sustituidas). El ciclo estacional completo importa porque gobierna el
perfil de carga, que es el driver real de degradación.

El archivo 2026 (enero–febrero, 1416 h, 100% medidas) queda disponible como
conjunto de validación temporalmente separado.

## Hallazgo: el ambiente no degrada transformadores en el Valle de México

Análisis de las 18 estaciones REDMET con cobertura útil en 2025:

```
Máximo absoluto de toda la ZMVM en 2025 ............ 32.8 °C  (VIF)
Estación más cálida, horas sobre 30 °C ............. 68 de 8760  (0.8%)
MGH, máximo anual .................................. 30.6 °C  (5 h sobre 30)
CUT, máximo anual .................................. 32.3 °C  (59 h sobre 30)
```

IEEE C57.91 usa **30 °C como ambiente nominal**. A 2 240 m, la cuenca está casi
siempre por debajo. Un transformador a carga nominal en el Valle de México
corre *más frío* que su punto de diseño.

**Consecuencia de diseño: el driver de degradación es la sobrecarga, no el
clima.** El incremento de punto caliente sobre el ambiente escala con carga², vía
I²R. Lo que envejece aislamiento aquí es sobrecarga sostenida y desbalance de
fases. La saturación de red por olas de calor es un fenómeno de Monterrey, Baja
California y Golfo Norte —donde se llega a 45 °C—, no de la ZMVM.

### El acoplamiento que hace fuerte al proyecto

La carga no medida calienta el transformador exactamente igual que la medida,
pero no aparece en ninguna trama GWH00-79. Entonces:

| Fuente | Qué mide |
|---|---|
| Modelo térmico con aceite **medido** | carga **total** |
| Medidores GWH00-79 | carga **facturada** |
| Diferencia | **robo, inferido por termodinámica** |

Detectar robo por física en lugar de por contabilidad tiene una propiedad que
el balance energético solo no tiene: es inmune a que la medición misma esté
comprometida. Y es exactamente la estructura donde un PINN aporta — ODE
conocida, estado parcialmente observado, ley de conservación que debe cerrar.

Los transformadores con termopar dejan de ser solo verdad de campo para el
ajuste y pasan a ser **anclas de auditoría física**.

## Topología

Dos subestaciones de Valle de México Norte, elegidas por contraste climático y
de carga. Si un modelo entrenado en una zona funciona en la otra, aprendió
física y no un microclima.

```
SE-VMN-01  SE Azcapotzalco   est. MGH   19.4850, -99.1840
└─ ALM-VMN-0142
   ├─ TR-VMN-0142-01   75.0 kVA  residencial_denso        util 0.78   12 srv
   ├─ TR-VMN-0142-02  112.5 kVA  comercial                util 0.82   10 srv  ← termopar
   └─ TR-VMN-0142-03   75.0 kVA  comercial                util 1.08   11 srv  ← SOBRECARGADO

SE-VMN-02  SE Cuautitlán     est. CUT   19.7100, -99.1900
└─ ALM-VMN-0287
   ├─ TR-VMN-0287-01  150.0 kVA  industrial               util 0.86    6 srv  ← termopar
   ├─ TR-VMN-0287-02  112.5 kVA  industrial_ligero        util 0.80    9 srv
   └─ TR-VMN-0287-03   75.0 kVA  residencial_periurbano   util 0.68   12 srv
```

60 servicios, todos con número de medidor de 6 bytes ASCII únicos —
exactamente lo que exigen los pares 6-11 de la trama de Estado 1.

La red es determinista: con el mismo `scenario_id` y `seed`, coordenadas y
seriales son idénticos bit a bit. Cada transformador deriva su semilla de su
propio id, así que agregar uno no altera los demás.

### Verdad de campo, separada del flujo

Las inyecciones de falla se serializan a `ground_truth.json`, **nunca** al
payload de telemetría. Si la fracción de carga no medida viajara junto al dato
que consume el modelo, el entrenamiento sería una tautología. El simulador debe
poder mentirle al modelo tan bien como le mentiría la realidad.

El escenario cubre los casos que deben poder distinguirse entre sí:

| Inyección | Activo | Propósito |
|---|---|---|
| Robo constante 14 kW | TR-VMN-0142-03 | Caso fácil, sobre un activo ya sobrecargado |
| Robo nocturno 8 kW | TR-VMN-0287-03 | Difícil: coincide con el valle de carga |
| Sobrecarga ×1.22 | TR-VMN-0142-03 | Sobrecarga **con** robo |
| Sobrecarga ×1.15 | TR-VMN-0287-01 | **Control negativo**: sobrecarga sin robo |
| Enlace, RSSI −113 dBm | SRV-VMN-0287-03-07 | Cobertura mala genuina |
| Enlace, RSSI −71 dBm, 85% pérdida | SRV-VMN-0142-03-04 | Firma de manipulación |

El control negativo no es opcional. Sin él, un detector que marque todo lo
caliente obtendría puntuación perfecta sin haber aprendido a distinguir nada.

Las dos firmas de enlace son separables por construcción: cobertura mala trae
RSSI pobre; manipulación trae RSSI sano con silencio.

## Decisiones de diseño que conviene conocer

**Por qué el formato de series de tiempo es columnar.** `index` + un arreglo por
métrica, en lugar de un arreglo de objetos. Reduce el payload ~60% y se mapea
directo a las librerías de gráficas. Los huecos van como `null` explícito y
nunca se omiten ni se rellenan: distinguir "sin dato" de "cero" es la diferencia
entre un balance energético correcto y uno que acusa de robo a un medidor que
solo estaba desconectado.

**Por qué existe el canal de tramas crudas.** `sdt/v1/{division}/raw/gwh0079`
publica los 12 bytes en hexadecimal *antes* de decodificar, incluidas las tramas
que fallan el checksum. Sirve para demostrar fidelidad ante CFE y para depurar
sin instrumentar el simulador. No es para la vista principal.

**Por qué `top_oil_source` es obligatorio en cada muestra.** Solo una muestra de
transformadores llevará termopar; en el resto la temperatura es estimada. Ese
contraste no es un detalle de implementación, es el argumento comercial: pagas
instrumentación en 30 activos y obtienes estimación en 30 000. El visualizador
debe representarlo, no ocultarlo.

**Por qué el residual de pérdidas lleva `confidence`.** El residual no explicado
absorbe error de medición, medidores fuera de línea y desfase de sincronización,
además de robo. Por debajo de 0.7 no es accionable. Presentarlo sin esa
salvedad produciría acusaciones falsas.

## Servidor GWH00-79

Emula la flota de 60 Tarjetas de Escalamiento y la expone por TCP.

```bash
cd sim
PYTHONPATH=src python3 -m subsim.protocols.gwh0079_server   # :20079
```

**Dos modos de transporte.** `raw` es flujo de bytes puro: las tramas son de
longitud fija (12 uplink, 8 downlink) así que no hace falta delimitador. Es el
modo más fiel al enlace de la tarjeta y el más simple de consumir.

`operator` son líneas JSON que imitan el envolvente de la plataforma del
operador celular, incluida la etiqueta `downlinkData` de la sección 5.4.3. Es
lo que vería SiNaMed: la tarjeta no habla con SiNaMed directamente, habla con
la plataforma del operador, que reenvía. **El gateway debe usar este modo** —
ver abajo por qué.

### El RSSI no va dentro de la trama

Ninguno de los cuatro estados verificados del Apéndice B tiene campo para él, y
no le inventamos uno a la especificación. En la realidad lo reporta el módulo
celular en la capa de transporte. Aquí se modela igual: `TransportMetadata`
acompaña a la trama sin formar parte de ella.

Esto no es purismo. **La firma que separa mala cobertura de manipulación es
justamente una discrepancia entre capas**: transporte con señal sana,
aplicación sin dato. Si el RSSI viviera dentro de la trama, esa discrepancia
sería inexpresable.

```
SRV-VMN-0287-03-07   rssi=-109.6 dBm   pérdida 32.9%   → coverage
SRV-VMN-0142-03-04   rssi= -70.9 dBm   pérdida 83.6%   → tamper_suspected
```

El diagnóstico se evalúa sobre la **tasa de pérdida de la ventana de 24 h**, no
sobre el estado instantáneo. Un enlace con 35% de pérdida figura `online` casi
siempre —la probabilidad de cuatro fallos consecutivos es 1.5%— y aun así está
enfermo. Mirar solo el estado dejaría escapar la cobertura intermitente, que es
el caso más común.

### Bugs encontrados durante la construcción

Los tres tenían pruebas de regresión asociadas y ninguno era visible sin
ejecutar:

1. **Solo 1 de 60 tarjetas emitía.** La fase se calculaba como
   `(segundos_desde_medianoche − offset) % periodo < 1 s`. Con pasos de reloj
   iguales al intervalo de reporte, esa expresión es constante por tarjeta y
   solo se cumplía para la de desfase ≈ 0. Sustituido por un planificador con
   vencimiento explícito, independiente del tamaño de paso.

2. **La flota reportaba al unísono.** Las tramas se estampaban con el instante
   del paso del reloj en lugar de con su hora programada, lo que colapsaba
   todos los desfases a la misma marca.

3. **Las inyecciones de la verdad de campo ignoraban `start_hour`.** Se
   aplicaban desde el instante cero. El evento detectable no es el estado
   degradado en sí, es la **transición** desde el estado sano: sin ella no hay
   nada que detectar.

Un cuarto, de diseño: `decoded` era un campo que solo `from_bytes` poblaba, de
modo que una trama construida con `build_estado_*` lo tenía vacío. Ahora se
calcula bajo demanda.

### Detalles que afectan al balance energético

**El acumulador arrastra la fracción.** Los registros de la trama son enteros.
Truncar en cada intervalo perdería hasta 1 kWh por lectura; a 96 lecturas
diarias eso deriva el acumulado decenas de kWh al mes y arruina el balance.

**Las tramas corruptas se entregan, no se descartan.** Una tarjeta intervenida
emite basura antes que callar del todo, y esa basura es evidencia: llega, falla
el checksum y queda registrada en el canal de diagnóstico.

**El downlink solo lo atiende la tarjeta destinataria.** Todas las tarjetas de
una división pueden ver el mismo canal; si respondiera cualquiera, una sola
instrucción rompería la flota.

## Gateway MQTT

```
servidor GWH00-79  --TCP/JSON-->  gateway  --MQTT-->  visualizador web
```

```bash
docker compose up          # broker + simulador + gateway
```

Puertos: **1883** MQTT/TCP · **9001** MQTT/WebSocket · **20079** GWH00-79.

El visualizador debe conectarse al **9001**. Un navegador no puede abrir un
socket TCP crudo, así que WebSocket es la única vía.

### Las ráfagas se fusionan en una sola muestra

Una ráfaga de una tarjeta son tres tramas —Estado 2 energía, Estado 3 fase A,
Estado 4 fase C— que describen **la misma muestra del mismo servicio en el
mismo instante**. El esquema `ServiceSample` del contrato las tiene todas en un
objeto, así que publicarlas por separado obligaría al visualizador a
reensamblarlas.

Medido en el pipeline real: **400 tramas → 122 muestras**, 3.28 tramas por
muestra. Un tercio del volumen de mensajes.

Si se pierde una trama, la muestra sale parcial: los campos ausentes se
**omiten** —nunca en cero— y `quality` pasa a `uncertain`. Los medidores
monofásicos no emiten el Estado 4, así que su ráfaga completa es `[2, 3]`;
esperarles el 4 los dejaría eternamente incompletos y contaminaría el
indicador de calidad de toda la flota.

Esto obligó a añadir `frame_states` al contrato → **asyncapi 1.1.0**, cambio
aditivo, `frame_state` se conserva. Ver `contracts/CHANGELOG.md`.

### Un cliente MQTT por subestación

El Last Will and Testament es propiedad **de la conexión**, no del mensaje: un
cliente solo puede registrar un testamento. Como el contrato define un `death`
por subestación, un único cliente no podría cumplirlo — si el gateway muriera,
el broker publicaría la muerte de una subestación y dejaría a la otra
figurando viva para siempre.

Por eso hay un cliente por subestación con su propio testamento, igual que los
Edge Nodes de Sparkplug B. El nacimiento se publica **después** de registrar el
testamento, para que nunca exista una ventana en la que el publicador figure
vivo sin quién anuncie su muerte.

### Otras decisiones del gateway

**Las tramas corruptas se publican, no se descartan.** El canal crudo existe
para exhibirlas; filtrarlas en el gateway borraría la evidencia de manipulación
antes de que nadie la viera.

**Lo que quede a medio fusionar se publica al apagar**, marcado como
incompleto. Perderlo sesgaría el histórico justo en los bordes de cada corrida.

**Un cliente lento se desconecta en lugar de frenar la planta.** Mejor perder
un consumidor que bloquear la simulación entera por su búfer.

## Estructura

```
subestacion-digital/
├─ contracts/
│  ├─ openapi.yaml          # REST: catálogo, histórico, analítica
│  ├─ asyncapi.yaml         # MQTT: tiempo real, salud, eventos
│  └─ CHANGELOG.md
├─ sim/
│  ├─ src/subsim/
│  │  ├─ protocols/
│  │  │  └─ gwh0079.py      # codec CFE GWH00-79
│  │  ├─ climate.py         # (pendiente)
│  │  ├─ thermal.py         # (pendiente) IEEE C57.91
│  │  └─ topology.py        # (pendiente)
│  └─ tests/
│     └─ test_gwh0079_conformance.py
└─ data/
   └─ climate/              # dejar aquí el CSV de REDMET
```

## Ejecutar las pruebas

```bash
cd sim
pip install pytest --break-system-packages
PYTHONPATH=src python3 -m pytest tests/ -q
```

## Referencias

- [CFE GWH00-79 — Tarjeta de Escalamiento (LAPEM)](https://lapem.cfe.gob.mx/normas/pdfs/n/GWH00-79.pdf)
- [CFE GWH00-34 — Medidores electrónicos monofásicos y bifásicos](https://lapem.cfe.gob.mx/normas/pdfs/f/GWH00-34.pdf)
- [REDMET — Red de Meteorología y Radiación Solar, Datos Abiertos CDMX](https://datos.cdmx.gob.mx/dataset/redmet)
- IEEE C57.91 — Guide for Loading Mineral-Oil-Immersed Transformers
- IEEE 1815 (DNP3)
