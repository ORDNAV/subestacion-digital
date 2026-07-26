## Qué cambia

<!-- Una o dos frases. Qué hace ahora que no hacía antes. -->

## Por qué

<!-- El problema o la necesidad. Si es un bug, qué lo causaba. -->

## Verificación

- [ ] `cd sim && PYTHONPATH=src python -m pytest tests/ -q` en verde
- [ ] `cd gateway && PYTHONPATH=src:../sim/src python -m pytest tests/ -q` en verde
- [ ] Si es un bug: añadí prueba de regresión con nombre descriptivo del problema

## Impacto en decisiones y contratos

- [ ] No aplica
- [ ] Añadí un ADR en `docs/02-decisiones-de-diseno.md`
- [ ] Actualicé `contracts/` y su `CHANGELOG.md` con el motivo del cambio
- [ ] Cerré un hueco de la especificación GWH00-79 y actualicé `docs/05` y `docs/09`

## Riesgos

<!-- Qué podría romper. Si nada, dilo explícitamente. -->
