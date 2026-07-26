# 03 — Arquitectura

## Vista general

```
┌─────────────────────────── SIMULADOR (sim/) ────────────────────────────┐
│                                                                          │
│  climate.py          topology.py           [pendiente]                   │
│  REDMET .xls  ────►  2 SE / 6 TR / 60 SRV  ────► thermal.py C57.91       │
│  8 760 h reales      georreferenciado             loads.py               │
│       │                    │                      powerflow.py          │
│       └────────────────────┴──────────┬──────────────────┘               │
│                                       ▼                                  │
│                            ReadingSource (protocolo)                     │
│                                       │                                  │
│              ┌────────────────────────┴────────────────────┐             │
│              ▼                                             ▼             │
│   gwh0079_fleet.py                              [pendiente]              │
│   60 tarjetas, enlace celular                   dnp3_outstation.py       │
│   acumuladores, downlink                        lado media tensión       │
│              │                                             │             │
│              ▼                                             ▼             │
│   gwh0079_server.py :20079                            :20000             │
│   modo raw | operator                                                    │
└──────────────┬───────────────────────────────────────────┬──────────────┘
               │ TCP: líneas JSON                          │ DNP3/TCP
               ▼                                           ▼
┌────────────────────────── GATEWAY (gateway/) ───────────────────────────┐
│  translate.py     decodifica, fusiona ráfagas, mapea al contrato        │
│  runner.py        un cliente MQTT por subestación, birth/death/LWT      │
└──────────────┬──────────────────────────────────────────────────────────┘
               │ MQTT
               ▼
       ┌───────────────┐        ┌──────────────────┐   ┌─────────────────┐
       │  Mosquitto    │        │  [pendiente]     │   │  [pendiente]    │
       │  1883 TCP     │───────►│  TimescaleDB     │──►│  FastAPI :8080  │
       │  9001 WS      │        │  hypertables     │   │  histórico REST │
       └───────┬───────┘        └──────────────────┘   └────────┬────────┘
               │ WebSocket                                      │ REST
               └────────────────────┬───────────────────────────┘
                                    ▼
                    VISUALIZADOR WEB 3D GEORREFERENCIADO
```

## Principio de separación

El sistema está partido en tres capas con una regla estricta: **cada capa
desconoce el vocabulario de la de abajo**.

| Capa | Sabe de | No sabe de |
|---|---|---|
| Simulación (`subsim`) | Física, topología, clima | MQTT, tópicos, JSON del contrato |
| Protocolo (`subsim.protocols`) | Tramas, bytes, checksums, enlace celular | Tópicos, esquema del visualizador |
| Gateway (`gwgateway`) | Contrato, tópicos, QoS | Física, ODEs, geografía |

El gateway es el **único punto donde el vocabulario de la especificación CFE se
traduce al del contrato**. Todo lo que sabe de tramas de 12 bytes muere ahí. Un
cambio en la especificación GWH00-79 no se filtra al resto del sistema.

## Componentes

### `sim/src/subsim/climate.py` — 482 líneas

Forcing climático desde archivos REDMET reales.

- Interfaz `ClimateProvider` con implementación `RedmetProvider`.
- Parsea `.xls` OLE2 heredados: serial de fecha Excel, hora 1–24 como fin de
  intervalo, centinela `-99`, rangos de validez física.
- Política de huecos en cuatro niveles con procedencia explícita.
- Corrección de sesgo entre estaciones antes de sustituir.

Detalle en [04 — Datos climáticos](04-datos-climaticos.md).

### `sim/src/subsim/topology.py` — 794 líneas

Red georreferenciada y verdad de campo.

- Activos alineados uno a uno con los esquemas del contrato REST.
- Construcción determinista con semilla derivada por identificador.
- Carga repartida log-normal (el consumo eléctrico es asimétrico a la derecha),
  servicios dispersos con distribución areal uniforme.
- `GroundTruth` con inyecciones de robo, sobrecarga y degradación de enlace.
- `Network.validate()` con integridad referencial.

### `sim/src/subsim/protocols/gwh0079.py` — 654 líneas

Codec de la especificación CFE GWH00-79. Sin estado, sin E/S.

- Tramas de 12 bytes (uplink) y 8 (downlink).
- `CheckSum8` complemento a 2, validado contra el vector oficial.
- Tablas 4 y 5 (división y tecnología) como enumeraciones.
- Constructores y decodificadores de los Estados 1, 2, 3 y 4.
- Estados no verificados devuelven bytes crudos con `verified: false`.

Detalle en [05 — Protocolo GWH00-79](05-protocolo-gwh0079.md).

### `sim/src/subsim/protocols/gwh0079_fleet.py` — 751 líneas

Comportamiento de la flota. Lógica pura, sin sockets.

- `Card`: acumuladores de energía con arrastre de fracción, planificación con
  vencimiento explícito, composición de ráfaga, respuesta a downlink.
- `LinkModel`: enlace celular con ventanas temporales de degradación,
  distinción entre cobertura y manipulación.
- `LinkHealth`: ventana deslizante de 24 h, diagnóstico heurístico.
- `Fleet`: orquestación y salud observada.

Separar la lógica del transporte permite probar cadencia, acumuladores,
degradación y downlink sin abrir un socket.

### `sim/src/subsim/protocols/gwh0079_server.py` — 472 líneas

Transporte TCP con `asyncio`.

- Modo `raw`: bytes puros, longitud fija, sin delimitador.
- Modo `operator`: líneas JSON imitando el envolvente del operador celular,
  con RSSI y latencia.
- `SimClock` con aceleración configurable, sin consultar el reloj de pared.
- Difusión a múltiples clientes con desconexión de clientes lentos.
- `SyntheticReadingSource`: fuente de lecturas provisional hasta que exista el
  simulador de planta.

### `gateway/src/gwgateway/translate.py` — 543 líneas

Traducción pura al contrato.

- `TopicBuilder`: tópicos que usan los mismos identificadores que la API REST.
- `BurstCoalescer`: fusión de ráfagas con cierre por instante, plazo y tope.
- `Translator`: mapeo de campos, envolvente, ciclo de vida.

### `gateway/src/gwgateway/runner.py` — 337 líneas

Transporte MQTT.

- `decode_envelope`: decodifica el hexadecimal y enriquece, sin descartar
  tramas corruptas.
- `MqttFanout`: un cliente por subestación con testamento propio, enrutado por
  tópico.
- `Gateway`: bucle TCP → traducción → publicación, con vaciado al apagar.

## Flujo de un dato

Seguimiento de una medición desde la física hasta el navegador:

```
1. climate.RedmetProvider           temperatura ambiente de MGH a las 14:00
2. [pendiente] loads + thermal      carga del servicio y estado del trafo
3. ReadingSource.read()             MeterReading con V, I, P y deltas de energía
4. Card.accumulate()                suma al acumulador, arrastra la fracción
5. Card.burst()                     3 tramas: Estados 2, 3 y 4
6. LinkModel.transmit()             ¿llega? ¿con qué RSSI? ¿corrupta?
7. Fleet.step()                     Emission con marca de tiempo programada
8. Gwh0079Server._broadcast()       línea JSON por TCP a los clientes
9. decode_envelope()                hexadecimal → UplinkFrame → decoded
10. BurstCoalescer.offer()          fusiona las 3 en un ServiceSample
11. Translator._service_message()   añade envolvente, calcula quality
12. MqttFanout.publish()            al cliente MQTT de su subestación
13. Mosquitto :9001                 WebSocket
14. Visualizador                    render
```

En los pasos 6 y 10 el dato puede perderse o degradarse. En ninguno se rellena
con cero.

## Despliegue

```bash
docker compose up
```

| Servicio | Imagen | Puertos | Depende de |
|---|---|---|---|
| `broker` | `eclipse-mosquitto:2` | 1883, 9001 | — |
| `simulator` | `deploy/Dockerfile.sim` | 20079 | — |
| `gateway` | `deploy/Dockerfile.gateway` | — | broker sano, simulador arrancado |

**El visualizador se conecta al 9001.** Un navegador no puede abrir sockets TCP
crudos, así que MQTT sobre WebSocket es la única vía.

Los `.xls` de REDMET se montan como volumen de solo lectura: son datos, no
código, y cambiar de año no debe requerir reconstruir la imagen.

### Variables de entorno

| Variable | Por defecto | Efecto |
|---|---|---|
| `SIM_TIME_FACTOR` | `900` | Aceleración temporal. 900 = 15 min simulados por segundo real. `1` = tiempo real. |
| `SIM_START` | `2025-01-01T00:00:00-06:00` | Instante inicial del reloj simulado. |
| `SIM_MODE` | `operator` | `raw` o `operator`. El gateway requiere `operator`. |
| `BROKER_HOST` / `BROKER_PORT` | `broker` / `1883` | Destino MQTT del gateway. |
| `SOURCE_HOST` / `SOURCE_PORT` | `simulator` / `20079` | Origen GWH00-79 del gateway. |

### Nota de seguridad

`deploy/mosquitto.conf` permite conexiones anónimas. Es apropiado para una pila
de simulación en red aislada, **no** para nada expuesto. Antes de cualquier
despliegue real hacen falta TLS y listas de control de acceso por publicador: el
gateway solo debe poder escribir bajo su división, y el visualizador solo leer.
La plantilla está comentada al final del archivo.

## Ejecución de pruebas

```bash
cd sim     && PYTHONPATH=src            python3 -m pytest tests/ -q   # 125
cd gateway && PYTHONPATH=src:../sim/src python3 -m pytest tests/ -q   #  29
```

Dependencias: `pytest`, `pytest-asyncio`, `xlrd` (REDMET), `aiomqtt`, `amqtt`
(broker en Python puro para las pruebas de integración, evita depender de
Docker).
