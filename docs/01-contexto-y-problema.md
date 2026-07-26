# 01 — Contexto y problema

## Punto de partida

El encargo original era simular una subestación eléctrica que emitiera datos
"como si el sistema SCADA fuese real", con histórico y tiempo real, para dos
comprobaciones: la ingesta a un visualizador web con georreferenciación 3D, y la
generación de datos con calidad suficiente para entrenar modelos physics-informed
de mantenimiento.

El cliente objetivo es **CFE (Comisión Federal de Electricidad), México**.

Se pidió explícitamente explorar la especificación **CFE GWH00-79**, descrita
inicialmente como "protocolo de comandos para baja tensión", con preferencia por
DNP3 nativo si resultaba viable.

## Primera corrección: qué es realmente GWH00-79

La especificación se obtuvo del portal LAPEM de CFE y resultó ser algo distinto
de lo asumido.

**GWH00-79 no es un protocolo de subestación.** Es la especificación de la
*Tarjeta de Escalamiento para Medidores de Energía Eléctrica con Puerto de
Escalamiento*: una tarjeta IoT celular (CAT-M / NB-IoT) que se inserta en el
puerto de 12 pines del medidor y reporta a **SiNaMed**, el Sistema Nacional de
Medición de CFE.

Estructura real, según el texto de la especificación:

- **Uplink** (tarjeta → SiNaMed): tramas de **12 bytes**, con 14 tipos de estado.
- **Downlink** (SiNaMed → tarjeta): tramas de **8 bytes**, sin checksum.
- Puntos de medición heredados de GWH00-34: energía activa y reactiva, tensión,
  corriente y potencia por fase, frecuencia, demanda, y corte/reconexión remota.
- Transporte real encapsulado en JSON de la plataforma del operador celular.

### Por qué esto es buena noticia y no un problema

GWH00-79 vive en **baja tensión**, del lado del cliente. DNP3 (IEEE 1815) vive
en **media y alta tensión**, del RTU al centro de control. Son mundos distintos.

Pero el **transformador de distribución es exactamente la frontera entre ambos**.
Y ahí es donde está el producto: un sistema que lee ambos lados de esa frontera
puede cerrar un balance que ninguno de los dos cierra por separado.

```
   115 kV ─── SE ─── 23 kV ──── TRANSFORMADOR ──── 220/127 V ─── servicios
              │                       │                              │
           DNP3 / RTU          ← frontera →                   GWH00-79 / SiNaMed
           media tensión                                       baja tensión
```

## El problema principal para CFE

De los candidatos evaluados, el elegido es el **balance energético y la salud
térmica por transformador de distribución**. Dos razones convergentes, ambas con
presupuesto vivo.

### Pérdidas de distribución

CFE reporta a inversionistas que en el segundo trimestre de 2025 alcanzó el
nivel más bajo de pérdidas en 23 años, atribuyéndolo explícitamente a
"instalación de monitores inteligentes y analógicos para pérdidas no técnicas".
Es la línea presupuestal activa, y es exactamente para lo que existen las
tarjetas GWH00-79.

El problema operativo: **CFE mide pérdidas por división**. Un agregado a esa
escala es un indicador contable, no una orden de trabajo. Con medición por
servicio más un punto en el transformador, la pérdida se localiza por activo.

### Falla térmica de transformadores

El reemplazo de transformadores es hoy reactivo. La misma suma de perfiles de
carga que cierra el balance da la carga real del transformador, y de ahí —vía
IEEE C57.91— la temperatura de punto caliente y la pérdida de vida del
aislamiento.

**Un solo pipeline de datos, dos salidas** que interesan a direcciones distintas
de CFE.

## Segunda corrección: qué degrada realmente los transformadores aquí

La propuesta inicial citó saturación de red por olas de calor como driver de
falla. El análisis de los datos climáticos reales lo desmintió para esta
geografía.

Sobre las 18 estaciones REDMET con cobertura útil en 2025:

```
Máximo absoluto de toda la ZMVM ............ 32.8 °C   (estación VIF)
Estación más cálida, horas sobre 30 °C ..... 68 de 8 760   (0.8%)
Ambiente nominal de IEEE C57.91 ............ 30 °C
```

A 2 240 m, la cuenca de México está casi siempre por debajo del ambiente
nominal. Un transformador a carga nominal aquí corre **más frío** que su punto
de diseño.

**El driver real es la sobrecarga.** El incremento de punto caliente sobre el
ambiente escala con carga², vía pérdidas I²R. Lo que envejece aislamiento en el
Valle de México es sobrecarga sostenida y desbalance de fases.

La saturación por calor es real, pero es un fenómeno de **Monterrey, Baja
California y Golfo Norte**, donde se llega a 45 °C. Ahí la penetración de aire
acondicionado además amplifica la demanda coincidente con el pico térmico; en el
Valle de México esa penetración es baja precisamente porque no hace ese calor.

### Por qué el reencuadre fortalece el proyecto

Porque la sobrecarga y el robo están físicamente acoplados, y el ambiente no lo
estaba.

La carga no medida calienta el transformador exactamente igual que la facturada,
pero no aparece en ninguna trama GWH00-79. Eso produce una asimetría explotable:

| Fuente | Qué observa |
|---|---|
| Modelo térmico alimentado con aceite **medido** | carga **total** |
| Suma de tramas GWH00-79 | carga **facturada** |
| Discrepancia | **carga no medida** |

Un detector de robo construido así **no depende de que la medición sea honesta**,
porque su evidencia primaria es termodinámica. Un balance energético puro sí
depende: si el medidor está intervenido, el balance miente.

Esto también reordena el argumento de inversión en sensores. Los transformadores
con termopar dejan de ser solo verdad de campo para ajustar el modelo y pasan a
ser **anclas de auditoría física**: se instrumenta una muestra, se ajusta el
modelo contra ella, y el modelo estima en el resto de la flota.

## Análisis de sensores

Rangos de orden de magnitud, en USD por punto. Requieren cotización en firme
antes de comprometerse.

| Sensor | Señal | Costo aprox. | Instalación | Valor para el modelo | Fase |
|---|---|---|---|---|---|
| Tarjeta GWH00-79 | V, I, P, E por fase | 30–80 | Trivial, sin libranza | Alto — es el input de carga | 1 |
| Sensor de temperatura ambiente | °C, HR | 10–30 | Trivial | Alto — forcing del modelo térmico | 1 |
| Heartbeat / RSSI | Viene en el transporte | 0 | Ninguna | Medio — detección de anomalía | 1 |
| CT sujetable en BT del trafo | I agregada | 80–250 | Baja, requiere maniobra | Muy alto — cierra el balance | 1–2 |
| Termopar de aceite superior | °C | 150–400 | Media-alta, requiere libranza | Muy alto — ancla de auditoría | 2, muestra |
| Nivel y presión de aceite | cm, kPa | 200–500 | Media-alta | Medio | 3 |
| Acelerómetro | mm/s | 300–900 | Media | Medio-bajo en distribución | 3 |
| DGA en línea | ppm gases | 8 000–25 000 | Alta | Muy alto, pero solo en potencia | Descartado |
| Descargas parciales | pC | 5 000–20 000 | Alta | Alto, solo alta tensión | Descartado |

**El 80% del valor está en las tres primeras filas, que no requieren libranza.**
El termopar solo se instala en una muestra de 20–30 transformadores; ésos son la
verdad de campo. Ése es literalmente el argumento comercial del modelado
physics-informed: se paga instrumentación en 30 activos y se obtiene estimación
en 30 000.

## Referencias

- [CFE GWH00-79 — Tarjeta de Escalamiento (LAPEM)](https://lapem.cfe.gob.mx/normas/pdfs/n/GWH00-79.pdf)
- [CFE GWH00-34 — Medidores electrónicos monofásicos y bifásicos](https://lapem.cfe.gob.mx/normas/pdfs/f/GWH00-34.pdf)
- [CFE — Llamada con Inversionistas 3T 2025](https://www.cfe.gob.mx/finanzas/financial-economic-information/Quarterly%20Investor%20Presentations%20Doc/2025/Llamada%20con%20Inversionistas%203T%202025_VF.pdf)
- [CFE — Programa de Ampliación y Modernización de Redes de Distribución 2025-2039](https://www.cfe.gob.mx/distribucion/cumplimiento/Documents/Programa%20de%20Ampliaci%C3%B3n%20y%20Modernizaci%C3%B3n%20de%20las%20Redes%20Generales%20de%20Distribuci%C3%B3n%202025-2039.pdf)
- [REDMET — Red de Meteorología y Radiación Solar, Datos Abiertos CDMX](https://datos.cdmx.gob.mx/dataset/redmet)
- IEEE C57.91 — *Guide for Loading Mineral-Oil-Immersed Transformers*
- IEEE 1815 — *Distributed Network Protocol (DNP3)*
