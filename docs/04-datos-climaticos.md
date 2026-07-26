# 04 — Datos climáticos

## Fuente

**REDMET** — Red de Meteorología y Radiación Solar del SIMAT (Sistema de
Monitoreo Atmosférico de la Ciudad de México). Mide temperatura, humedad
relativa, velocidad y dirección de viento cada minuto en estaciones distribuidas
por la Zona Metropolitana del Valle de México, y publica archivos anuales
horarios por parámetro.

<https://datos.cdmx.gob.mx/dataset/redmet>

Archivos en uso, en `data/climate/`:

```
2025TMP.xls  2025RH.xls  2025WSP.xls  2025WDR.xls    año completo, 8 760 h
2026TMP.xls  2026RH.xls  2026WSP.xls  2026WDR.xls    ene–feb, 1 416 h
```

El portal **solo publica archivos anuales completos**; no hay selector de
temporada. Por eso se trabaja con el año entero y se rebana en código.

## Formato

Un `.xls` OLE2 heredado por parámetro y año, con una sola hoja:

```
FECHA   HORA   ACO   AJM   AJU   BJU  ...        2 + 28 columnas
46023   1      8.1   9.7   -99   14.0 ...
46023   2      6.8   8.6   -99   13.3 ...
```

Cuatro trampas del formato, todas con prueba automatizada:

| Detalle | Trampa |
|---|---|
| `FECHA` | Serial de Excel, época **1899-12-30** (no 1900-01-01). |
| `HORA` | Va de **1 a 24** y etiqueta el intervalo que *termina* en esa hora. La marca de tiempo es `h−1`. |
| `-99` | Centinela de faltante. **Nunca** es una temperatura válida. |
| Zona horaria | UTC−6 **fijo**. México suprimió el horario de verano en 2022, así que no hay saltos de DST. |

La trampa de `HORA` es la más peligrosa: confundirla desplaza toda la serie una
hora. Con constantes de tiempo térmicas del orden de horas, eso produce un sesgo
sistemático en el ajuste del modelo que no se ve en ninguna gráfica. Hay una
prueba que verifica que el mínimo diurno caiga de madrugada y el máximo por la
tarde, precisamente para atrapar ese desplazamiento.

Además del centinela se aplican **rangos de validez física** por parámetro
(temperatura −15…50 °C, humedad 0…100%, viento 0…40 m/s, dirección 0…360°). Eso
protege contra fallas de sensor que no usan el centinela.

## Selección de estaciones

De las 28 columnas del archivo 2025, solo **seis tienen los cuatro parámetros
por encima del 95%**:

```
EST       TMP     RH    WSP    WDR
UAX     100.0  100.0  100.0  100.0
MER      99.8   99.8   99.8   99.8
CUT      99.7   99.7   99.7   99.7
MGH      99.6   99.6   99.7   99.7
AJM      99.5   99.5   99.9   99.9
PED      99.2   99.2   99.1   99.2
```

Varias estaciones que uno esperaría útiles en el norte están **completamente
vacías**: TLA (Tlalnepantla), XAL (Xalostoc), SFE y HGM reportan 0% en los
cuatro parámetros. GAM apenas 81.7% en 2025 y 1.7% en 2026.

De las seis completas, solo **MGH y CUT** están en la mitad norte de la ZMVM,
que es la División Valle de México Norte.

### Asignación

| Subestación | Estación | Ubicación | Justificación |
|---|---|---|---|
| SE-VMN-01 Azcapotzalco | **MGH** | Miguel Hidalgo | Colinda directamente con Azcapotzalco. Mejor cobertura del conjunto. |
| SE-VMN-02 Cuautitlán | **CUT** | Cuautitlán | Estación de alta calidad más cálida (32.3 °C máx) y con el mayor rango diurno. |

Cadena de respaldo: MGH → CUT → MER.

## Política de huecos

Ningún valor rellenado se presenta como medición. Cada muestra lleva su
procedencia, que se propaga hasta el campo `quality` del contrato MQTT.

| Nivel | Cuándo | `quality` |
|---|---|---|
| `MEASURED` | Dato de la estación primaria | `good` |
| `INTERPOLATED` | Hueco de ≤3 h, interpolación lineal entre vecinos | `uncertain` |
| `SUBSTITUTED` | Hueco largo, estación de respaldo con corrección de sesgo | `uncertain` |
| `MISSING` | No resuelto — se propaga como `None`, **nunca como cero** | `bad` |

Dos reglas del interpolador que merecen mención:

**No extrapola.** Si falta un vecino de cualquiera de los dos lados, devuelve
`None` en lugar de estimar. Extrapolar en el borde de un hueco largo es cómo se
fabrican tendencias que no existen.

**La dirección de viento nunca se interpola.** Promediar 350° y 10° da 180°, que
es exactamente el sentido contrario. Es una magnitud circular y tratarla como
escalar produce basura silenciosa.

## Corrección de sesgo entre estaciones

Antes de sustituir por una estación de respaldo se corrige su sesgo, calculado
sobre las horas en que ambas reportan:

```
Sesgo respecto a MGH        2025        2026
CUT                       −2.18 K     −3.41 K
MER                       +0.18 K     −0.32 K
```

CUT corre sistemáticamente más frío. **No es ruido:** Cuautitlán es un sitio
periurbano abierto con enfriamiento radiativo nocturno mucho más fuerte. En
enero–febrero de 2026 llegó a −2.6 °C mientras MGH no bajó de 5.3 °C, con un
rango diurno de 17.9 K frente a 11.5 K.

Sustituir sin corregir metería un escalón de varios kelvin en la serie, y el
ajuste del modelo térmico lo absorbería **como si fuera física**. Es el tipo de
error que no se detecta mirando gráficas: la serie se ve continua, el modelo
converge, y los parámetros quedan mal.

## Resultado de la carga

Año 2025 completo, estación MGH con cadena de respaldo:

```
Cobertura   2025-01-01T00:00−06:00 → 2026-01-01T00:00−06:00
Muestras    8 760      (cero huecos de índice)
Procedencia 99.65% medidas · 0.31% interpoladas · 0.05% sustituidas
```

Año 2026 parcial, misma estación: 1 416 muestras, **100% medidas**, cero
interpolación.

## Hallazgo: el ambiente no degrada transformadores aquí

Máximo anual y horas sobre umbral, todas las estaciones con más de 50% de
cobertura en 2025:

```
EST       cob%      max     h>30     h>32
VIF      89.5%     32.8       68        9
CHO      59.7%     32.4       41        1
CUT      99.7%     32.3       59        4
UAX     100.0%     31.8       16        0
MER      99.8%     31.5       13        0
MGH      99.6%     30.6        5        0
PED      99.2%     30.2        1        0
```

**Máximo absoluto de toda la ZMVM en 2025: 32.8 °C.** La estación más cálida
acumuló 68 horas sobre 30 °C de 8 760, un 0.8%.

Distribución mensual en MGH:

```
MES     min  media    max   h>30   h>25
 1      8.9   16.3   25.3      0      3
 2     11.2   17.5   26.5      0     15
 3     11.5   20.1   28.4      0    128
 4     10.5   20.6   29.5      0    154
 5     12.6   21.1   30.6      5    152    ← mes más cálido
 6     13.7   18.3   28.8      0     34
 7     12.4   18.4   27.1      0     40
 8     13.0   18.7   26.6      0     37
 9     14.5   18.9   27.0      0     23
10     11.1   17.9   25.9      0      8
11      7.8   16.5   25.2      0      5
12      7.6   15.8   24.2      0      0
```

Marzo–mayo es la temporada cálida, como se esperaba, con p90 = 26.8 °C y
p99 = 29.3 °C. Pero el ambiente **nunca supera de forma significativa** los
30 °C nominales de IEEE C57.91.

### Implicación

A 2 240 m, la cuenca de México está casi siempre por debajo del ambiente
nominal. Un transformador a carga nominal aquí corre **más frío** que su punto
de diseño térmico.

Por tanto **el driver de degradación es la sobrecarga, no el clima**. Ver
[ADR-008](02-decisiones-de-diseno.md#adr-008) y
[01 — Contexto y problema](01-contexto-y-problema.md).

Esto no invalida el modelo térmico: IEEE C57.91 funciona a cualquier ambiente.
Lo que cambia es qué variable hay que excitar en el escenario para que haya
señal en la variable objetivo.

## Nota de identificabilidad

CUT tiene un rango diurno casi el doble que MGH. Eso importa más de lo que
parece: desde la perspectiva de identificación de sistemas, **más excitación
térmica significa mejor identificabilidad de los parámetros de la ecuación
diferencial**. Un forcing con oscilación amplia excita las dinámicas del modelo
en más frecuencias que uno plano.

Es una razón adicional —independiente del contraste climático— para haber
incluido la zona de Cuautitlán en el escenario.

## Cómo actualizar los datos

1. Descargar los cuatro `.xls` del año deseado desde el portal de datos abiertos.
2. Colocarlos en `data/climate/` con el nombre `{año}{PARÁMETRO}.xls`.
3. Instanciar `RedmetProvider(directorio, año)`.

No hace falta tocar código. Las pruebas se saltan automáticamente si los
archivos no están presentes, de modo que el repositorio sigue siendo clonable y
comprobable sin los datos.
