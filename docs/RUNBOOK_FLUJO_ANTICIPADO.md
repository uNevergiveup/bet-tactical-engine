# RUNBOOK — Flujo anticipado (D+1/D+2, solo Bwin, todos los mercados)

Lo ejecuta el usuario desde la raíz del repo. Todos los comandos se comprobaron con `--help` (sin red)
el 2026-12-04. `<RUN>` = carpeta `outputs/discovery/<fecha>_1500_0300_fase1_<UTC>`; `<PAQUETE>` =
`<RUN>/hour_batches/<fecha>_<HHMM>/packets/<id>`. Explorar todos los mercados **no** autoriza stake:
lo que no tiene modelo queda en el ledger como tier C. Props: stake 0 (`PROPS_EXPLORATORY_ONLY=True`).

## A. Antes de empezar (las 5 líneas de ahora)

```bash
mkdir -p outputs/backups
.venv/bin/python tools/backup_ledger.py --dest outputs/backups
test -f config/.env && echo "config/.env presente (lo carga config/constants.py)"
grep -n "SCRAPER_PATCH_VERSION =" scraper_bwin.py
.venv/bin/python tools/horizon_scan.py --plan-only --start-date 2026-12-05 --max-days 2
```

La 4.ª línea debe mostrar `5.7.17-column-header-picks-no-silent-discard` (parche sin commitear que
corrige los `extraction_errors` de las capturas del 3-dic). La 5.ª no usa red: revisa la estimación
de llamadas a API-Football (≈ 127/día, constantes PROVISIONAL) y los comandos que lanzará.

## B. Smoke test del scraper (1 partido, solo Bwin)

No hay bandera `--exhaustive`: el Paso 0(c) mostró que los topes del scraper abortan la captura en vez
de truncarla. El smoke test compara una captura nueva con la auditoría:

```bash
.venv/bin/python prematch_steps.py odds-capture --eval-dir <RUN> --fixture-id <FIXTURE_ID> --confirm-external
.venv/bin/python tools/scrape_coverage_audit.py --run-dir <RUN> --out /tmp/auditoria_smoke
```

Criterio: el partido no tiene `CAPTURA_CON_HUECOS` ni `FAMILIA_AUSENTE`, y los mercados son ≥ que en la
captura anterior (tabla del `.md`). Si aparecen `extraction_errors`, avisar y seguir solo con el
análisis (no con apuestas). Las categorías Jugadores/Tiros/Tarjetas de Bwin no se visitan (solo `Todo`).

## C. Horizonte (D+1, D+2)

```bash
.venv/bin/python tools/horizon_scan.py --execute --confirm-external --start-date 2026-12-05 --max-days 2 --max-api-calls 300
```

Encadena `phase1-run` → `phase1-list --show-run` → `hour-batch-prepare` en lotes de 15, 17, 19, 21 y
23:00. Se detiene en el primer día con candidatos de Nivel A (`--all-days` para seguir). Aborta antes de
pasarse de `--max-api-calls`. Resumen: `outputs/horizon/<UTC>/horizon_summary.md`. Los partidos antes
de las 15:00 quedan fuera de la ventana `normal`: para ellos, `phase1-run --date D --start 12:00
--end 03:00 --confirm-external` a mano (**verificar**: no probado en vivo con otra ventana).

## D. Tras cada `prepare` (sin red)

`prepare` ya ingiere lote, cuotas y observaciones (incluidas las `SIN_MODELO`) en el ledger. Por paquete:

```bash
.venv/bin/python tools/market_family_inventory.py --packet-dir <PAQUETE> --out <PAQUETE>
.venv/bin/python tools/prefinalist_sanity_report.py --packet-dir <PAQUETE>
```

Comprobar en `inventario_familias.md` que `fuera_de_lote` es 0 (todo lo capturado está en el lote) y
cuánto queda en `SIN_CLASIFICAR`. Leer `revision_prefinalistas.md`, incluidas las secciones de props
exploratorios y en vigilancia. Reingesta manual, si hiciera falta (idempotente):

```bash
.venv/bin/python tools/ledger_cli.py ingest-lote-observations --lote-json <PAQUETE>/lote.json
```

## E. ¿Tiene sentido un prefinalista?

Solo si cumple todo: (i) sin `EV_SOSPECHOSO`; (ii) devig verificable (sin `SIN_DEVIG`); (iii) n efectiva
≥ 10 (sin `MUESTRA_CHICA`); (iv) si lleva `SESGO_MODELO_FAVORECE_SELECCION`, divergencia < 3 pp;
(v) `lineup_risk` BAJO, MEDIO o DESCONOCIDO; (vi) sin `MERCADO_VISTO_UNA_VEZ` (la cuota existe en más de una captura).

Stake provisional (`prefinalistas_provisionales.json`, campo `timing`): no se espera al XI si eso cuesta cuota.

| `lineup_risk` | Stake | `timing` |
|---|---|---|
| BAJO o MEDIO | 100 % del motor | `APOSTAR_YA` |
| DESCONOCIDO (sin datos de descanso) | 50 % | `MITAD_O_ESPERAR_XI` |
| ALTO | 0 (va a `descartados`) | `ESPERAR_XI` |

Si sabes que la tesis depende de un jugador concreto (duda física, rumores de rotación), espera al XI aunque
el riesgo sea BAJO: el sistema no tiene datos de bajas. Una apuesta ya colocada conserva su cuota; que baje
después no la invalida (es CLV a favor). A T-75 solo se decide lo no colocado o un veto por el XI real.

Props: perfil `ESTABLE` y, como falta el ajuste por rival (`PROP_SIN_AJUSTE_RIVAL`), **solo observación**.
Regla de anulación (confirmada 2026-12-04): Bwin anula si el jugador **no arranca de titular**, aunque entre
después. Apostar antes del XI no arriesga perder por suplencia; el riesgo es la sustitución o lesión temprana
de un titular. Entre el 36 % y el 49 % de los props desaparecen minutos antes del partido.
Si ninguno cumple, no se apuesta: el lote queda igualmente registrado en el ledger.

## E2. Si apuestas temprano: regístralo

Cada vez que coloques una apuesta en Bwin antes del cierre, regístrala (el `selection_id` está en
`prefinalistas_provisionales.json` o en `boleta_ejecucion.json`):

```bash
.venv/bin/python tools/ledger_cli.py place-bet --fixture-id <FIXTURE_ID> --selection-id <SELECTION_ID> --odd 2.10 --stake-pct 1.0
```

A T-75 la boleta la muestra como `📌 YA COLOCADA`: se mantiene siempre, no se reevalúa por precio. Si la
cuota bajó, anota el CLV a favor. El consejo es solo sobre dinero nuevo: `NO_AÑADIR` (a la cuota actual ya
no hay valor), `PUEDES_COMPLETAR` (hasta el stake del motor) o `YA_COMPLETA`. Ver lo registrado y el CLV
acumulado (para saber si apostar temprano compensa):

```bash
.venv/bin/python tools/ledger_cli.py placed-bets
```

## F. Recapturas (solo Bwin, sin API-Football) a T-24 h, T-12 h y T-3 h

```bash
.venv/bin/python prematch_steps.py odds-capture --eval-dir <RUN> --fixture-id <FIXTURE_ID> --confirm-external
.venv/bin/python prematch_steps.py hour-batch-prepare --eval-dir <RUN> --hour <HH:MM> --date <D> --confirm-external
```

`prepare` también recaptura solo si la última captura tiene > 180 min. Para medir si apostar temprano
rinde (necesita ≥ 2 capturas por partido; hoy todas son < 12 h):

```bash
.venv/bin/python tools/ledger_cli.py lifecycle-report
```

## G. Día del partido, a T-75

```bash
.venv/bin/python prematch_steps.py hour-batch-refresh --eval-dir <RUN> --hour <HH:MM> --date <D> --shortlist <PAQUETE>/prefinalistas_quant_auto.json --confirm-external
```

Con el XI real se reevalúan los props `ROTA`, `INESTABLE` y `DESCONOCIDO`, y el stake provisional se
revisa. Cierre del LLM (`resultado_cierre_llm.md`, veto monótono) y validación:

```bash
.venv/bin/python prematch_steps.py check-cierre-decision --response <resultado_cierre_llm.md> --cierre-json <cierre.json> --fixture-id <FIXTURE_ID>
```

Después del partido:

```bash
.venv/bin/python prematch_steps.py hour-batch-settle --eval-dir <RUN> --hour <HH:MM> --date <D> --fixture-id <FIXTURE_ID> --confirm-external
.venv/bin/python tools/ledger_cli.py settle-paper
```

## H. Si algo falla

Los comandos largos (`phase1-run`, `hour-batch-*`, `odds-capture`, `stats-fetch`…) muestran en la terminal solo
los pasos, el estado de cada partido (✓ listo, … pendiente, ✗ error), los avisos y un resumen final con el
estado de la ejecución y **qué hacer** para cada pendiente. Todo el detalle técnico queda en
`outputs/logs/<fecha>/<hora>_<comando>.log` (la ruta sale al principio y al final). Para ver la salida
completa de siempre, añade `--verbose`. Historial de ejecuciones (queda en el ledger, tabla `command_runs`):

```bash
.venv/bin/python tools/ledger_cli.py runs
```


| Síntoma | Mirar |
|---|---|
| Faltan mercados o familias | `scrape_coverage_audit.py` → `CAPTURA_CON_HUECOS`, `FAMILIA_AUSENTE`; diagnóstico `prospective_trial/captures/<eid>/*.json` |
| El horizonte se para o aborta | `outputs/horizon/<UTC>/horizon_summary.md` (errores por hora, gasto de API) |
| Opciones que no llegan al ledger | `inventario_familias.md` → `fuera_de_lote`, `SIN_CLASIFICAR` |
| Candidatos raros | `revision_prefinalistas.md` → banderas por fila |
| `prepare` sin partidos en una hora | `NO_VERIFIED_FIXTURES_IN_HOUR`: normal en la rejilla de 2 h |
