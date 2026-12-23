# Revisión del lote por un analista (2026-12-19)

Paso aditivo al final de cada lote: un analista ordena los tops de los partidos por **estabilidad** y el ledger
mide si acierta más el primero del motor (`pick_ranking`) o el del LLM. No cambia picks, stakes ni el ranking.

## Flujo (terminal, hoy)

```bash
.venv/bin/python tools/ledger_cli.py batch-review-prompt --packet-id <PACKET_ID> --out /ruta/revision_lote.md
```

Pega ese texto en el analista (el mismo lote a 2+ analistas para poder compararlos). Guarda su respuesta en un `.md`
(termina con un bloque ```json```) e impórtala:

```bash
.venv/bin/python tools/ledger_cli.py batch-review-import --packet-id <PACKET_ID> --file /ruta/respuesta.md --analista claude_code_sonnet
```

Analistas válidos: `claude_code_opus`, `claude_code_sonnet`, `claude_code_haiku` (Claude Code por modelo),
`claude_code` (sin modelo), `gemini_carbon`, `deepseek_api`. Reimportar el mismo analista sobre el mismo lote lo sustituye.

```bash
.venv/bin/python tools/ledger_cli.py batch-review-view --packet-id <PACKET_ID>
.venv/bin/python tools/ledger_cli.py batch-review-report
```

## Para el front (cuando se quiera pantalla)

Fuente: `bet_engine/ledger/batch_review.comparison_view(db, packet_id)`:

- `motor`: orden del motor `[{posicion, fixture_id, partido}]`.
- `analistas[]`: `{analista, etiqueta, orden[{posicion, fixture_id, estabilidad, rompe_si, posicion_motor}], coincide_con_motor, primero_coincide}`.
- `aviso`: `"Ranking del LLM = ranking del motor"` si todos coinciden (entonces no se pinta segunda lista).

Pantalla: dentro de cada lote, junto al ranking del motor. Coinciden → solo el aviso. Difieren → segunda lista por
analista con las subidas/bajadas y `rompe_si`. Además, el estado de `batch-review-report`: sin veredicto hasta
**30 lotes liquidados** (`SIN_DATOS_SUFICIENTES`); después `LLM_MEJOR`, `MOTOR_MEJOR` o `EMPATE`, y los casos en que
difieren los primeros (los que importan).
