# PROGRESO DEL PLAN
Rama: refactor/etapa2-fundamentos · Hash de partida: f1f074d5b44867dbadb556524b3bb82bd0932834 · Fecha: 2026-12-02
Archivos ajenos modificados: config/competition_registry.json (no tocar)

PASO 0 — Línea base — ESTADO: COMPLETO
Tests: runner oficial (tools/run_offline_tests.py) descubre 0 tests (discover desde raíz, test/ no es paquete). Runner equivalente (descubre en test/, mismo guard de outputs): tests 1284 / failures 23 / errors 55 / skipped 82 (fallos preexistentes). Lista de fallos guardada en scratchpad (baseline_fail.txt) para comparar.
Commit: sin commit

PASO 1 — Monotonía LLM — ESTADO: COMPLETO
Archivos: cierre_decision_schema.py, prematch_steps.py, prematch_hour_batch.py, test/test_cierre_decision_monotonic.py
Tests: nuevos 6 (OK) · test_auditoria_hour_batches_p0 OK
Criterio: CUMPLIDO · Commit: 126542e5
Discrepancias: ninguna (nota: tools/run_offline_tests.py descubre 0 tests; se usa runner equivalente)
(Paso 1 también: commit extra 8009c42e ajusta test_settle_embeds_llm_decision en test_prematch_hour_batch.py: el test hacía PICK sobre una selección NO_BET, ahora inválido por monotonía; se cambió a NO_BET.)

PASO 2 — Props 0.75% exploratorio — ESTADO: COMPLETO
Archivos: staking_and_policy.py, test_props_exploratory.py (nuevo, 2 tests), test_staking_and_anti_leak_policy.py, test_auditoria_hour_batches_p0.py (patch en 2 tests; el grep del plan no los encontraba pero usaban props)
Tests: suite equivalente 1292/23 fail/55 err (línea base 1284/23/55): sin fallos nuevos
Criterio: CUMPLIDO · Commit: d98233dd
Discrepancias: comprobado que blocks → authorized False y raw_kelly 0.0; ninguna otra

PASO 3 — Ledger SQLite — ESTADO: COMPLETO
Archivos: bet_engine/ledger/__init__.py, store.py, test/test_ledger_store.py (4 tests OK)
Criterio: CUMPLIDO (sin archivos nuevos en outputs/) · Commit: 606a2928
Discrepancias: ninguna

PASO 4 — ingest-cierre — ESTADO: COMPLETO
Archivos: tools/ledger_cli.py, test/test_ledger_cli.py (1 test OK)
Prueba real (cierre.json más reciente, db /tmp/ledger_prueba.sqlite): inserted=1, updated=0, skipped_no_selection_id=0, skipped_bad_odd=0; total comparisons del archivo = 1 → cuadra.
Criterio: CUMPLIDO · Commit: 6f04b448
Discrepancias: el script añade la raíz del repo a sys.path (el comando del plan no usa PYTHONPATH)

PASO 5 — ingest-settlement — ESTADO: COMPLETO
Claves reales de settle_selection_record usadas: status ("SETTLED"|"NOT_SUPPORTED"), outcome (True|False|"PUSH"|"NOT_SUPPORTED"); del documento: fixture_id, settled_at_utc, llm_decision{status,decision_block{decision,selection_id,stake_pct,ratifies_quant_decision}}, selections[].selection_id
Mapeo: True→1, False→0, PUSH→None/VOID, NOT_SUPPORTED→None/NOT_SUPPORTED
Archivos: tools/ledger_cli.py, test/test_ledger_cli.py (2 tests OK)
Criterio: CUMPLIDO · Commit: 19f08845

PASO 5 — ingest-settlement — ESTADO: COMPLETO
Claves reales de settle_selection_record usadas: status ("SETTLED"|"NOT_SUPPORTED"), outcome (True|False|"PUSH"|"NOT_SUPPORTED"); del documento: fixture_id, settled_at_utc, llm_decision{status,decision_block{decision,selection_id,stake_pct,ratifies_quant_decision}}, selections[].selection_id
Mapeo: True→1, False→0, PUSH→None/VOID, NOT_SUPPORTED→None/NOT_SUPPORTED
Archivos: tools/ledger_cli.py, test/test_ledger_cli.py (2 tests OK)
Criterio: CUMPLIDO · Commit: 9cb875ba

PASO 6 — report — ESTADO: COMPLETO
Archivos: bet_engine/ledger/metrics.py, tools/ledger_cli.py, test/test_ledger_metrics.py (6 tests OK)
Criterio: CUMPLIDO (report sobre /tmp/ledger_prueba.sqlite: n=0 sin excepciones) · Commit: a694c25a

PASO 7 — IC bootstrap Brier — ESTADO: COMPLETO
Archivos: tools/generate_calibration_artifact.py, config/calibration/goals_ft_domestic_league.json (regenerado), test/test_calibration_ci.py (3 OK)
Reproducido n=2197, Brier 0.236105. brier_improvement_mean=0.005896, ci95=[0.001996, 0.009695] → ci95_low > 0.
Diff del artefacto: solo generated_utc y 3 claves nuevas. Suite equivalente 1307/23/55 sin fallos nuevos.
Criterio: CUMPLIDO · Commit: 774db29d

PASO 8 — Diagnóstico sesgo local — ESTADO: COMPLETO
Archivos: tools/diagnose_home_bias.py, test/test_diagnose_home_bias.py (1 OK), audit/diagnostico_sesgo_local/diagnostico.json
fh=1.0978 fa=0.9853 (n_fit=1098, n_eval=1099; mitad evaluación):
  p_home   original: pred 0.4093 obs 0.4704 Brier 0.23995 LL 0.67194 ECE 0.06273 | recalculada: pred 0.4493 Brier 0.23645 LL 0.66495 ECE 0.02923
  p_over25 original: pred 0.5548 obs 0.5996 Brier 0.23371 LL 0.65977 ECE 0.04691 | recalculada: pred 0.5833 Brier 0.23178 LL 0.65580 ECE 0.02259
Criterio: CUMPLIDO · Commit: e71ea21b
Pregunta pendiente: ¿aplicar el factor de sesgo local en distributions.py (invalida code_hashes del artefacto; requiere tu OK)?

PASO 9 — Backup — ESTADO: COMPLETO
Archivos: tools/backup_ledger.py, test/test_backup_ledger.py (3 OK). Prueba real en /tmp/bk_prueba: 11 archivos, manifiesto sin .env ni discovery.
Criterio: CUMPLIDO · Commit: 7d4fe2d3

PASO 10 — Envoltorio CLI de investigación — ESTADO: OMITIDO (requiere decisión del usuario)
Pregunta pendiente: ¿qué CLI usar (codex/gemini) y sus términos permiten el modo no interactivo?

PASO 11 — Documentación — ESTADO: COMPLETO
Archivos: CLAUDE.md, AGENTS.md (solo líneas añadidas), docs/LEDGER_Y_CLV.md (35 líneas)
Criterio: CUMPLIDO · Commit: 48565292
