# Datos climáticos REDMET

## Origen

**Red de Meteorología y Radiación Solar (REDMET)**, subsistema del Sistema de
Monitoreo Atmosférico de la Ciudad de México (SIMAT), Secretaría del Medio
Ambiente del Gobierno de la Ciudad de México.

- Portal: <https://datos.cdmx.gob.mx/dataset/redmet>
- Sitio del SIMAT: <https://www.aire.cdmx.gob.mx/>

Datos abiertos, redistribuidos con atribución.

## Por qué están versionados

Los archivos están en git aunque sean binarios de 9.4 MB. La razón es
reproducibilidad.

Toda la documentación del proyecto cita cifras concretas derivadas de estos
archivos: máximo anual de 32.8 °C en la ZMVM, sesgo de −2.18 K entre CUT y MGH,
99.65% de muestras medidas. Si los datos fueran una descarga manual, alguien
bajaría otro año, las cifras dejarían de coincidir con lo que produce el código,
y **nadie lo notaría** — las series seguirían viéndose plausibles.

Versionar la entrada exacta es lo que hace que un resultado sea verificable
años después.

## Contenido

| Archivo | Periodo | Muestras | Cobertura estación primaria |
|---|---|---|---|
| `2025TMP.xls` `2025RH.xls` `2025WSP.xls` `2025WDR.xls` | 2025-01-01 → 2025-12-31 | 8 760 h | MGH 99.6% |
| `2026TMP.xls` `2026RH.xls` `2026WSP.xls` `2026WDR.xls` | 2026-01-01 → 2026-02-28 | 1 416 h | MGH 100% |

Parámetros: `TMP` temperatura, `RH` humedad relativa, `WSP` velocidad de viento,
`WDR` dirección de viento.

## Formato

`.xls` OLE2 heredado, una hoja por archivo:

```
FECHA   HORA   ACO   AJM   AJU   BJU  ...      2 + 28 columnas
46023   1      8.1   9.7   -99   14.0 ...
```

Cuatro trampas, todas cubiertas por pruebas:

- `FECHA` es serial de Excel con época **1899-12-30**.
- `HORA` va de **1 a 24** y etiqueta el intervalo que *termina* en esa hora.
- `-99` es centinela de faltante, **nunca** un valor.
- Zona horaria UTC−6 **fija** (México no aplica horario de verano desde 2022).

Detalle completo en [`docs/04-datos-climaticos.md`](../../docs/04-datos-climaticos.md).

## Cómo actualizar

1. Descargar los cuatro `.xls` del año deseado del portal de datos abiertos.
2. Colocarlos aquí con el nombre `{año}{PARÁMETRO}.xls`.
3. Instanciar `RedmetProvider(directorio, año)`.

No hace falta tocar código.

**Si actualizas los datos, revisa las cifras citadas en `docs/`.** Varias
afirmaciones del dossier son numéricas y derivan directamente de estos archivos.

## Estaciones utilizables

De las 28 columnas, solo seis tienen los cuatro parámetros por encima del 95%
en 2025: `UAX`, `MER`, `CUT`, `MGH`, `AJM`, `PED`.

De ellas, únicamente **MGH** (Miguel Hidalgo) y **CUT** (Cuautitlán) están en la
mitad norte de la ZMVM, que es la División CFE Valle de México Norte.

Varias estaciones del norte que uno esperaría útiles están vacías: `TLA`, `XAL`,
`SFE` y `HGM` reportan 0% en los cuatro parámetros.
