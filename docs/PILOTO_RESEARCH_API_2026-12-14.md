# Piloto: research por API frente a Gemini Deep Research manual (diseño, 2026-12-14)

Estado: **diseño, sin código**. Nada de esto se ha implementado ni llama a ninguna API todavía.

## 1. Pregunta que responde el piloto

¿Puede una llamada por API (Gemini con Google Search grounding) sobre **el mismo encargo `focused`**
sustituir el paso manual de pegar el encargo en Gemini Deep Research, sin perder calidad en lo que el
cierre usa de verdad (bajas, XI probable, cambios del entrenador, fuentes fechadas antes del partido)?

Lo que **no** pretende demostrar: que el research por API haga ganar dinero. Con 20–30 partidos el Brier
o el ROI no separan dos fuentes, y el ledger ya dice que el contexto público suele estar en precio. El
piloto mide **calidad verificable, coste y tiempo**, no resultados de apuestas.

## 2. Qué se reutiliza (sin pipeline nuevo)

| Pieza existente | Uso en el piloto |
| --- | --- |
| `hour-batch-research … --provider gemini --research-mode focused` | Genera `encargo_gemini_<EID>_focused.md` + `insumos_…json`: es el prompt de la API, sin reescribirlo |
| `research_need` del prefinalista | Selecciona la muestra (solo `OBLIGATORIA`/`OPCIONAL`) |
| `prematch_console.py` `cmd_llm_import` (rama `research`) | Cabecera del encargo, `strip_images`, `set_source_header` → misma ruta de escritura |
| `research_text.CANONICAL_SOURCES` | Nueva fuente `gemini_api` (distinta de `gemini` manual) |
| `early_tactical_scout` (auditoría) | Acepta/rechaza el informe igual que hoy: identidad, corte prepartido, URLs, contradicciones |
| `research_parser._extract_parallel_xi_table` | Saca el XI probable de cada informe para puntuarlo contra el XI real |
| `bet_engine/acquisition/odds_api.py` | Patrón de cliente: clave en `config/.env`, nunca impresa; `--confirm-external`; topes diarios en config |

## 3. Diseño

### 3.1 Cliente y configuración
- `bet_engine/acquisition/research_api.py`: cliente Gemini API con la herramienta Google Search. La clave va en
  `GEMINI_API_KEY` (entorno o `config/.env`) y nunca se imprime ni se guarda.
- `config/research_api.json`: `provider`, `model` (se fija al arrancar el piloto tras verificar el modelo y la
  tarifa vigentes; no se presupone aquí), `timeout_s`, `max_calls_daily`, `max_calls_per_batch`,
  `research_need_allowed: ["OBLIGATORIA","OPCIONAL"]` y `pilot_mode: "shadow"|"live"`.
- Cada llamada guarda en un sidecar `…_meta.json`: modelo, tokens de entrada y salida, número de búsquedas de
  grounding, latencia, coste estimado y **URLs de `groundingMetadata`** (las que el modelo leyó de verdad).

### 3.2 Comando
```bash
"$PY" prematch_steps.py hour-batch-research-api --eval-dir "$RUN" --hour 14:00 \
  --fixture-id "$FID" --confirm-external      # sin --confirm-external: dry-run con el plan y el coste estimado
```
- Lee el encargo ya generado. Si falta, lo dice y no lo genera: el research sigue siendo un paso del usuario.
- Antepone al prompt una instrucción fija de formato: cabecera con `fixture_id`/`event_id`, registro de fuentes
  con **fecha de publicación de cada fuente**, tabla de XI probable con la misma forma que lee
  `_extract_parallel_xi_table`, y sin imágenes.
- **La hora de generación la pone el código** (`generado_utc` = reloj local al recibir la respuesta), no el modelo.
  Así se evita de raíz el `RECEIPT_BOUND_PREMATCH` de horas inventadas.
- Citas: una URL del texto que no esté en `groundingMetadata` se marca `CITA_NO_LEIDA` (la escribió el
  modelo sin consultarla). Las fechas de publicación siguen siendo declaradas (`DECLARED_UNVERIFIED`).

### 3.3 Dos fases
- **Fase A · sombra (el piloto).** El informe API se escribe en `research/responses/pilot/gemini_api_<EID>_focused.md`,
  **fuera del hueco**: el cierre no lo lee. El usuario sigue con Deep Research manual igual que hoy. Así la
  comparación es limpia y el piloto no toca ninguna decisión.
- **Fase B · en vivo (solo si la fase A pasa).** El informe va al hueco por la misma lógica de `llm-import`
  (`fuente_real: gemini_api`), con un botón en la consola. Deep Research manual queda para lo que la fase A diga
  que la API hace peor (previsiblemente ligas medias con prensa local, o los partidos `OBLIGATORIA` de élite).

### 3.4 Muestra
- **25 partidos** con `research_need` `OBLIGATORIA` u `OPCIONAL` en los que el usuario haga también Deep Research manual.
- Al menos **8 de ligas medias** (prensa local, otro idioma), porque es donde más puede fallar un buscador.
- Pocas llamadas en total: 1 por partido (más 1 reintento si la respuesta no pasa la identidad).

## 4. Cómo se puntúa (`tools/research_pilot_report.py`)

Todo sale de datos que ya existen después del partido; no hace falta juicio humano salvo en el punto 5.

| # | Métrica | Fuente de verdad | Cómo |
| --- | --- | --- | --- |
| 1 | **Acierto del XI probable** (aciertos de 11 por lado) | XI real de API-Football | `parallel_xi` de cada informe frente al XI confirmado |
| 2 | **Bajas**: declarado baja que jugó / no citado que faltó | XI real + convocatoria | Menciones `OUT`/`AVAILABLE` que ya extrae la auditoría |
| 3 | **Higiene**: aceptado por la auditoría, ≥ 4 fuentes con fecha prematch, `CITA_NO_LEIDA`, contaminación post-kickoff | `auditoria_informes.json` + sidecar | Recuento |
| 4 | **Coste y tiempo** por partido | Sidecar `_meta.json` | Suma; tiempo manual = lo anota el usuario (aprox.) |
| 5 | **Utilidad para el cierre** (opcional) | Lectura ciega | El usuario puntúa 1–5 los dos informes sin ver cuál es cuál |

Las métricas 1 y 2 son las importantes: son objetivas, salen de API-Football y miden justo lo que el cierre
pide al research (XI probable y bajas para decidir en `sin-xi`).

## 5. Criterio de paso a la fase B (fijado antes de empezar)

- XI probable: la API no pierde más de **0,5 aciertos por lado** de media frente al manual.
- Bajas: errores de la API ≤ los del manual + 1 en el total de la muestra.
- Higiene: ≥ 80 % de informes aceptados con ≥ 4 fuentes fechadas y **cero** contaminaciones post-kickoff.
- Coste: por debajo del tope por partido que fije el usuario antes de empezar.
- Se evalúa también **por separado en ligas medias**: puede pasar en élite y no en medias, y entonces la fase B se
  limita a élite.

Si no pasa: se queda el flujo manual y el piloto deja como resultado la tabla de comparación.

## 6. Fuera del piloto (posible fase C)

**Barrido de noticias de última hora** (bajas, rueda de prensa, XI filtrado) con una búsqueda barata a T-3 h,
justo antes del refresh `sin-xi`. Es la única parte del research donde la **rapidez** puede valer dinero: se
mediría por si sus avisos llegan antes de que se mueva la cuota (CLV del respaldo y de los prefinalistas). Se
decide después de la fase A, con su propio presupuesto.

## 6 bis. Coste estimado (precios consultados el 2026-12-14; verificar al arrancar)

Uso real medido en `outputs/`: 114 informes en 12 días (≈ 285/mes). Encargo + insumos ≈ 27 KB (≈ 7k tokens
de entrada); respuesta sin imágenes ≈ 22 KB (≈ 6k tokens de salida).

| Opción | Coste por informe | ≈ 285 informes/mes | Piloto (25) |
| --- | --- | --- | --- |
| Google AI Pro (lo de hoy, manual) | incluido | ≈ 20 $/mes fijos | 0 $ extra |
| **Llamada única con grounding (este piloto)** | ≈ 0,05–0,15 $ | ≈ 15–40 $ | ≈ 2–4 $ |
| Gemini Deep Research por API (estimación de Google, preview) | ≈ 1–3 $ | ≈ 300–850 $ | ≈ 25–75 $ |
| Tavily Research (`pro`, según créditos) | ≈ 0,12–2 $ | variable | — |

Conclusión: por coste, la suscripción gana a Deep Research por API con mucha diferencia. La llamada única
cuesta más o menos lo mismo que AI Pro; lo que se gana es no pegar a mano, siempre que la calidad aguante.

**Corrección del usuario (2026-12-14):** de esos ~9 informes al día solo 2–3 son Gemini Deep Research (el
límite de AI Pro); el resto se pega desde DeepSeek o Perplexity. Los 109 informes anteriores al 2026-12-13 no
declaran `fuente_real`, así que el reparto no se puede sacar de los archivos. `research_need` existe desde el
2026-12-12: de 13 prefinalistas etiquetados, 6 eran `OBLIGATORIA` (≈ 3 al día).

| Escenario (30 días) | Qué va por API | Coste API | Total con AI Pro |
| --- | --- | --- | --- |
| **Híbrido (recomendado)** | Llamada única para lo que hoy va a DeepSeek/Perplexity (~6/día) | ≈ 9–27 $ | ≈ 30–47 $ |
| Recorte a `OBLIGATORIA` | Llamada única solo para `OBLIGATORIA` (~3/día) | ≈ 5–13 $ | ≈ 25–33 $ (o 5–13 $ sin AI Pro) |
| Todo por API | Llamada única para todos (~9/día) | ≈ 15–40 $ | 15–40 $ sin AI Pro |

Con este dato, el brazo manual del piloto es el que haya: Gemini (2–3 al día) y DeepSeek/Perplexity. Se compara
la API contra cada fuente manual por separado usando `fuente_real`. Con unos 9 finalistas al día, 25 partidos
salen en ~3 días; con Gemini solo, en ~10.

## 7. Decisiones pendientes del usuario

1. Crear la clave de Gemini API con facturación y ponerla en `config/.env` como `GEMINI_API_KEY` (lo hace el usuario).
2. Tope de coste por partido y diario.
3. Confirmar 25 partidos y que hará Deep Research manual en todos ellos durante el piloto.
4. Si quiere un tercer brazo (Perplexity Sonar u OpenAI con búsqueda web). Recomendación: **no**; dos brazos
   bastan para responder la pregunta, y más brazos reparten una muestra ya pequeña.

## 8. Trabajo de implementación (cuando se apruebe)

1. `research_api.py` + `config/research_api.json` + `gemini_api` en `CANONICAL_SOURCES`.
2. `hour-batch-research-api` (dry-run, `--confirm-external`, topes, sidecar, ruta `pilot/` en sombra).
3. Que la auditoría pueda leer `pilot/` en modo solo informe, sin entrar en `accepted_reports` del cierre.
4. `tools/research_pilot_report.py` (métricas 1–4 y plantilla ciega para la 5).
5. Tests con respuestas de la API simuladas (sin red), siguiendo `test/test_research_text.py` y los tests de `odds_api`.
6. Botón en la consola y entrada en `docs/PREMATCH_STEPS_RUNBOOK.md` (solo en la fase B).
