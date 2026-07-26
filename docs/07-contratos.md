# 07 — Contratos de integración

Guía de consumo para el equipo del visualizador.

| Contrato | Archivo | Versión |
|---|---|---|
| REST — catálogo, histórico, analítica | `contracts/openapi.yaml` | **1.0.0** |
| MQTT — tiempo real, salud, eventos | `contracts/asyncapi.yaml` | **1.1.0** |
| Historial de cambios | `contracts/CHANGELOG.md` | — |

## Política de versionado

Cambios compatibles —campos opcionales nuevos, canales o endpoints nuevos— suben
la **versión menor**. Cambios incompatibles suben la **mayor** y se sirven en un
prefijo de ruta o tópico nuevo (`/v2`, `sdt/v2/...`).

**Puedes fijar una versión menor y actualizar cuando quieras:** nada de lo que ya
consumas dejará de funcionar dentro de la misma mayor.

El mecanismo ya se ejerció una vez: la fusión de ráfagas obligó a añadir
`frame_states` y se subió a asyncapi 1.1.0 de forma aditiva, conservando
`frame_state`.

## Reparto de responsabilidades

```
REST   →  catálogo (cambia poco, cacheable) + histórico
MQTT   →  tiempo real
```

Los datos en vivo **no** se sirven por REST. El histórico **no** se sirve por
MQTT.

## Patrón de consumo recomendado

```
1. Suscribirse a  sdt/v1/system/status  y  sdt/v1/+/+/birth
   ANTES de cargar el catálogo. Así no se pierden eventos durante el arranque.

2. GET /v1/assets/topology
   Grafo completo + GeoJSON en una sola llamada. Construye la escena 3D entera.

3. GET /v1/timeseries/... o /v1/timeseries/batch
   Histórico para las vistas que lo requieran.

4. Suscribirse a los tópicos de telemetría que la vista necesite.

5. Reconciliar: descartar mensajes en vivo con `ts` anterior al último punto
   del histórico ya cargado.
```

## MQTT

### Conexión

**Usa el puerto 9001 (WebSocket).** Un navegador no puede abrir sockets TCP
crudos, así que MQTT sobre TCP puro (1883) no es alcanzable desde el frontend.

### Estructura de tópicos

```
sdt/v1/{division}/{substation}/{feeder}/{transformer}/{service}/{channel}
```

Los niveles se omiten según el activo. `sdt` = Subestación Digital Telemetría.

Ejemplo real:

```
sdt/v1/valle-de-mexico-norte/SE-VMN-01/ALM-VMN-0142/TR-VMN-0142-01/SRV-VMN-0142-01-01/telemetry
```

**Todos los niveles usan los mismos identificadores que la API REST.** Un id
obtenido del catálogo se convierte en tópico sin traducción. Esa simetría es
deliberada: permite suscribirse a lo que acabas de cargar.

La división va en minúsculas con guiones: `valle-de-mexico-norte`.

### Canales

| Canal | QoS | Retenido | Cadencia |
|---|---|---|---|
| `telemetry` (servicio) | 0 | no | 15 min, no sincronizada |
| `telemetry` (transformador) | 0 | no | 1 min |
| `telemetry` (alimentador) | 0 | no | 5 s |
| `health` | 1 | **sí** | Ante cambio de estado + latido 5 min |
| `events` | 1 | no | Ante evento |
| `birth` | 1 | **sí** | Al conectar el publicador |
| `death` | 1 | **sí** | LWT, o apagado ordenado |
| `raw/gwh0079` | 0 | no | Cada trama — **no consumir en la vista principal** |
| `system/status` | 1 | **sí** | Periódico |

**Nunca se usa QoS 2.** El handshake de cuatro fases no se justifica y los
consumidores son idempotentes por diseño: todos los mensajes llevan `seq`.

### Ciclo de vida

Inspirado en Sparkplug B pero simplificado. Cada publicador emite un `birth`
retenido al conectarse, declarando qué métricas va a publicar, y registra un
Last Will and Testament en `death`.

Esto permite distinguir tres situaciones que de otro modo se ven iguales:

- **El activo no existe** — no hay `birth` retenido.
- **Existe pero está callado** — hay `birth`, hay `death`.
- **Existe y reporta** — hay `birth`, no hay `death`.

Sin sondear.

Hay **un publicador por subestación**, cada uno con su propio testamento. Ver
[ADR-022](02-decisiones-de-diseno.md#adr-022).

### Envolvente común

Todo mensaje de telemetría lleva:

| Campo | Significado |
|---|---|
| `ts` | Momento de la **medición**, no de la publicación. Si la trama llegó retrasada, refleja el instante original. |
| `ingested_ts` | Momento en que el gateway procesó el dato. La diferencia con `ts` es la latencia real del enlace. |
| `seq` | Contador monótono por publicador. Un salto indica pérdida; un retroceso, reinicio. |
| `asset_id` | Identificador del activo. |
| `quality` | `good` / `uncertain` / `bad` / `stale`, semántica OPC UA. |

**Nunca descartes silenciosamente lo que no sea `good`. Represéntalo.**

### Muestra de servicio

```json
{
  "ts": "2025-01-01T00:09:08-06:00",
  "ingested_ts": "2026-07-26T08:53:43+00:00",
  "seq": 1,
  "asset_id": "SRV-VMN-0142-01-01",
  "quality": "good",
  "meter_serial": "SLRBK9",
  "frame_state": 2,
  "frame_states": [2, 3, 4],
  "rssi_dbm": -76.7,
  "e_active_kwh": 0,
  "e_reactive_kvarh": 0,
  "v_a": 127.4, "i_a": 12.35, "p_a": 1573.0,
  "v_c": 127.1, "i_c": 12.02, "p_c": 1528.0
}
```

`frame_states` indica qué tramas GWH00-79 se fusionaron. Una ráfaga son varias
tramas que describen la misma muestra; el gateway las une para que no tengas que
reensamblarlas.

**Si falta alguna, los campos correspondientes se omiten** —no llegan en cero— y
`quality` pasa a `uncertain`. Los medidores monofásicos no emiten el Estado 4;
su ráfaga completa es `[2, 3]`, no una incompleta.

### Muestra de transformador — dos campos obligatorios de leer

```json
{
  "asset_id": "TR-VMN-0142-02",
  "load_kva": 92.4, "load_pu": 0.82,
  "ambient_c": 21.3,
  "top_oil_c": 58.2,
  "top_oil_source": "measured",
  "hotspot_c": 71.6,
  "aging_factor": 0.31
}
```

**`top_oil_source`** distingue `measured` de `estimated`. Solo una muestra de la
flota lleva termopar; en el resto la temperatura la infiere el modelo. **El
visualizador debe representar esa diferencia visualmente.** No es un detalle de
implementación: es el argumento comercial del sistema —se instrumenta una
muestra y se estima en toda la flota— y ocultarlo convertiría una estimación
defendible en una medición falsa.

**`hotspot_c` siempre es estimado.** El punto caliente nunca se mide en campo.

### Salud de enlace

```json
{
  "service_id": "SRV-VMN-0142-03-04",
  "state": "degraded",
  "rssi_dbm": -70.9,
  "frame_loss_pct": 83.6,
  "checksum_errors_1h": 4,
  "diagnosis_hint": "tamper_suspected"
}
```

`diagnosis_hint` es **heurística, no conclusión**. `tamper_suspected` significa
señal sana con dato ausente o corrupto — puede ser manipulación o una tarjeta
averiada. Señala a quién visitar, no a quién sancionar. Preséntalo con esa
salvedad.

Las métricas se calculan sobre **ventana deslizante de 24 h**, no acumuladas
desde el inicio. Un enlace que estuvo caído y lleva un día sano se ve sano.

## REST

### Endpoints principales

```
GET  /v1/assets/topology                       grafo completo + GeoJSON
GET  /v1/assets/{substations|feeders|transformers|services}
GET  /v1/timeseries/{assetType}/{assetId}      histórico columnar
POST /v1/timeseries/batch                      varias series, evita N+1
GET  /v1/analytics/energy-balance              balance por transformador
GET  /v1/analytics/thermal/{transformerId}     estado térmico
GET  /v1/health/links                          salud de enlaces
GET  /v1/meta/metrics                          catálogo de métricas
```

### Formato columnar de series

```json
{
  "asset_type": "transformer",
  "asset_id": "TR-VMN-0142-03",
  "index": ["2025-05-01T00:00:00-06:00", "..."],
  "series": {
    "load_kva": [42.1, 45.8, null, 51.2],
    "top_oil_c": [58.2, 60.1, 61.4, 63.9]
  },
  "units": { "load_kva": "kVA", "top_oil_c": "degC" },
  "truncated": false
}
```

`index[i]` corresponde a `series[m][i]` para toda métrica `m`. Reduce el payload
alrededor de 60% frente a un arreglo de objetos y se mapea directo a las
librerías de gráficas.

**Los huecos van como `null` explícito.** Nunca se omiten ni se rellenan. Esto
importa más de lo que parece: distinguir "sin dato" de "cero" es la diferencia
entre un balance energético correcto y uno que acusa de robo a un medidor que
solo tuvo mala cobertura.

`truncated: true` significa que el resultado se recortó por `max_points`. **Avisa
al usuario** en lugar de mostrar una serie incompleta como si estuviera completa.

Para rangos grandes usa `agg` + `interval`; el servidor rechaza con 413 las
peticiones crudas que excedan el tope.

### Balance energético

```json
{
  "transformer_id": "TR-VMN-0142-03",
  "energy_in_kwh": 1842.3,
  "energy_billed_kwh": 1690.1,
  "loss_kwh": 152.2, "loss_pct": 8.26,
  "technical_loss_kwh": 41.7,
  "unexplained_kwh": 110.5,
  "confidence": 0.91,
  "services_total": 11, "services_reporting": 10
}
```

**`unexplained_kwh` no es una acusación de robo.** Absorbe también error de
medición, medidores fuera de línea y desfase de sincronización.

**Filtra siempre por `confidence` antes de mostrar nada al usuario final.** Por
debajo de 0.7 el residual no es accionable.

### Catálogo de métricas

`GET /v1/meta/metrics` es la fuente única de verdad para nombres, unidades,
rangos válidos y etiquetas de despliegue. **Lee de ahí en lugar de codificar
unidades a mano.**

El campo `source` distingue `gwh0079`, `dnp3`, `derived` y `model`. **`model`
indica una estimación, no una medición.**

## Tiempo y unidades

- Todas las marcas de tiempo son **ISO 8601 con offset explícito**.
- El sistema opera internamente en UTC; la zona local de referencia es
  `America/Mexico_City`, UTC−6 fijo (México no aplica horario de verano desde
  2022).
- Unidades SI salvo indicación: energía en kWh, potencia aparente en kVA,
  temperatura en °C.

## Desarrollo contra un mock

Los contratos están congelados, así que el frontend puede desarrollar sin el
simulador. Herramientas sugeridas: Prism o Microcks para el OpenAPI; cualquier
broker MQTT local con un publicador de ejemplo para el AsyncAPI.

Para tráfico realista, `docker compose up` levanta la pila completa y publica
datos verdaderos.
