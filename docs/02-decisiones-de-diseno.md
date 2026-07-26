# 02 — Decisiones de diseño

Registro de decisiones arquitectónicas (ADR). Cada entrada tiene contexto,
alternativas consideradas, la decisión y sus consecuencias.

**Este es el documento más importante del dossier.** Varias cosas del código
parecen simplificables y no lo son; están aquí las razones. Antes de "limpiar"
algo, búscalo aquí.

Al final hay una sección con los **errores reales encontrados durante la
construcción**. Están documentados porque explican mejor que ninguna otra cosa
por qué ciertas partes del código tienen la forma que tienen, y porque cada uno
es reintroducible por alguien que simplifique sin saber.

---

## Índice

**Fundacionales**
[ADR-001](#adr-001) Stack ·
[ADR-002](#adr-002) Protocolos duales ·
[ADR-003](#adr-003) Problema de negocio ·
[ADR-004](#adr-004) Escala y dos zonas

**Datos**
[ADR-005](#adr-005) Fuente climática ·
[ADR-006](#adr-006) Ventana temporal ·
[ADR-007](#adr-007) Corrección de sesgo entre estaciones ·
[ADR-008](#adr-008) Sobrecarga como driver

**Contratos**
[ADR-009](#adr-009) Contrato primero ·
[ADR-010](#adr-010) Series columnares ·
[ADR-011](#adr-011) Huecos como null ·
[ADR-012](#adr-012) Procedencia del dato ·
[ADR-013](#adr-013) Confianza en el residual

**Integridad experimental**
[ADR-014](#adr-014) Verdad de campo separada ·
[ADR-015](#adr-015) Control negativo ·
[ADR-016](#adr-016) Determinismo por semilla derivada ·
[ADR-017](#adr-017) Fallar ruidosamente

**Protocolo y transporte**
[ADR-018](#adr-018) RSSI fuera de la trama ·
[ADR-019](#adr-019) Canal de tramas crudas ·
[ADR-020](#adr-020) Acumulador con arrastre ·
[ADR-021](#adr-021) Fusión de ráfagas ·
[ADR-022](#adr-022) Un cliente MQTT por subestación ·
[ADR-023](#adr-023) Salud por ventana deslizante ·
[ADR-024](#adr-024) Cliente lento se desconecta

---

<a id="adr-001"></a>
## ADR-001 — Python + Docker Compose como stack

**Contexto.** Había que elegir entre fidelidad de simulación electromagnética y
portabilidad del pipeline completo.

**Alternativas consideradas.**

| Opción | Por qué se descartó |
|---|---|
| Simulink + Simscape Electrical, exportado a C | Fidelidad electromagnética superior (transitorios, saturación de núcleo), pero requiere licencia MATLAB y el pipeline de ingesta habría que envolverlo igual. La fidelidad extra no se aprovecha: el caso de uso es térmico y energético, no transitorio. |
| Núcleo en C + orquestación Python | Necesario solo si se requiere muestreo a kHz para calidad de energía. No es el caso hoy. Más trabajo de implementación sin beneficio inmediato. |
| R como capa de análisis | Se mantiene como opción para el análisis estadístico posterior, pero no como motor de simulación ni transporte. |

**Decisión.** Python 3.12 con `asyncio`, todo en contenedores.

**Consecuencias.** Portabilidad total y acceso directo al ecosistema PINN
(PyTorch, DeepXDE). Si algún día se necesita muestreo a kHz, ese canal se añade
aparte sin tocar lo existente.

---

<a id="adr-002"></a>
## ADR-002 — Dos protocolos, uno por nivel de tensión

**Contexto.** Se pidió DNP3. Al leer la especificación GWH00-79 resultó que
opera en otro nivel de tensión y con otra semántica (ver
[01](01-contexto-y-problema.md)).

**Alternativas consideradas.**

- *Solo DNP3.* Perdería el lado de baja tensión, que es donde está la medición
  por servicio y por tanto el balance energético. Inviable para el caso de uso.
- *Solo GWH00-79.* Perdería el lado de media tensión, que es donde se mide la
  energía entregada al transformador. También inviable: sin ese punto no hay
  balance, solo suma de consumos.
- *Un protocolo único inventado.* Descartado de plano: la credibilidad ante CFE
  depende de hablar sus protocolos, no unos parecidos.

**Decisión.** GWH00-79 en baja tensión, DNP3 en media tensión, y una pasarela
que normaliza ambos a un esquema común.

**Consecuencias.** La pasarela no es un mal necesario: **es el producto**. Es lo
que hace que datos de medición de baja tensión sean legibles por el SCADA de
media tensión, que es precisamente lo que hoy no ocurre en CFE.

---

<a id="adr-003"></a>
## ADR-003 — Balance energético y salud térmica como problema principal

**Contexto.** Había que elegir un caso de uso concreto que justificara el
gemelo digital ante un cliente con presupuesto.

**Alternativas consideradas.** Calidad de energía (armónicos, huecos, flicker),
salud de interruptores (SF6, erosión de contactos), OLTC y bushings. Todas
técnicamente interesantes; todas requieren instrumentación cara con libranza y
ninguna tiene línea presupuestal tan visible como la reducción de pérdidas.

**Decisión.** Balance energético por transformador, más estado térmico derivado
del mismo flujo de datos.

**Consecuencias.** Los otros modos de falla no se descartan: el sistema es
modular y se añaden por caso. Pero el primero que se implementa —y esto fue
deliberado— **no es ninguno de los cuatro anteriores: es el enlace de
comunicación**. Un medidor que deja de reportar es ambiguo entre falla de
cobertura y fraude, CFE no puede distinguirlos hoy, es trivial de simular,
ejercita el pipeline completo y ya es un entregable vendible.

---

<a id="adr-004"></a>
## ADR-004 — Escala reducida, pero dos subestaciones con contraste climático

**Contexto.** Se pidió empezar pequeño para verificar el modelado antes de
escalar.

**Alternativas consideradas.**

- *Una subestación.* Más simple y suficiente para probar el pipeline. Pero un
  modelo entrenado en una sola zona no puede demostrar que aprendió física en
  lugar de memorizar un microclima.
- *Cuatro alimentadores / 40 transformadores / 1 200 servicios* (la propuesta
  original). Demasiado para la fase de verificación.

**Decisión.** Dos subestaciones en zonas climáticamente distintas:
Azcapotzalco (urbano mixto, estación MGH) y Cuautitlán (industrial periurbano,
estación CUT). Un alimentador y tres transformadores cada una, 60 servicios en
total.

**Consecuencias.** El contraste es la propiedad valiosa, no un extra: MGH y CUT
difieren ~2.2 K en media y CUT tiene casi el doble de rango diurno. Si un modelo
entrenado en una zona funciona en la otra, generalizó.

Además, la diferencia dominante entre ambas no es climática sino de **factor de
carga**: la carga industrial de Cuautitlán es mucho más plana. Y el factor de
carga —no el pico— es lo que gobierna el envejecimiento acumulado del
aislamiento.

Escalar a la topología completa es cambiar un archivo de escenario.

---

<a id="adr-005"></a>
## ADR-005 — REDMET como fuente climática, con proveedor intercambiable

**Contexto.** El modelo térmico necesita temperatura ambiente horaria real. El
entorno de ejecución sale a internet por un proxy con lista blanca que bloquea
los portales de datos abiertos.

**Alternativas consideradas.**

- *Serie sintética calibrada con normales publicadas.* Funciona sin red, pero
  produce un ciclo diurno demasiado regular. Un modelo térmico ajustado contra
  eso aprendería una regularidad que no existe.
- *API de reanálisis (ERA5 vía Open-Meteo).* Bloqueada por el proxy, y además es
  reanálisis en malla, no medición en sitio.

**Decisión.** Interfaz `ClimateProvider` con implementación `RedmetProvider` que
lee los `.xls` anuales oficiales del SIMAT tal como se descargan.

**Consecuencias.** Los datos son reales y auditables. El precio es que alguien
tiene que descargar los archivos manualmente; el beneficio es que el forcing del
modelo es medición y no simulación. Sustituir el año es reemplazar cuatro
archivos.

---

<a id="adr-006"></a>
## ADR-006 — Año completo 2025 como ventana de trabajo

**Contexto.** El portal REDMET solo publica archivos anuales completos; no
permite seleccionar temporada. El primer archivo disponible (2026) cubría solo
enero y febrero.

**Alternativas consideradas.**

- *Enero–febrero 2026.* 100% de cobertura y datos impecables, pero temporada
  fría: cero horas sobre 30 °C. Sirve para validar el pipeline y el balance
  energético, no para degradación térmica.
- *Marzo–mayo 2025.* Los tres meses más cálidos disponibles, 99.73% medidos.
  Pero sin contraste estacional el modelo de carga queda sin validar fuera de
  esa ventana.

**Decisión.** Año completo 2025 (8 760 h, 99.65% medidas) como conjunto
principal. Enero–febrero 2026 queda como conjunto de validación con separación
temporal limpia.

**Consecuencias.** El ciclo estacional completo importa porque gobierna el
perfil de carga, que es el driver real de degradación (ver
[ADR-008](#adr-008)). La separación temporal entre 2025 y 2026 es la forma
correcta de evaluar un modelo predictivo, sin fuga de información entre
conjuntos.

---

<a id="adr-007"></a>
## ADR-007 — Corrección de sesgo antes de sustituir entre estaciones

**Contexto.** La estación primaria tiene 99.6% de cobertura; el 0.4% restante
hay que resolverlo. La cadena de respaldo es CUT → MER.

**Hallazgo.** CUT corre **3.41 K más frío** que MGH en la ventana de 2026 y
2.18 K en 2025. No es ruido: Cuautitlán es un sitio periurbano abierto con
enfriamiento radiativo nocturno mucho más fuerte. Llega a −2.6 °C mientras MGH
no baja de 5.3 °C.

**Decisión.** Calcular el sesgo sobre las horas de traslape y aplicarlo antes de
sustituir. El sesgo queda expuesto en `station_bias_c` para auditoría.

**Consecuencias.** Sustituir sin corregir metería un escalón de varios kelvin en
la serie, y el ajuste del modelo térmico lo absorbería **como si fuera física**.
Ése es el tipo de error que no se detecta mirando gráficas: la serie se ve bien,
el modelo converge, y los parámetros están mal.

---

<a id="adr-008"></a>
## ADR-008 — La sobrecarga, no el ambiente, es el driver de degradación

**Contexto.** El proyecto asumió inicialmente estrés térmico ambiental. Los
datos lo desmintieron para esta geografía.

**Evidencia.** Toda la ZMVM alcanzó 32.8 °C como máximo en todo 2025; la
estación más cálida acumuló 68 horas sobre 30 °C de 8 760. El ambiente nominal
de IEEE C57.91 es 30 °C.

**Decisión.** Reencuadrar la física: el incremento de punto caliente sobre el
ambiente escala con carga² vía I²R, y es la sobrecarga sostenida —no el clima—
lo que envejece aislamiento en el Valle de México. El escenario inyecta
sobrecarga como modo de falla primario y dimensiona transformadores
deliberadamente justos.

**Consecuencias.** Esto fortalece el proyecto en lugar de debilitarlo, porque la
sobrecarga y el robo **están físicamente acoplados** y el ambiente no lo estaba:
la carga no medida calienta igual que la facturada pero no aparece en ninguna
trama. De ahí el detector de robo por termodinámica descrito en
[01](01-contexto-y-problema.md), que es inmune a que la medición esté
comprometida.

---

<a id="adr-009"></a>
## ADR-009 — Contrato primero, congelado y versionado

**Contexto.** El equipo web necesita trabajar en paralelo, antes de que exista
el simulador completo.

**Decisión.** Publicar OpenAPI 3.1 y AsyncAPI 3.0 completos y congelados **antes**
de escribir el simulador. Cambios compatibles suben la versión menor;
incompatibles suben la mayor y se sirven en un prefijo nuevo.

**Consecuencias.** El frontend puede desarrollar contra un mock desde el día uno.
Ya se ejerció el mecanismo: la fusión de ráfagas
([ADR-021](#adr-021)) obligó a añadir un campo, se subió a asyncapi 1.1.0 de
forma aditiva y nada de lo que ya se consumía dejó de funcionar.

---

<a id="adr-010"></a>
## ADR-010 — Series de tiempo en formato columnar

**Contexto.** El histórico se sirve por REST y lo consume un visualizador con
gráficas.

**Alternativas consideradas.** Arreglo de objetos (`[{ts, load, temp}, ...]`),
que es lo idiomático en JSON.

**Decisión.** `index` más un arreglo por métrica.

**Consecuencias.** Reduce el payload alrededor de 60% y se mapea directo a las
librerías de gráficas sin transformación intermedia. El costo es que el formato
es menos obvio de leer a ojo, lo cual se compensa documentándolo.

---

<a id="adr-011"></a>
## ADR-011 — Los huecos son `null` explícito, nunca omitidos ni rellenados

**Contexto.** Un servicio con enlace degradado produce muestras faltantes.

**Decisión.** Los huecos viajan como `null` explícito. Nunca se omiten del
arreglo ni se rellenan con cero ni se interpolan en la capa de transporte.

**Consecuencias.** Ésta es probablemente la decisión que más consecuencias tiene
aguas abajo. **Distinguir "sin dato" de "cero" es la diferencia entre un balance
energético correcto y uno que acusa de robo a un medidor que solo tuvo mala
cobertura.** Un cero se suma al balance; un `null` no. Si el transporte rellenara,
el sistema produciría acusaciones falsas contra usuarios reales.

---

<a id="adr-012"></a>
## ADR-012 — Toda muestra declara la procedencia de su dato

**Contexto.** Solo una muestra de la flota llevará termopar; en el resto la
temperatura de aceite es estimada por el modelo.

**Decisión.** Campo obligatorio `top_oil_source: measured | estimated` en cada
muestra de transformador. En el módulo climático, un enum `Provenance` con
cuatro valores (`MEASURED`, `INTERPOLATED`, `SUBSTITUTED`, `MISSING`) que se
propaga hasta el campo `quality` del contrato.

**Consecuencias.** El visualizador **debe** representar la diferencia
visualmente. No es un detalle de implementación: es el argumento comercial
—se instrumenta una muestra y se estima en toda la flota— y ocultarlo
convertiría una estimación defendible en una medición falsa.

En el módulo climático, la regla derivada es que **ningún valor rellenado se
presenta como medición**. Rellenar en silencio es la forma más fácil de
envenenar el entrenamiento de un modelo físico: el modelo aprende el artefacto
del relleno en lugar de la física.

---

<a id="adr-013"></a>
## ADR-013 — El residual de pérdidas siempre lleva confianza

**Contexto.** El residual no explicado del balance energético es el indicador
candidato de pérdida no técnica.

**Decisión.** Campo `confidence` obligatorio, que pondera medidores fuera de
línea, cobertura parcial del intervalo y desfase de sincronización. Por debajo
de 0.7 el residual no es accionable.

**Consecuencias.** El residual **no es una acusación de robo**: también absorbe
error de medición, medidores caídos y desalineación temporal. Publicarlo sin esa
salvedad produciría acusaciones falsas contra usuarios reales, con consecuencias
legales y reputacionales para CFE. El mismo principio aplica al campo
`diagnosis_hint` del canal de salud, cuyo valor `tamper_suspected` está
documentado explícitamente como heurística que requiere confirmación humana.

---

<a id="adr-014"></a>
## ADR-014 — La verdad de campo vive en un archivo separado

**Contexto.** Las inyecciones de robo, sobrecarga y degradación de enlace son
las etiquetas del problema de aprendizaje.

**Decisión.** Se serializan a `ground_truth.json`, **nunca** al flujo de
telemetría.

**Consecuencias.** Si la fracción de carga no medida viajara en el mismo payload
que consume el modelo, el entrenamiento sería una tautología y las métricas de
validación no significarían nada. **El simulador debe poder mentirle al modelo
tan bien como le mentiría la realidad.**

---

<a id="adr-015"></a>
## ADR-015 — El escenario incluye un control negativo

**Contexto.** El escenario inyecta robo y sobrecarga en varios activos.

**Decisión.** Al menos un transformador (TR-VMN-0287-01) tiene **sobrecarga sin
robo asociado**. Y en el canal de enlace, ambas firmas —cobertura mala y
manipulación— están presentes y son separables por construcción.

**Consecuencias.** Sin el control negativo, un detector que simplemente marque
todo lo que esté caliente obtendría puntuación perfecta sin haber aprendido a
distinguir nada. El control negativo es lo que hace que la métrica signifique
algo. Hay una prueba automatizada que verifica que existe.

---

<a id="adr-016"></a>
## ADR-016 — Determinismo por semilla derivada del identificador

**Contexto.** Los experimentos deben ser reproducibles.

**Decisión.** Cada transformador y cada enlace derivan su semilla de la global
más su propio identificador, vía BLAKE2b. El reloj de simulación nunca consulta
`time.time()`.

**Consecuencias.** Con el mismo `scenario_id` y `seed`, la topología y los datos
son idénticos bit a bit. Y como la semilla es por activo, **añadir un
transformador no altera los demás**, lo que hace comparables escenarios de
distinto tamaño. Con un único generador secuencial, insertar un activo
desplazaría toda la secuencia y arruinaría la comparabilidad.

---

<a id="adr-017"></a>
## ADR-017 — Fallar ruidosamente ante los huecos de la especificación

**Contexto.** Tres partes de GWH00-79 no pudieron verificarse contra el texto:
los estados 5–14 del Apéndice B, cinco dígitos de la tabla de divisiones, y la
escala de V/I/P de los Estados 3 y 4.

**Alternativas consideradas.** Inferir valores plausibles y seguir. Es lo que
permitiría declarar cobertura completa hoy.

**Decisión.** No inferir. `decode_index` lanza excepción ante una división no
transcrita; los estados no verificados devuelven los bytes crudos con
`verified: false`; la escala provisional está centralizada en una constante
marcada como tal y las muestras la declaran con `scale_provisional: true`.

**Consecuencias.** El sistema no puede declarar conformidad completa hasta
cerrar los tres puntos con LAPEM. A cambio, **no puede producir datos falsos en
silencio**, que es el riesgo verdaderamente grave: un dataset con escalas
inventadas envenenaría el entrenamiento del modelo de forma indetectable.

---

<a id="adr-018"></a>
## ADR-018 — El RSSI vive en la capa de transporte, no en la trama

**Contexto.** El contrato necesita RSSI por servicio. Ninguno de los cuatro
estados verificados del Apéndice B tiene campo para él.

**Alternativas consideradas.** Inventarle un estado a la especificación o meter
el RSSI en un campo libre de una trama existente.

**Decisión.** `TransportMetadata` acompaña a la trama sin formar parte de ella,
igual que en el envolvente JSON del operador celular. Es además lo fiel a la
realidad: el RSSI lo reporta el módulo celular, no el medidor.

**Consecuencias.** Es lo que hace posible el diagnóstico. **La firma que separa
mala cobertura de manipulación es precisamente una discrepancia entre capas**:
transporte con señal sana y aplicación sin dato. Si el RSSI viviera dentro de la
trama, esa discrepancia sería inexpresable.

Corolario operativo: el gateway **debe** consumir el modo `operator`, no el
`raw`. El modo `raw` pierde los metadatos de transporte.

---

<a id="adr-019"></a>
## ADR-019 — Canal de tramas crudas, incluidas las corruptas

**Contexto.** Hay que poder demostrar fidelidad ante CFE y depurar discrepancias
de codec.

**Decisión.** El tópico `sdt/v1/{division}/raw/gwh0079` publica los 12 bytes en
hexadecimal **antes** de decodificar, incluidas las tramas que fallan el
checksum. El gateway no las filtra.

**Consecuencias.** Permite auditar el pipeline sin instrumentarlo. Y sobre todo:
**una tarjeta intervenida emite basura antes que callar del todo, y esa basura
es evidencia**. Filtrarla en el gateway borraría el rastro de manipulación antes
de que nadie lo viera. No debe consumirse en la vista principal.

---

<a id="adr-020"></a>
## ADR-020 — El acumulador de energía arrastra la fracción

**Contexto.** Los registros del Estado 2 son enteros de 32 bits. Las lecturas
llegan cada 15 minutos.

**Decisión.** La parte fraccionaria se conserva entre lecturas en lugar de
truncarse.

**Consecuencias.** Truncar en cada intervalo perdería hasta 1 kWh por lectura. A
96 lecturas diarias eso deriva el acumulado **decenas de kWh al mes**, lo que
arruina el balance energético — que es exactamente el producto principal del
sistema. El consumidor reconstruye consumo por diferencia entre lecturas
consecutivas, así que un acumulador sesgado sesga todo lo demás.

---

<a id="adr-021"></a>
## ADR-021 — El gateway fusiona las ráfagas en una sola muestra

**Contexto.** Una ráfaga de una tarjeta son tres tramas (Estado 2 energía,
Estado 3 fase A, Estado 4 fase C) que describen la misma muestra del mismo
servicio en el mismo instante. El esquema `ServiceSample` del contrato las tiene
todas en un objeto.

**Alternativas consideradas.** Publicar cada trama como su propio mensaje. Más
simple en el gateway, pero empuja al visualizador la carga de correlacionar por
(servicio, instante) y triplica los renders.

**Decisión.** Fusionar, con cierre por tres criterios: llegada de una trama de
otro instante para el mismo servicio, vencimiento de plazo (90 s), o
desbordamiento del búfer.

**Consecuencias.** Medido en el pipeline real: **400 tramas → 122 muestras**,
3.28 tramas por muestra. Un tercio del volumen de mensajes.

Dos sutilezas obligatorias:

- Si se pierde una trama, la muestra sale parcial: los campos ausentes se
  **omiten** y `quality` pasa a `uncertain` (coherente con [ADR-011](#adr-011)).
- **Los medidores monofásicos nunca emiten el Estado 4.** Esperárselo los
  dejaría eternamente incompletos y marcaría toda su telemetría como
  `uncertain`, contaminando el indicador de calidad de la flota entera. Su
  ráfaga completa es `[2, 3]`.

Requirió añadir `frame_states` al contrato: asyncapi 1.1.0, cambio aditivo.

---

<a id="adr-022"></a>
## ADR-022 — Un cliente MQTT por subestación

**Contexto.** El contrato define un mensaje `death` por subestación, registrado
como Last Will and Testament.

**Hallazgo.** El LWT es una propiedad **de la conexión**, no del mensaje: un
cliente MQTT solo puede registrar un testamento.

**Decisión.** Un cliente por subestación, cada uno con su propio testamento. El
`birth` se publica **después** de registrar el testamento. Los canales sin
subestación (crudo, estado del sistema) salen por el cliente primario.

**Consecuencias.** Con un solo cliente para dos subestaciones, una caída abrupta
del gateway haría que el broker publicara la muerte de una y dejara a la otra
figurando **viva para siempre**. Es el mismo modelo que usan los Edge Nodes de
Sparkplug B. El costo es un par de conexiones TCP.

Publicar el nacimiento después del testamento evita una ventana en la que el
publicador figure vivo sin que nadie pueda anunciar su muerte.

---

<a id="adr-023"></a>
## ADR-023 — La salud del enlace se mide sobre ventana deslizante

**Contexto.** El indicador de salud debe ser accionable para operación.

**Decisión.** Ventana deslizante de 24 h para todas las métricas de salud. Y el
diagnóstico se evalúa sobre la **tasa de pérdida de la ventana**, no sobre el
estado instantáneo.

**Consecuencias.** Dos razones independientes, ambas necesarias:

- Con contadores de por vida, un enlace que estuvo caído un mes y lleva una
  semana sano se vería roto para siempre. Nadie confiaría en el indicador.
- Un enlace con 35% de pérdida figura `online` casi siempre: la probabilidad de
  cuatro fallos consecutivos es apenas 1.5%. Mirar solo el estado instantáneo
  **dejaría escapar exactamente la cobertura intermitente**, que es el caso más
  común en campo.

---

<a id="adr-024"></a>
## ADR-024 — Un cliente lento se desconecta antes que frenar la planta

**Contexto.** El servidor difunde a todos los clientes conectados con `drain()`.

**Decisión.** Si el búfer de escritura de un cliente supera 1 MB, se le
desconecta.

**Consecuencias.** Es la decisión correcta para telemetría: mejor perder un
consumidor que bloquear el motor de simulación entero por culpa de su búfer. Un
consumidor lento que retiene la planta corrompería las marcas de tiempo de todos
los demás.

---

# Errores encontrados durante la construcción

Cuatro bugs reales, ninguno visible sin ejecutar. Cada uno tiene prueba de
regresión con el nombre del problema, para que no se reintroduzca.

<a id="e-01"></a>
## E-01 — Solo 1 de 60 tarjetas emitía

**Síntoma.** 1 154 emisiones en 24 h simuladas, cuando lo esperado era ~17 000.
El desglose mostraba que todas provenían de un único servicio.

**Causa.** La planificación calculaba la fase como
`(segundos_desde_medianoche − offset) % periodo < 1 s`. Con pasos de reloj
iguales al intervalo de reporte, los segundos son siempre múltiplos de 900, así
que esa expresión es **constante por tarjeta** y solo se cumplía para aquella
cuyo desfase cayera casualmente en la retícula. Un desfase más fino que el paso
del reloj es irrepresentable con ese esquema.

**Corrección.** Planificador con vencimiento explícito por tarjeta
(`next_due`), que devuelve la lista de vencimientos alcanzados. Independiente
del tamaño de paso, con tope de recuperación para que un salto de reloj no
vuelque un histórico entero de golpe.

**Prueba.** `test_todas_las_tarjetas_emiten`,
`test_el_planificador_es_independiente_del_paso`.

<a id="e-02"></a>
## E-02 — La flota reportaba al unísono

**Síntoma.** Todas las tramas llegaban con la misma marca de tiempo.

**Causa.** Las emisiones se estampaban con el instante del **paso del reloj** en
lugar de con la **hora programada** de la tarjeta, lo que colapsaba todos los
desfases a la misma marca.

**Por qué importa.** Una flota real no reporta sincronizada. Peor: la
sincronización artificial **facilitaría de más el alineamiento temporal del
balance energético**, haciendo el simulador más fácil que la realidad. Eso
invalidaría cualquier conclusión sobre la viabilidad del método.

**Corrección.** El planificador devuelve los vencimientos reales y cada trama se
estampa con el suyo.

**Prueba.** `test_las_rafagas_no_estan_sincronizadas`,
`test_las_marcas_de_tiempo_conservan_el_desfase_de_la_flota`.

<a id="e-03"></a>
## E-03 — Las inyecciones ignoraban su ventana temporal

**Síntoma.** Las degradaciones de enlace estaban activas desde el instante cero,
pese a tener `start_hour` definido.

**Causa.** `Fleet.__init__` construía el `LinkModel` copiando probabilidad y
RSSI, pero descartando `start_hour` y `end_hour`.

**Por qué importa.** **El evento detectable no es el estado degradado en sí, es
la transición desde el estado sano.** Sin transición no hay nada que detectar, y
todo el ejercicio de detección de anomalías queda sin objeto.

**Corrección.** `LinkModel` recibe `degraded_from` / `degraded_until` derivados
de `campaign_start`, y fuera de la ventana el enlace es nominal.

**Prueba.** `test_la_degradacion_respeta_su_ventana`,
`test_la_degradacion_se_activa_en_su_hora`.

<a id="e-04"></a>
## E-04 — `decoded` vacío en tramas construidas

**Síntoma.** Una trama creada con `build_estado_*` tenía `decoded` vacío;
solo se poblaba al pasar por `from_bytes`.

**Causa.** `decoded` era un campo con valor por defecto que únicamente el
deserializador rellenaba.

**Por qué importa.** Error silencioso: quien inspeccionara una trama recién
construida obtendría un diccionario vacío sin ninguna señal de que algo iba mal.

**Corrección.** `decoded` pasó a ser propiedad calculada bajo demanda.

---

## Errores de diseño detectados antes de ejecutar

Dos que merecen mención porque se atraparon razonando, no probando:

**La integridad referencial de la verdad de campo.** Una inyección que apunte a
un identificador mal escrito no falla: simplemente no ocurre. El escenario se
queda sin el modo de falla que uno cree haber puesto, y todo lo que se mida
después es ruido. `Network.validate()` ahora lo rechaza en construcción.

**La expectativa de estados en medidores monofásicos.** Ver
[ADR-021](#adr-021). Habría marcado como `uncertain` toda la telemetría de un
tercio de la flota.
