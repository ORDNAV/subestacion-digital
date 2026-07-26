# 09 — Pendientes, riesgos y hoja de ruta

## Estado en una línea

**El transporte está resuelto y probado. La física no existe todavía.**

Todo lo construido hasta ahora mueve datos correctamente y con fidelidad de
protocolo. Lo que falta es que esos datos provengan de un modelo físico en lugar
de un generador de perfiles plausibles.

---

## Bloque 1 — Física de planta

Es la ruta crítica. Sin ella no hay physics-informed machine learning, solo un
simulador de tráfico.

### 1.1 Modelo de carga acoplado

**Qué falta.** La fuente actual (`SyntheticReadingSource`) usa perfiles diarios
fijos por clase de carga con ruido gaussiano. Está marcada como provisional en
el código.

**Qué necesita.**

- Acoplamiento con temperatura ambiente de REDMET. En el Valle de México la
  sensibilidad térmica de la demanda residencial es baja —poca penetración de
  aire acondicionado— pero no nula, y la comercial sí responde.
- Estacionalidad anual y efecto de día de la semana y días festivos.
- Coincidencia entre servicios: los picos no son independientes, y esa
  correlación es la que determina la carga agregada del transformador. Tratarlos
  como independientes subestimaría el pico agregado por el factor de diversidad.
- Aplicación de las inyecciones de sobrecarga y robo del `GroundTruth`, que hoy
  están definidas pero no se ejecutan sobre la carga.

**Riesgo.** Un modelo de carga demasiado regular haría el problema de detección
artificialmente fácil. La variabilidad real es lo que da dificultad al residual.

### 1.2 Modelo térmico IEEE C57.91

**Qué falta.** Todo. `top_oil_source` y `hotspot_c` están en el contrato pero
nadie los produce.

**Qué necesita.**

- Ecuación diferencial de aceite superior con constante de tiempo del activo.
- Incremento de punto caliente sobre el aceite, dependiente de carga².
- Factor de aceleración de envejecimiento por Arrhenius y pérdida de vida
  acumulada.
- Parámetros de placa por capacidad: pérdidas de vacío y con carga ya están
  parametrizadas en `nameplate_losses()`, marcadas como representativas y
  pendientes de sustituir por datos de fabricante.

**Validación obligatoria.** Reproducir el ejemplo numérico del propio estándar
C57.91. Sin eso el modelo no es defendible ante nadie.

**Nota de contexto.** Recordar el hallazgo climático: en el Valle de México el
ambiente casi nunca supera los 30 °C nominales, así que la señal de degradación
vendrá de la sobrecarga inyectada, no del clima. Ver
[ADR-008](02-decisiones-de-diseno.md#adr-008).

### 1.3 Flujo de carga radial

**Qué falta.** Cálculo de caída de tensión y pérdidas técnicas I²R a lo largo
del alimentador.

**Por qué importa.** Las pérdidas técnicas son el término que hay que restar
para aislar el residual no técnico. Sin ellas, el balance energético confunde
pérdida física con robo.

**Alcance sugerido.** Barrido hacia atrás y hacia adelante sobre topología
radial. No hace falta más: la red es radial por construcción y no hay
generación distribuida en el escenario.

---

## Bloque 2 — Balance energético

**Qué falta.** El contrato define `/v1/analytics/energy-balance` completo; el
cálculo no está implementado.

**Qué necesita.**

- Alineación temporal entre la energía entregada en media tensión y la suma de
  las lecturas de baja tensión. **Éste es el punto delicado**: las tarjetas no
  reportan sincronizadas, así que hay que integrar sobre ventanas y no comparar
  instantes.
- Descomposición en pérdida técnica estimada y residual no explicado.
- Cálculo de `confidence` a partir de medidores fuera de línea, cobertura
  parcial del intervalo y desfase de sincronización.

**Verificación crítica.** Con robo cero inyectado, el balance debe cerrar dentro
de tolerancia. Si no cierra sin robo, cualquier residual medido con robo es
ruido del modelo, no señal.

---

## Bloque 3 — Outstation DNP3

**Qué falta.** El lado de media tensión completo.

**Qué necesita.**

- Outstation IEEE 1815 en el puerto 20000, con mapa de puntos: Binary Input
  (estado de interruptor), Analog Input (V, I, P, Q, frecuencia, posición de
  tap), Counter (energía).
- Clases 0/1/2/3 con sondeo y respuestas no solicitadas.
- Marcas de tiempo absolutas con CTO.

**Riesgo técnico identificado.** `dnp3-python` (binding de VOLTTRON sobre
opendnp3) está en versión `0.3.0b2`, marcado como *work in progress* y solo
Linux. **No lo pondría en ruta crítica sin plan B.**

Alternativas por orden de preferencia:

1. Contenedor Debian con opendnp3 compilado más `dnp3-python`.
2. Implementación propia del subconjunto de tramas necesario. El formato DNP3
   sobre TCP no es difícil para lo que se necesita, y el proyecto ya demostró
   con GWH00-79 que sabe implementar un protocolo desde la especificación.
3. FreyrSCADA, que es comercial.

**Fuera de alcance por ahora.** Secure Authentication v5 (IEEE 1815-2012). CFE
lo va a preguntar; conviene dejar el punto de extensión documentado y responder
que está identificado.

---

## Bloque 4 — Persistencia y API histórica

**Qué falta.** La mitad REST del contrato.

**Qué necesita.**

- TimescaleDB con hypertables y agregados continuos por intervalo.
- Consumidor MQTT que escriba a la base.
- FastAPI implementando `contracts/openapi.yaml`, incluido el formato columnar
  y el rechazo con 413 de peticiones crudas excesivas.
- Backfill del histórico: correr el simulador con `time_factor` alto para llenar
  el año 2025 completo.

**Estimación de volumen.** 60 servicios × 4 muestras/hora × 8 760 h ≈ 2.1 M
muestras de servicio, más transformadores y alimentadores. Manejable sin
particionado especial; a escala completa (1 200 servicios) son ~42 M, que ya
justifica los agregados continuos.

---

## Bloque 5 — Modelo physics-informed

Depende de los bloques 1 y 2. Es el objetivo final del proyecto.

**Estructura del problema.**

- ODE conocida: modelo térmico C57.91.
- Ley de conservación conocida: balance de energía.
- Estado parcialmente observado: la temperatura de punto caliente nunca se mide;
  el aceite superior solo en la muestra instrumentada.
- Objetivo: inferir carga **total** desde la temperatura, contrastarla contra la
  carga **facturada**, y atribuir la diferencia.

**Protocolo experimental.**

- Entrenar en 2025, validar en enero–febrero 2026. Separación temporal limpia,
  sin fuga entre conjuntos.
- La verdad de campo (`ground_truth.json`) **nunca** entra al conjunto de
  entrenamiento. Ver [ADR-014](02-decisiones-de-diseno.md#adr-014).
- Reportar métricas separando el control negativo, para verificar que el
  detector distingue sobrecarga con robo de sobrecarga sin robo.

---

## Preguntas abiertas para LAPEM

Tres puntos que solo CFE puede cerrar. **Conviene atacarlos temprano**: son tres
preguntas concretas y desbloquean la conformidad completa.

| # | Pregunta | Impacto si no se cierra |
|---|---|---|
| 1 | Escala de conversión de V, I y P en los Estados 3 y 4. La especificación describe respuestas ASCII de 6 bytes desde el medidor, pero la trama empaqueta 3 bytes binarios por magnitud. | **Alto.** Las magnitudes instantáneas no son conformes. La energía sí lo es, así que el balance no está afectado. |
| 2 | Layout de los Estados 5 a 14 del Apéndice B. | Medio. Limita qué telemetría se puede emitir e interpretar. |
| 3 | Dígitos 4, 5, 6, E y F de la Tabla 4 (divisiones). | Bajo hoy, bloqueante para desplegar fuera de Valle de México. |

Corregir el punto 1 es cambiar una constante:
`ESCALA_PROVISIONAL` en `sim/src/subsim/protocols/gwh0079.py`.

---

## Riesgos

### Técnicos

| Riesgo | Probabilidad | Impacto | Mitigación |
|---|---|---|---|
| `dnp3-python` inestable o abandonado | Media | Alto | Plan B de implementación propia ya identificado |
| El balance no cierra sin robo inyectado | Media | Alto | Verificar antes de medir cualquier residual |
| Rendimiento a 1 200 servicios | Baja | Medio | La arquitectura es asíncrona; medir antes de escalar |
| Datos REDMET incompletos en el año objetivo | Baja | Medio | Cadena de respaldo con corrección de sesgo ya implementada |

### De proyecto

**El más importante: sobreajustar el modelo al simulador.** Un modelo que
funcione perfectamente contra estos datos puede fallar contra datos reales si el
simulador es más regular que la realidad. Mitigaciones ya incorporadas:

- Carga repartida log-normal en lugar de normal.
- Ráfagas desincronizadas entre tarjetas.
- Datos climáticos reales, no sintéticos.
- Control negativo en el escenario.

Mitigación pendiente: **contrastar contra un lote de datos reales de CFE en
cuanto sea posible**, aunque sea pequeño. Ningún simulador sustituye eso.

**Riesgo de conformidad.** Presentar el sistema como conforme a GWH00-79 sin
haber cerrado los tres huecos sería insostenible en una auditoría. La postura
actual —huecos declarados y fallo ruidoso— es defendible; afirmar conformidad
completa no lo sería.

**Riesgo reputacional.** El indicador `tamper_suspected` y el residual
`unexplained_kwh` señalan personas. Presentarlos sin las salvedades de
`confidence` y sin la advertencia de que son heurísticas produciría acusaciones
falsas contra usuarios reales. Está documentado en el contrato, pero **depende
de que el visualizador lo respete**.

---

## Orden sugerido

```
1. Modelo térmico C57.91 + validación contra el ejemplo del estándar
2. Modelo de carga acoplado a clima + aplicación de las inyecciones
3. Flujo de carga radial (pérdidas técnicas)
4. Balance energético + verificación de cierre sin robo
5. Persistencia TimescaleDB + API histórica FastAPI
6. Outstation DNP3
7. Modelo physics-informed
8. Escalar a la topología completa
```

Los pasos 1 a 4 son la ruta crítica: sin ellos el proyecto no tiene su
propuesta de valor. El paso 5 es lo que el equipo web necesita para completar su
integración. El paso 6 es lo que da credibilidad ante ingeniería de CFE.

**Los pasos 5 y 6 pueden ir en paralelo con 1–4**, porque el contrato ya está
congelado y no dependen de la física.
