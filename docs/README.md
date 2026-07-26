# Dossier técnico — Subestación Digital

Documentación del simulador SCADA para gemelo digital de subestaciones de
distribución CFE, División Valle de México Norte.

**Estado:** transporte y protocolo resueltos y validados. Física de activos
pendiente.
**Última actualización:** 26 de julio de 2026.

---

## Cómo leer esto

Si vas a **retomar el proyecto**, lee en orden: `01` → `02` → `08` → `09`. El
registro de decisiones (`02`) es el documento más importante: explica por qué el
código está como está y qué alternativas ya se descartaron con razón.

Si vas a **tocar código**, lee además el capítulo del subsistema que vayas a
modificar (`04`, `05`, `06`) antes de cambiar nada. Varias cosas que parecen
simplificables son deliberadas y tienen pruebas de regresión que lo documentan.

Si buscas **qué falta**, ve directo a `09`.

---

## Índice

| # | Documento | Contenido |
|---|---|---|
| 00 | [Resumen ejecutivo](00-resumen-ejecutivo.md) | Qué es, qué resuelve, en qué estado está |
| 01 | [Contexto y problema](01-contexto-y-problema.md) | CFE, GWH00-79, el problema principal y su reencuadre |
| 02 | [Decisiones de diseño](02-decisiones-de-diseno.md) | Registro ADR con alternativas descartadas y consecuencias |
| 03 | [Arquitectura](03-arquitectura.md) | Componentes, flujo de datos, despliegue |
| 04 | [Datos climáticos](04-datos-climaticos.md) | REDMET, hallazgos, política de huecos |
| 05 | [Protocolo GWH00-79](05-protocolo-gwh0079.md) | Referencia del codec, conformidad, huecos abiertos |
| 06 | [Fallas y verdad de campo](06-fallas-y-verdad-de-campo.md) | Modos de falla, inyecciones, separabilidad |
| 07 | [Contratos](07-contratos.md) | REST y MQTT, versionado, guía de consumo |
| 08 | [Estado actual](08-estado-actual.md) | Qué está construido y verificado |
| 09 | [Pendientes y riesgos](09-pendientes-y-riesgos.md) | Hoja de ruta, preguntas abiertas, riesgos |

---

## Resumen en cinco líneas

1. Simulamos una red de distribución CFE que emite telemetría por los mismos
   protocolos que usaría la red real (CFE GWH00-79 en baja tensión, DNP3 en
   media tensión pendiente).
2. El objetivo doble es validar la ingesta de un visualizador web 3D
   georreferenciado y generar datos con fidelidad física suficiente para
   entrenar modelos *physics-informed* de mantenimiento predictivo.
3. El problema de negocio elegido para CFE es el **balance energético y la salud
   térmica por transformador de distribución**, que comparten un mismo pipeline
   de datos.
4. Un hallazgo del análisis climático reencuadró la física del proyecto: en el
   Valle de México la degradación de transformadores la produce la **sobrecarga**,
   no el ambiente.
5. Hoy están resueltos y probados el protocolo, la flota de medidores, el
   transporte y la publicación MQTT: **154 pruebas verdes**. Falta el modelo
   físico de planta, DNP3 y la persistencia histórica.
