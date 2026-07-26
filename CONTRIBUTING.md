# Cómo trabajar en este proyecto

## Antes de tocar código

**Lee [`docs/02-decisiones-de-diseno.md`](docs/02-decisiones-de-diseno.md).**

Varias cosas del código parecen simplificables y no lo son. El registro de
decisiones tiene 24 ADR y 4 bugs documentados, cada uno con su prueba de
regresión. Si algo te parece innecesariamente complicado, búscalo ahí antes de
"limpiarlo".

Ejemplos concretos de lo que un cambio bienintencionado rompería:

| Si simplificas... | Rompes... |
|---|---|
| El planificador con vencimiento explícito | 59 de 60 tarjetas dejan de emitir ([E-01](docs/02-decisiones-de-diseno.md#e-01)) |
| El estampado con hora programada | La flota reporta al unísono ([E-02](docs/02-decisiones-de-diseno.md#e-02)) |
| El arrastre de fracción del acumulador | El balance energético deriva decenas de kWh al mes ([ADR-020](docs/02-decisiones-de-diseno.md#adr-020)) |
| Rellenar huecos con cero | El sistema acusa de robo a medidores con mala cobertura ([ADR-011](docs/02-decisiones-de-diseno.md#adr-011)) |
| Filtrar tramas con checksum inválido | Se borra la evidencia de manipulación ([ADR-019](docs/02-decisiones-de-diseno.md#adr-019)) |
| Un solo cliente MQTT | Una subestación figura viva para siempre tras una caída ([ADR-022](docs/02-decisiones-de-diseno.md#adr-022)) |

## Entorno

```bash
pip install pytest pytest-asyncio xlrd aiomqtt amqtt
```

## Pruebas

```bash
cd sim     && PYTHONPATH=src            python -m pytest tests/ -q
cd gateway && PYTHONPATH=src:../sim/src python -m pytest tests/ -q
```

154 pruebas. **Todas deben pasar antes de abrir un PR.**

Las pruebas de REDMET se saltan solas si los `.xls` no están presentes, así que
el repo es clonable y verificable sin los datos. Pero los datos **sí** están
versionados; si se te saltan, algo va mal con tu copia.

## Levantar la pila

```bash
docker compose up
```

Puertos: 1883 MQTT/TCP · 9001 MQTT/WebSocket · 20079 GWH00-79.

## Reglas del proyecto

### 1. No inventar lo que la especificación no dice

Tres partes de GWH00-79 no están verificadas: los estados 5–14, cinco dígitos de
la tabla de divisiones, y la escala de V/I/P. El código **falla ruidosamente**
ante los tres en lugar de adivinar.

Si cierras alguno con LAPEM, actualiza también
[`docs/05-protocolo-gwh0079.md`](docs/05-protocolo-gwh0079.md) y
[`docs/09-pendientes-y-riesgos.md`](docs/09-pendientes-y-riesgos.md).

**No conviertas un fallo ruidoso en una estimación silenciosa.** Un dataset con
escalas inventadas envenena el entrenamiento del modelo de forma indetectable.

### 2. Sin dato ≠ cero

En todo el sistema, un valor ausente viaja como `null` o `None`, nunca como
cero, y nunca se omite del arreglo. Es la decisión con más consecuencias aguas
abajo del proyecto.

### 3. La verdad de campo nunca toca la telemetría

Las inyecciones de falla van a `ground_truth.json`, separado del flujo que
consume el modelo. Si se mezclan, el entrenamiento es una tautología.

### 4. Toda estimación se declara como tal

`top_oil_source`, `quality`, `Provenance`, `scale_provisional`, `confidence`.
Ninguno es decorativo: distinguen medición de inferencia. Quitarlos convierte
una estimación defendible en una medición falsa.

### 5. Los contratos son un compromiso

`contracts/` está congelado y el equipo web desarrolla contra él.

- Campos opcionales nuevos o canales nuevos → **versión menor**.
- Cualquier cambio incompatible → **versión mayor** y prefijo nuevo (`/v2`).
- Todo cambio se documenta en `contracts/CHANGELOG.md` **con su motivo**.

## Convención de commits

Conventional Commits, en español:

```
feat(protocols): añadir decodificación del Estado 7
fix(fleet): corregir desfase de tarjetas con paso de reloj grueso
docs(adr): registrar decisión sobre ventana deslizante de salud
test(gateway): cubrir fusión de ráfagas incompletas
build: fijar versión de aiomqtt
```

Ámbitos en uso: `protocols`, `fleet`, `climate`, `topology`, `gateway`,
`contracts`, `docs`, `adr`, `deploy`.

## Pull requests

1. Rama desde `main`: `feat/modelo-termico`, `fix/desfase-flota`.
2. Las 154 pruebas en verde.
3. Si el cambio es de diseño, **añade el ADR** en el mismo PR.
4. Si el cambio toca los contratos, actualiza el `CHANGELOG` en el mismo PR.
5. Si arreglas un bug, **añade la prueba de regresión con nombre descriptivo**
   del problema, no del síntoma.

## Sobre las pruebas

Este proyecto usa las pruebas como documentación ejecutable. Los nombres
describen la **propiedad** que se protege, no la función que se ejerce:

```python
def test_la_ventana_no_tiene_estres_termico()          # bien
def test_report()                                       # mal

def test_un_enlace_lossy_pero_en_linea_igual_se_diagnostica()   # bien
def test_diagnosis_hint()                                        # mal
```

Varias pruebas fijan **hallazgos**, no requisitos. Por ejemplo,
`test_la_ventana_no_tiene_estres_termico` documenta que los datos cargados no
tienen señal térmica; si algún día falla, es que se cargó la temporada cálida y
la narrativa térmica ya es viable. Eso es información, no una regresión.

## Qué no versionar

- Datos **generados** por el simulador: se reproducen con el mismo
  `scenario_id` y `seed`.
- `ground_truth.json`: se genera del escenario.
- Credenciales, certificados, `.env`.

Los datos de **entrada** (REDMET) sí se versionan. Ver
[`data/climate/README.md`](data/climate/README.md).
