# Prompt para opencode (Ollama) — marcas en filas fusionadas

Copia todo lo que sigue a la sesión de opencode abierta en `/Users/antonio/Projects/bet-console`.

---

## Contexto

El motor (`/Users/antonio/Projects/bet-tactical-engine`, `bet_engine/ledger/picks_view.py`, función `_merge_same_selection`) ya no devuelve una fila por cada paso del flujo cuando son la misma selección. Antes, para un partido con NO BET, `picks-list --json` devolvía filas separadas `FINALISTA`, `PREFINALISTA`, `AJUSTE_LLM`, `AUTO_MOTOR` con el mismo `selection_id`. Ahora devuelve **una sola fila** (la de menor `orden`, normalmente `FINALISTA`) con dos campos nuevos:

- `tambien_como`: etiquetas legibles de las filas absorbidas, p. ej. `["Prefinalista", "Ajuste de contexto"]`.
- `tambien_como_tipos`: sus códigos, p. ej. `["PREFINALISTA", "AJUSTE_LLM"]`.

Solo se fusionan filas **vigentes** de los tipos `FINALISTA`, `PREFINALISTA`, `RESERVA`, `AUTO_MOTOR`, `AJUSTE_LLM`. `RESPALDO`, `SECUNDARIO`, `PIVOTE` y `PICK_LLM` no se fusionan nunca.

## Problema (regresión)

`web/src/Picks.tsx`, función `sameBet(m, p)` (~línea 953), marcaba a la vez todas las filas del partido con la misma `selection_id` (salvo `AJUSTE_LLM`). Como ahora esas filas ya no existen en `m.picks`, al marcar ✓/✗/∅ solo se guarda la marca de la fila visible (`pick_key = fixture|FINALISTA|selección`) y se pierde la trazabilidad de `PREFINALISTA`, `RESERVA` y `AUTO_MOTOR`, que antes recibían la misma marca en `pick_marks` (SQLite de la consola, `server/src/marks.ts`).

## Qué hay que hacer (solo front, el servidor no cambia)

1. `web/src/api.ts`, interfaz `Pick` (~línea 168): añadir
   ```ts
   /** Etiquetas y códigos de las filas del mismo partido y selección que se fusionaron en esta (motor, 2026-12-13). */
   tambien_como?: string[];
   tambien_como_tipos?: string[];
   ```
2. `web/src/Picks.tsx`, `sameBet` (~línea 953): además de las filas reales de `m.picks`, devolver una fila sintética por cada código de `p.tambien_como_tipos`, **excepto `AJUSTE_LLM`** (se mantiene la regla actual: es una medición, no se marca). La fila sintética es `{ ...p, tipo: <código>, tipo_label: <etiqueta de TYPES o el código>, tambien_como: undefined, tambien_como_tipos: undefined }`. Así `pickKey(m, q)` genera `fixture|PREFINALISTA|selección`, y `onMark`, `onDato` y `snapshot(m, q)` guardan una marca por cada tipo, igual que antes de la fusión. No dupliques filas que ya existan en `m.picks` (el `seen` con `pickKey` ya lo evita).
3. Lo mismo donde se lee una marca guardada para pintar el estado de la fila: la fila visible debe considerarse marcada si lo está su `pickKey`; no hace falta mirar las sintéticas. Revisa `unmarked` (~línea 840) y la recogida de borradores a confirmar (~línea 945): al confirmar, deben entrar también las claves de las filas sintéticas (usa `sameBet` o una función común), para que `POST /api/marks/confirm` confirme todas a la vez.
4. Mostrar en la fila las etiquetas de `tambien_como` como chips pequeños grises junto al `tipo_label` (por ejemplo «+ Prefinalista · Ajuste de contexto»), sin ocupar una línea nueva. Si el campo no viene (ledgers o motores antiguos), no se pinta nada.
5. Vista de histórico (`change`, ~línea 1478, ya agrupa por `fixture_id` + `snapshot.selection_id`): no requiere cambios; comprueba que sigue funcionando con las marcas antiguas y las nuevas.

## No tocar

- `server/` (marks, confirm, unlock): la API de marcas no cambia.
- Ninguna lógica de liquidación: la automática del motor (`settle-paper`) ya da el mismo resultado a todas las filas de la misma selección.

## Comprobación

1. `npm run build -w web` (o `tsc` del paquete `web`) sin errores de tipos.
2. Con un partido NO BET que tenga prefinalista, marca ✓: en `data/console.sqlite` deben aparecer dos claves, `fixture|FINALISTA|…` y `fixture|PREFINALISTA|…`, con el mismo resultado y `day`. Se puede comprobar con `npm run marks -w server -- list AAAA-MM-DD`.
3. Cambiar la marca a ✗ antes de confirmar actualiza las dos; confirmar las bloquea las dos.
