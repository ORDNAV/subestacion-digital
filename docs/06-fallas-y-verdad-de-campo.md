# 06 — Modos de falla y verdad de campo

## Principio rector

Las inyecciones de falla son las **etiquetas** del problema de aprendizaje. Se
serializan a `ground_truth.json`, **nunca** al flujo de telemetría.

Si la fracción de carga no medida viajara en el mismo payload que consume el
modelo, el entrenamiento sería una tautología y las métricas de validación no
significarían nada.

> **El simulador debe poder mentirle al modelo tan bien como le mentiría la
> realidad.**

## Orden de implementación

El primer modo de falla implementado **no es ninguno de los cuatro candidatos
clásicos** (transformador, interruptor, OLTC, calidad de energía). Es el
**enlace de comunicación**.

Razones, en orden de peso:

1. Un medidor que deja de reportar es ambiguo entre falla de cobertura y fraude,
   y **CFE no puede distinguirlos hoy**. Resolver esa ambigüedad ya es un
   entregable vendible por sí solo.
2. Es trivial de simular y no requiere el modelo físico de planta.
3. Ejercita el pipeline completo de extremo a extremo, lo que valida la
   arquitectura antes de invertir en física.

## Catálogo de inyecciones

### Robo — carga no medida

```python
TheftInjection(transformer_id, unmetered_kw, start_hour, end_hour, pattern)
```

Carga conectada aguas abajo de un transformador que **calienta exactamente
igual que la facturada pero no aparece en ninguna trama GWH00-79**. Esa
asimetría es la señal que el modelo debe aprender a detectar.

| Activo | Magnitud | Desde | Patrón | Propósito |
|---|---|---|---|---|
| TR-VMN-0142-03 | 14.0 kW | h0 | constante | Caso fácil, sobre un activo ya sobrecargado |
| TR-VMN-0287-03 | 8.0 kW | h2160 | nocturno | Caso difícil |

El patrón nocturno es deliberadamente más difícil: coincide con el valle de
carga, donde el margen térmico es mayor y el residual se disimula mejor dentro
del ruido de medición.

### Sobrecarga

```python
OverloadInjection(transformer_id, load_multiplier, start_hour, end_hour)
```

| Activo | Factor | Ventana | Propósito |
|---|---|---|---|
| TR-VMN-0142-03 | ×1.22 | h2880–h5040 | Sobrecarga **con** robo asociado |
| TR-VMN-0287-01 | ×1.15 | h4320–h6480 | **Control negativo**: sobrecarga sin robo |

Además, TR-VMN-0142-03 está dimensionado deliberadamente justo: utilización de
carga conectada sobre capacidad nominal de **1.08**, es decir por encima de
placa incluso sin la inyección.

### Degradación de enlace

```python
LinkDegradation(service_id, frame_loss_prob, mean_rssi_dbm,
                start_hour, end_hour, tamper_signature)
```

| Servicio | Pérdida | RSSI | Desde | Firma |
|---|---|---|---|---|
| SRV-VMN-0287-03-07 | 35% | −113 dBm | h1440 | Cobertura mala genuina |
| SRV-VMN-0142-03-04 | 85% | −71 dBm | h3600 | **Manipulación** |

## Separabilidad: el diseño del problema

Un escenario de detección sirve solo si los casos son **distinguibles por
construcción**. Dos pares de casos están diseñados para eso.

### Sobrecarga con robo frente a sobrecarga sin robo

Sin el control negativo (TR-VMN-0287-01), un detector que simplemente marque
todo lo que esté caliente **obtendría puntuación perfecta sin haber aprendido a
distinguir nada**. El control negativo es lo que hace que la métrica signifique
algo.

Hay una prueba automatizada que verifica que exista:
`test_existe_control_negativo_sobrecarga_sin_robo`.

### Cobertura mala frente a manipulación

Ambas producen el mismo síntoma superficial —el dato no llega— pero difieren en
una variable de otra capa:

| | Cobertura | Manipulación |
|---|---|---|
| RSSI (transporte) | Pobre, ≤ −105 dBm | **Sano**, > −105 dBm |
| Pérdida de trama (aplicación) | Alta | Alta |
| Errores de checksum | Ninguno | **Presentes** |
| Diagnóstico | `coverage` | `tamper_suspected` |

La firma discriminante es la **discrepancia entre capas**: transporte con señal
sana y aplicación sin dato. Por eso el RSSI vive fuera de la trama; si viviera
dentro, esa discrepancia sería inexpresable. Ver
[ADR-018](02-decisiones-de-diseno.md#adr-018).

Comportamiento medido en el simulador:

```
h36     ambos servicios         sanos, 0.3% de pérdida        → unknown
h1476   SRV-VMN-0287-03-07      rssi −109.6, pérdida 32.9%    → coverage
h3636   SRV-VMN-0142-03-04      rssi  −70.9, pérdida 83.6%    → tamper_suspected
```

## Las tramas corruptas son evidencia

Una tarjeta intervenida **emite basura antes que callar del todo**. El modelo de
enlace refleja eso: la firma de manipulación produce corrupción además de
silencio, con probabilidad condicionada del 12%.

Esas tramas se entregan, no se descartan. Llegan, fallan el checksum y quedan
registradas en el canal crudo. Filtrarlas en el gateway borraría el rastro antes
de que nadie lo viera.

La corrupción altera un byte **de datos**, no el checksum, para que el error sea
detectable — que es justo lo que hay que demostrar.

## El evento detectable es la transición

Todas las inyecciones tienen ventana temporal (`start_hour`, `end_hour`). Fuera
de ella el activo se comporta de forma nominal.

Esto no es cosmético. **El evento detectable no es el estado degradado en sí, es
el cambio desde el estado sano.** Un enlace que estuvo malo desde el instante
cero no ofrece nada que detectar: no hay línea base contra la cual comparar.

Este punto se implementó mal en la primera versión y se corrigió. Ver
[E-03](02-decisiones-de-diseno.md#e-03).

## Diagnóstico: heurística, no conclusión

El campo `diagnosis_hint` del canal de salud tiene cuatro valores posibles, y
`tamper_suspected` está documentado explícitamente como **heurística que
requiere confirmación humana**.

Razones para insistir en ello:

- La discrepancia entre capas también la produce una tarjeta simplemente
  averiada.
- Acusar a un usuario con base en una heurística de dos variables sería
  indefendible legalmente.
- El indicador señala **a quién visitar**, no a quién sancionar.

El mismo principio aplica al residual del balance energético, que siempre viaja
con un campo `confidence`. Ver
[ADR-013](02-decisiones-de-diseno.md#adr-013).

## Integridad referencial

Una inyección que apunte a un identificador mal escrito **no falla**: simplemente
no ocurre. El escenario se queda sin el modo de falla que uno cree haber puesto,
y todo lo que se mida después es ruido.

`Network.validate()` lo rechaza en construcción, con pruebas que lo verifican:

```python
with pytest.raises(ValueError, match="transformador inexistente"):
    build_network(ground_truth=GroundTruth(
        theft=(TheftInjection("TR-NO-EXISTE", 10.0, 0),)))
```

También valida que los números de medidor sean únicos y ocupen exactamente 6
bytes ASCII, porque de lo contrario no caben en la trama de Estado 1.

## Modos de falla pendientes

Ninguno descartado; el sistema es modular y se añaden por caso.

| Modo | Requiere | Prioridad |
|---|---|---|
| Térmico de transformador (C57.91) | Modelo de planta | **Siguiente** |
| Desbalance de fases | Flujo de carga | Alta |
| Calidad de energía (armónicos, huecos) | Canal a kHz, aparte de DNP3 | Media |
| Interruptor: SF6, erosión de contactos | Instrumentación cara, con libranza | Baja en distribución |
| OLTC y bushings | Instrumentación cara | Baja en distribución |
| DGA en línea | 8 000–25 000 USD por activo | Solo transformadores de potencia |
