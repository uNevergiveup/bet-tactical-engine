# Prompt para el front · Candidatos descartados por el cierre (2026-12-14)

Contexto: en Hull–Tottenham (1557512) la pantalla de picks mostraba «Jugador – Total de tiros (1+) → Van Hecke», propuesto por el motor y la preselección. El cierre lo había vetado porque Van Hecke no viajó (enfermo). Un pick descartado no se puede jugar y no debe verse en pantalla.

## Qué cambió en el backend (`picks-list --json`)

Cuando un partido tiene un **cierre vigente y válido**, `matches[].picks` ya **no incluye**:

- el candidato que el cierre vetó (NO BET o exploratorio sobre su `selection_id`; esa fila ya venía fusionada con la de la decisión final, la del prefinalista, la del motor y el ajuste de contexto);
- los candidatos del motor o de la preselección que el cierre no eligió;
- con un NO BET global (sin selección), todos los candidatos y la fila de la decisión final.

Esas filas pasan a dos campos nuevos **solo para backend o auditoría**:

- `matches[].descartados_cierre`: lista con la misma forma de pick, más `estado = "DESCARTADO_EN_CIERRE"`, `estado_original`, `motivo_descarte` (`VETADO_EN_CIERRE` | `NO_ELEGIDO_EN_CIERRE` | `VETO_GLOBAL_DEL_CIERRE`) y `motivo_cierre`.
- `matches[].veto_cierre`: `{decision, selection_id, motivos, refresh_id, analista}` si el cierre fue NO BET o exploratorio; si no, `null`.

Sin cierre, o con un cierre de formato inválido, no se descarta nada y los candidatos siguen en `picks` como antes. `decision_final`, `top_pick`, `otros_picks` y `counts` ya ignoran los descartados.

## Qué hacer en la consola

1. **No pintes `descartados_cierre`** en la lista de picks, ni en TOP, ni en trazabilidad, ni en el mejor del lote o del día. Pinta solo `picks`.
2. Si un partido queda sin picks vigentes, muestra «Sin pick: el cierre descartó los candidatos» y, si existe, el texto de `veto_cierre.motivos` en una línea (p. ej. «NO BET · Van Hecke fuera por enfermedad»).
3. Opcional, en una vista de auditoría o desarrollador, plegada por defecto: «Descartados por el cierre (N)». Muéstralos en gris, sin cuota destacada ni botón de jugar.
4. Retira cualquier lógica del front que mostrara un prefinalista o una propuesta del motor como pick cuando el partido ya tiene decisión final: ahora lo hace el backend.
