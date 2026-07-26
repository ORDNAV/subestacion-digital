# 08 — Estado actual

**Corte:** 26 de julio de 2026.

## Resumen

| Componente | Estado | Evidencia |
|---|---|---|
| Contrato REST | **Congelado** v1.0.0 | `contracts/openapi.yaml` |
| Contrato MQTT | **Congelado** v1.1.0 | `contracts/asyncapi.yaml` |
| Codec GWH00-79 | **Conforme** (con 3 huecos declarados) | 47 pruebas, vector oficial |
| Datos climáticos REDMET | **Cargados y validados** | 20 pruebas, 8 760 h reales |
| Topología georreferenciada | **Construida** | 25 pruebas |
| Flota de tarjetas | **Funcionando** | 25 pruebas |
| Servidor TCP GWH00-79 | **Funcionando** | 8 pruebas de integración sobre socket |
| Gateway MQTT | **Funcionando** | 29 pruebas, 7 contra broker real |
| Docker Compose | **Definido** | `docker-compose.yml` |
| Modelo térmico C57.91 | Pendiente | — |
| Modelo de carga acoplado a clima | Pendiente | — |
| Flujo de carga radial | Pendiente | — |
| Outstation DNP3 | Pendiente | — |
| Persistencia TimescaleDB | Pendiente | — |
| API histórica FastAPI | Pendiente | — |

## Métricas del repositorio

```
Código de producción     4 033 líneas
Código de pruebas        2 231 líneas
Pruebas automatizadas      154        todas en verde
```

Desglose de pruebas:

| Archivo | Pruebas | Qué cubre |
|---|---|---|
| `sim/tests/test_gwh0079_conformance.py` | 47 | Codec contra la especificación, vector oficial |
| `sim/tests/test_gwh0079_fleet.py` | 25 | Cadencia, acumuladores, enlace, downlink |
| `sim/tests/test_topology.py` | 25 | Red, verdad de campo, integridad referencial |
| `sim/tests/test_climate_redmet.py` | 20 | Parser REDMET contra archivos reales |
| `sim/tests/test_gwh0079_server.py` | 8 | Integración sobre socket TCP real |
| `gateway/tests/test_translate.py` | 22 | Traducción, fusión, tópicos, QoS |
| `gateway/tests/test_mqtt_integration.py` | 7 | Integración contra broker MQTT real |

## Lo que está verificado con evidencia

### Conformidad del protocolo

El vector oficial de la sección 5.4.2 de CFE GWH00-79 se reproduce **byte a
byte** desde valores semánticos:

```
04 20 FF 00 00 00 32 00 00 01 F4 B6
```

Verificación del checksum: suma de los bytes 1-11 = `0x24A`, byte bajo `0x4A`,
complemento a dos `0x100 − 0x4A = 0xB6`. ✓

Las Tablas 4 y 5 están parametrizadas y verificadas dígito por dígito. Todo
número de medidor del sistema ocupa exactamente 6 bytes ASCII, comprobado en
ambos lados.

### Datos climáticos

Año 2025 completo desde archivos oficiales SIMAT:

```
Muestras       8 760      cero huecos de índice
Procedencia    99.65% medidas · 0.31% interpoladas · 0.05% sustituidas
Sesgo          CUT −2.18 K vs MGH · MER +0.18 K vs MGH
```

Año 2026 parcial: 1 416 muestras, **100% medidas**.

Hay una prueba que verifica que el ciclo diurno tenga la fase correcta —mínimo
de madrugada, máximo por la tarde— precisamente para atrapar un desplazamiento
de índice horario que de otro modo pasaría desapercibido.

### Topología

```
SE-VMN-01  SE Azcapotzalco   est. MGH   19.4850, −99.1840
└─ ALM-VMN-0142
   ├─ TR-VMN-0142-01   75.0 kVA  residencial_denso        util 0.78   12 srv
   ├─ TR-VMN-0142-02  112.5 kVA  comercial                util 0.82   10 srv  ← termopar
   └─ TR-VMN-0142-03   75.0 kVA  comercial                util 1.08   11 srv  ← sobrecargado

SE-VMN-02  SE Cuautitlán     est. CUT   19.7100, −99.1900
└─ ALM-VMN-0287
   ├─ TR-VMN-0287-01  150.0 kVA  industrial               util 0.86    6 srv  ← termopar
   ├─ TR-VMN-0287-02  112.5 kVA  industrial_ligero        util 0.80    9 srv
   └─ TR-VMN-0287-03   75.0 kVA  residencial_periurbano   util 0.68   12 srv
```

60 servicios con números de medidor únicos de 6 bytes ASCII. Construcción
determinista bit a bit.

### Flota y transporte

Medido en 24 h simuladas con 60 tarjetas:

```
Emisiones             15 523
Intentos              15 925
Pérdida global          2.52%
Estados: IDENT 59 · LECTURA 5 556 · FASE_A 5 572 · FASE_C 4 336
```

`FASE_C` es menor porque los medidores monofásicos no emiten el Estado 4.

Detección de fallas de enlace en sus ventanas correctas:

```
h36     ambos servicios      sanos, 0.3% pérdida            → unknown
h1476   SRV-VMN-0287-03-07   rssi −109.6, pérdida 32.9%     → coverage
h3636   SRV-VMN-0142-03-04   rssi  −70.9, pérdida 83.6%     → tamper_suspected
```

Sobre socket TCP real, con tramas decodificadas correctamente y desfases de
flota conservados:

```
04 20 FF 00 00 00 01 00 00 00 03 D9   SLRBK9   03:09:08   rssi −77.5
04 30 00 04 F9 00 01 CC 00 02 26 DA   SLRBK9   03:09:08   rssi −79.8
04 20 FF 00 00 00 01 00 00 00 04 D8   RGR92V   03:07:09   rssi −80.0
```

Downlink de 8 bytes procesado y respondido solo por la tarjeta destinataria.

### Gateway MQTT

Pipeline completo verificado extremo a extremo:

```
GatewayStats(lines_read=400, frames_decoded=400, checksum_failures=0,
             samples_published=122, messages_published=524)

Mensajes por canal: birth 2 · raw 400 · telemetry 122 · death 2
```

**400 tramas → 122 muestras fusionadas**, 3.28 tramas por muestra. Un tercio del
volumen de mensajes.

Tópico y payload conformes al contrato:

```
sdt/v1/valle-de-mexico-norte/SE-VMN-01/ALM-VMN-0142/TR-VMN-0142-01/SRV-VMN-0142-01-01/telemetry

{"ts":"2025-01-01T00:09:08-06:00","ingested_ts":"...","seq":1,
 "asset_id":"SRV-VMN-0142-01-01","quality":"good","meter_serial":"SLRBK9",
 "frame_state":2,"frame_states":[2,3,4],"rssi_dbm":-76.7,
 "e_active_kwh":0,"e_reactive_kvarh":0,"v_a":...,"i_a":...}
```

Un `birth` y un `death` por subestación, ambos retenidos, con testamento propio
por conexión.

## Lo que NO está verificado

Honestidad sobre los límites del estado actual:

| Área | Situación |
|---|---|
| Escala de V/I/P en Estados 3 y 4 | **Provisional.** Los valores instantáneos usan un factor no confirmado con LAPEM. La energía del Estado 2 sí es exacta. |
| Estados 5 a 14 | Sin transcribir. Se emiten y decodifican como bytes crudos con `verified: false`. |
| Divisiones 4, 5, 6, E, F | Sin código conocido. `decode_index` lanza excepción. |
| Física de carga | La fuente de lecturas actual (`SyntheticReadingSource`) es un **placeholder** con perfiles diarios plausibles, marcado como tal en el código. No acopla temperatura, estacionalidad ni flujo de carga. |
| Modelo térmico | No existe todavía. `top_oil_source` y `hotspot_c` están en el contrato pero nadie los produce aún. |
| Balance energético | El contrato lo define; el cálculo no está implementado. |
| Rendimiento a escala completa | Probado con 60 servicios. No se ha medido con 1 200. |
| Seguridad MQTT | Broker con conexiones anónimas. Apto para red aislada, no para exposición. |

## Dependencias

| Paquete | Uso |
|---|---|
| `xlrd` 2.0.2 | Lectura de los `.xls` OLE2 heredados de REDMET |
| `aiomqtt` 2.5.1 | Cliente MQTT del gateway |
| `pytest` + `pytest-asyncio` | Pruebas |
| `amqtt` 0.11.3 | Broker MQTT en Python puro, solo para pruebas |

Deliberadamente ligero. El simulador y el servidor no dependen de nada fuera de
la biblioteca estándar salvo `xlrd`.

## Cómo reproducir

```bash
# Pruebas
cd sim     && PYTHONPATH=src            python3 -m pytest tests/ -q
cd gateway && PYTHONPATH=src:../sim/src python3 -m pytest tests/ -q

# Pila completa
docker compose up

# Solo el servidor GWH00-79
cd sim && PYTHONPATH=src python3 -m subsim.protocols.gwh0079_server
```
