# Changelog de los contratos

Los contratos se versionan por separado. Cambios compatibles (campos nuevos
opcionales, canales nuevos) suben la versión menor; cambios incompatibles suben
la mayor y se sirven en un prefijo de ruta o tópico nuevo.

El equipo web puede fijar una versión menor y actualizar cuando quiera: nada de
lo que ya consume dejará de funcionar dentro de la misma mayor.

---

## asyncapi 1.1.0 — 2026-07-26

### Añadido

- **`ServiceSample.frame_states`** — arreglo de los estados GWH00-79 que se
  fusionaron en la muestra.

  Motivo: una ráfaga de una tarjeta son varias tramas (Estado 2 energía,
  Estado 3 fase A, Estado 4 fase C) que describen la misma muestra del mismo
  servicio en el mismo instante. El gateway las fusiona en un solo objeto para
  que el visualizador no tenga que reensamblarlas. `frame_states` expone qué
  contribuyó realmente.

  Un medidor monofásico no emite el Estado 4; su ráfaga completa es `[2, 3]`.

### Aclarado (sin cambio de esquema)

- **`ServiceSample.frame_state`** ahora se documenta como el *estado ancla* de
  la ráfaga, siempre `2`. Se conserva por compatibilidad con 1.0.0. Los
  consumidores nuevos deben leer `frame_states`.

### Impacto para el consumidor

Ninguno si ya consumía 1.0.0: `frame_state` sigue presente y con el mismo tipo.
El campo nuevo es opcional y aditivo.

---

## asyncapi 1.0.0 · openapi 1.0.0 — 2026-07-24

Versión inicial congelada.

- REST: catálogo georreferenciado de activos, series de tiempo en formato
  columnar, balance energético, estado térmico, salud de enlaces.
- MQTT: telemetría de servicio, transformador y alimentador; salud de enlace;
  eventos; ciclo de vida birth/death; canal de tramas crudas.

Decisiones que no cambiarán dentro de la versión mayor:

- Los huecos van como `null` explícito, nunca omitidos ni rellenados con cero.
- Toda muestra de transformador lleva `top_oil_source: measured | estimated`.
- El residual de pérdidas lleva siempre `confidence`.
- Las marcas de tiempo son ISO 8601 con offset explícito.
