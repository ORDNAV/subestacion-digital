# 00 — Resumen ejecutivo

## Qué es

Un simulador de red de distribución eléctrica que **emite telemetría por los
mismos protocolos que usaría la infraestructura real de CFE**, con datos de
suficiente fidelidad física para entrenar modelos de mantenimiento predictivo.

No es una maqueta de datos aleatorios. Cada trama que emite es conforme byte a
byte con la especificación CFE GWH00-79, validada contra el único vector de
prueba que la especificación publica.

## Qué resuelve

Dos objetivos que comparten un mismo pipeline:

**1. Validar la ingesta del visualizador web.** El equipo de frontend necesita
un flujo de datos realista contra el cual desarrollar, antes de que exista
cualquier despliegue con CFE. Los contratos REST y MQTT están congelados y
versionados, de modo que ese equipo puede trabajar en paralelo.

**2. Generar datos entrenables.** Un modelo *physics-informed* necesita datos
con estructura física real: leyes de conservación que cierren, ecuaciones
diferenciales cuyo residual sea penalizable, y estado parcialmente observado que
haya que inferir. Datos sintéticos ingenuos no sirven — el modelo aprendería el
artefacto del generador.

## El problema de negocio

**Balance energético y salud térmica por transformador de distribución.**

CFE mide pérdidas por división, un agregado que no genera órdenes de trabajo.
Con medición en cada servicio de baja tensión más un punto en el transformador,
la pérdida se localiza por activo:

```
pérdida = energía entregada en MT − Σ energía facturada en BT
```

La misma suma de perfiles de carga da la carga real del transformador, y de ahí
su estado térmico. **Un solo pipeline, dos salidas** que interesan a dos
direcciones distintas de CFE.

## El acoplamiento que hace fuerte al proyecto

La carga no medida —robo— calienta el transformador exactamente igual que la
carga facturada, pero no aparece en ninguna trama. Entonces:

| Fuente | Qué mide |
|---|---|
| Modelo térmico con aceite **medido** | carga **total** |
| Medidores GWH00-79 | carga **facturada** |
| Diferencia | **robo, inferido por termodinámica** |

Detectar robo por física en lugar de por contabilidad tiene una propiedad que el
balance energético por sí solo no tiene: **es inmune a que la medición misma
esté comprometida**.

Y es exactamente la estructura donde un modelo physics-informed aporta valor
real: ecuación diferencial conocida, estado parcialmente observado, ley de
conservación que debe cerrar.

## Hallazgo que reencuadró el proyecto

El análisis de las 18 estaciones REDMET con cobertura útil en 2025 mostró que
**toda la Zona Metropolitana del Valle de México alcanzó un máximo de 32.8 °C en
todo el año**, y la estación más cálida acumuló 68 horas sobre 30 °C de 8 760.

IEEE C57.91 usa 30 °C como ambiente nominal. A 2 240 m de altitud, la cuenca
está casi siempre por debajo. **Un transformador a carga nominal en el Valle de
México corre más frío que su punto de diseño.**

Consecuencia: la degradación no la produce el clima, la produce la sobrecarga.
Esto corrigió la premisa inicial del proyecto, que había asumido estrés térmico
ambiental por analogía con el norte del país —donde sí aplica: Monterrey, Baja
California y Golfo Norte llegan a 45 °C.

Detalle completo en [04 — Datos climáticos](04-datos-climaticos.md).

## Estado

| Componente | Estado |
|---|---|
| Contratos REST + MQTT | **Congelados y versionados** (openapi 1.0.0, asyncapi 1.1.0) |
| Codec GWH00-79 | **Conforme**, validado contra el vector oficial de CFE |
| Datos climáticos REDMET | **Cargados y validados**, 8 760 h reales de 2025 |
| Topología georreferenciada | **Construida**, 2 subestaciones / 6 transformadores / 60 servicios |
| Flota de medidores + servidor | **Funcionando** sobre TCP |
| Gateway MQTT | **Funcionando** extremo a extremo |
| Modelo térmico IEEE C57.91 | Pendiente |
| Modelo de carga acoplado a clima | Pendiente |
| Outstation DNP3 | Pendiente |
| Persistencia + API histórica | Pendiente |

**154 pruebas automatizadas, todas en verde.** 4 033 líneas de código de
producción y 2 231 de pruebas.

Detalle en [08 — Estado actual](08-estado-actual.md) y
[09 — Pendientes y riesgos](09-pendientes-y-riesgos.md).

## Riesgo principal abierto

Tres huecos de la especificación GWH00-79 que solo LAPEM puede cerrar: los
estados 5 a 14 del Apéndice B, cinco dígitos de la tabla de divisiones, y la
escala de tensión/corriente/potencia de los Estados 3 y 4.

El sistema está construido para **fallar ruidosamente** ante cualquiera de los
tres en lugar de adivinar, así que no hay riesgo de producir datos falsos en
silencio. Pero hasta cerrarlos no se puede declarar conformidad completa ante
CFE.
