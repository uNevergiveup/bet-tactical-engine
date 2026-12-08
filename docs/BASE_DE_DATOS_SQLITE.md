# Base de Datos del Proyecto: Guía Paso a Paso con SQLite (Capa 1 + Capa 2)

## 1. ¿Qué base de datos se usa y por qué?

El proyecto usa **SQLite** en un único archivo local: `outputs/ledger/ledger.sqlite` (esquema `1.4-ledger`).

Como ya conoces **SQL y MySQL**, el lenguaje es SQL estándar (`SELECT`, `WHERE`, `JOIN`, `GROUP BY`, `VIEW`, `UNIQUE`), pero **sin servidor**:
- **Cero instalación**: `sqlite3` ya viene en Python y en macOS (`/usr/bin/sqlite3`).
- **100 % offline y portable**: todo vive en `outputs/ledger/ledger.sqlite`.
- **Sincronización automática**:
  - **Capa 1 (`prematch_hour_batch.py`)**: `hour-batch-prepare`, `hour-batch-research`, `hour-batch-refresh` y `hour-batch-settle` guardan automáticamente en la BD.
  - **Capa 2 (`Phase1ApiClient` / `UnifiedApiClient`)**: cada lectura de API-Football consulta primero el índice en `api_cache_index` y registra automáticamente en la BD cada nueva caché o estadística de partido/jugador adquirida.

---

## 2. Tablas y vistas disponibles

### Capa 1 · Flujo comercial, partidos, cuotas, XI y resultados

| Tabla / Vista | Qué guarda |
|---|---|
| `runs` | Corridas de `outputs/discovery/` (`run_id`, ventana Madrid, política, conteos) |
| `fixtures` | Partidos descubiertos (`fixture_id`, `bwin_event_id`, liga, equipos, kickoff, árbitro, filtro) |
| `bwin_snapshots` | Capturas Bwin y catálogos (`txt_sha256`, `captured_at_utc`, total de selecciones) |
| `bwin_quotes` | Cuotas normalizadas por selección (`market_family`, `market_header_literal`, `selection_literal`, `odd`, liquidación) |
| `lineups` | Alineaciones confirmadas de cierre, formaciones y entrenadores |
| `lineup_players` | Titulares y suplentes de cada partido (`player_id`, `player_name`, `pos`, `grid`, dorsal) |
| `research_reports` | Auditoría de informes de Gemini Deep Research (`ACCEPTED`/`REJECTED`/`IGNORED`, `sha256`, extracto) |
| `shortlist_candidates` | Prefinalistas `PYTHON` y `LLM`, cuotas inicial/cierre, tesis y decisión de boleta |
| `observations` | Selecciones evaluadas de `cierre.json` + liquidaciones (`result`, `p_model`, `p_market_fair`, `ev_model`) |
| `llm_decisions` | Veredictos finales de `resultado_cierre_llm.md` y marcador final (`final_hg`, `final_ag`) |
| `v_resultados_completos` | Vista que cruza `shortlist_candidates` con `observations` y calcula `pnl_1u` |
| `v_partidos_resumen` | Vista por partido: liga, XI, entrenadores, informes Gemini, candidatos, decisión LLM y marcador |

### Capa 2 · Índice de caché API-Football y estadísticas históricas

| Tabla / Vista | Qué guarda |
|---|---|
| `api_cache_index` | Índice unificado de todas las cachés API (`phase1`, `legacy_generate_context`, `legacy_preselection`) con `endpoint`, `query`, `fixture_id`, `fetched_at_utc`, `file_path`, `file_sha256` |
| `api_fixture_stats` | Estadísticas por equipo y partido (`total_shots`, `shots_on_goal`, `corner_kicks`, `fouls`, `yellow_cards`, `ball_possession_pct`, `expected_goals`, etc.) |
| `api_player_stats` | Estadísticas por jugador y partido (`minutes`, `pos`, `shots_total`, `shots_on`, `fouls_committed`, `yellow_cards`, `goals_total`, `goals_assists`, `duels_won`, etc.) |
| `v_api_cache_resumen` | Resumen por `endpoint` y origen (`archivos`, `positivos`, `negativos`, `mb_en_disco`) |

---

## 3. Paso a paso para cargarla, consultarla y respaldarla

### Paso 1: Migrar histórico de corridas (Capa 1) y cachés API (Capa 2)

```bash
# Capa 1: corridas, partidos, cuotas Bwin, XI, Gemini, prefinalistas, cierres y liquidaciones
.venv/bin/python tools/ledger_cli.py ingest-all

# Capa 2: índice de cachés API-Football + estadísticas históricas de equipos y jugadores
.venv/bin/python tools/ledger_cli.py ingest-cache

# O todo junto en un solo comando:
.venv/bin/python tools/ledger_cli.py ingest-all --with-cache
```

*(Todos los comandos de ingesta son idempotentes: las re-ejecuciones saltan archivos sin cambios.)*

### Paso 2: Consultas rápidas desde Python

```bash
.venv/bin/python tools/ledger_cli.py query --view v_partidos_resumen --limit 20
.venv/bin/python tools/ledger_cli.py query --view v_resultados_completos --limit 25
.venv/bin/python tools/ledger_cli.py query --view v_api_cache_resumen --limit 30
.venv/bin/python tools/ledger_cli.py report --min-n 30
```

### Paso 3: Consultas SQL útiles desde `sqlite3` (terminal)

```bash
sqlite3 outputs/ledger/ledger.sqlite
```

```sql
.headers on
.mode column
.tables

-- 1. Ver últimos partidos con XI, entrenadores y decisión final
SELECT kickoff_madrid, match_name, league, home_coach, away_coach,
       gemini_reports_accepted, latest_llm_decision, final_hg, final_ag
FROM v_partidos_resumen
LIMIT 15;

-- 2. Consultar estadísticas históricas de un jugador desde API-Football
SELECT fixture_id, team_name, minutes, pos, shots_total, shots_on, fouls_committed, yellow_cards
FROM api_player_stats
WHERE player_name LIKE '%Cucurella%'
ORDER BY fixture_id DESC
LIMIT 15;

-- 3. Consultar córners, tiros y xG históricos de un equipo
SELECT fixture_id, team_name, corner_kicks, total_shots, shots_on_goal, fouls, expected_goals
FROM api_fixture_stats
WHERE team_name LIKE '%Real Madrid%'
ORDER BY fixture_id DESC
LIMIT 15;

-- 4. Verificar si una llamada a API-Football ya está en caché antes de consultar en vivo
SELECT endpoint, query, fetched_at_utc, results_count, file_path
FROM api_cache_index
WHERE fixture_id = 1570561
ORDER BY fetched_at_utc DESC;
```

Para salir: `.quit`.

### Paso 4: Abrirla con interfaz gráfica (estilo MySQL Workbench)

1. Instala **DB Browser for SQLite** (<https://sqlitebrowser.org/>), **DBeaver** o **TablePlus**.
2. Abre directamente el archivo: `outputs/ledger/ledger.sqlite` (sin host, puerto ni contraseña).

### Paso 5: Copia de seguridad verificable

```bash
.venv/bin/python tools/backup_ledger.py --dest ~/Backups/bet-tactical
```
