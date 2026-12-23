"""Ledger SQLite (Capa 1 completa): base de datos relacional del proyecto con tablas
dedicadas para corridas, partidos, capturas/cuotas Bwin, alineaciones, informes de
investigación, prefinalistas, observaciones modelo-vs-mercado y decisiones LLM/liquidaciones.

Solo biblioteca estándar (`sqlite3`). Todas las funciones reciben `db_path` explícito;
`default_db_path(root)` resuelve `<root>/outputs/ledger/ledger.sqlite`.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from bet_engine.ledger import artifact_store

SCHEMA_VERSION = "1.8-ledger"

_COLUMNS = (
    "fixture_id", "selection_id", "bwin_event_id", "league_id", "kickoff_utc", "market_family",
    "canonical_key", "market_header_literal", "selection_literal", "odd_open", "odd_open_utc",
    "odd_last", "odd_last_utc", "p_model_raw", "p_model_eff", "p_market_fair_open",
    "p_market_fair_last", "p_shadow_local_bias", "ev_model", "evaluation_lane", "bet_authorized", "stake_pct",
    "llm_decision", "llm_stake_pct", "llm_ratifies", "source_cierre_sha256", "result",
    "settlement_status", "settled_utc",
    "tier", "source_stage", "blocking_reasons", "raw_sample_n", "effective_sample_n",
    "calibration_level", "packet_id", "plausibility_flag", "hours_to_kickoff_open",
)

# Columnas que una actualización sí puede tocar (nunca odd_open*, p_market_fair_open).
# Incluye `source_stage`: `ingest_cierre_doc` siempre lo manda como 'cierre', así que una fila
# que la ingesta de `lote.json` creó primero como 'prepare' queda marcada 'cierre' en cuanto
# llega el cierre real (Paso 2, docs/PLAN_CORRECCION_FLUJO.md), que es justo lo que activa la
# protección de `upsert_lote_observation` contra reingestas posteriores del lote.
_UPDATE_COLUMNS = (
    "odd_last", "odd_last_utc", "p_market_fair_last", "p_shadow_local_bias", "p_model_raw", "p_model_eff", "ev_model",
    "evaluation_lane", "bet_authorized", "stake_pct", "source_cierre_sha256", "source_stage",
)

# Columnas que escribe/actualiza `upsert_lote_observation` (ingesta de `lote.json`, Paso 2 de
# docs/PLAN_CORRECCION_FLUJO.md) cuando la fila ya existe y NO es `source_stage='cierre'`.
# Nunca toca odd_open*/p_market_fair_open/market_family/canonical_key (se fijan solo al insertar).
_LOTE_REFRESH_COLUMNS = (
    "odd_last", "odd_last_utc", "p_model_raw", "p_model_eff", "ev_model", "evaluation_lane",
    "bet_authorized", "stake_pct", "blocking_reasons", "raw_sample_n", "effective_sample_n",
    "calibration_level", "tier", "plausibility_flag",
)

# Columnas "de cierre" que `upsert_lote_observation` nunca sobrescribe si ya están pobladas
# (regla de no pisar del Paso 2: una fila liquidada por `ingest_cierre_doc` no se degrada).
_CIERRE_OWNED_COLUMNS = (
    "llm_decision", "llm_stake_pct", "llm_ratifies", "result", "settlement_status", "settled_utc",
    "odd_open", "odd_open_utc", "p_market_fair_open", "hours_to_kickoff_open",
)

_OBS_COLUMN_TYPES = (
    ("bwin_event_id", "TEXT"),
    ("league_id", "INTEGER"),
    ("kickoff_utc", "TEXT"),
    ("market_family", "TEXT"),
    ("canonical_key", "TEXT"),
    ("market_header_literal", "TEXT"),
    ("selection_literal", "TEXT"),
    ("odd_open", "REAL"),
    ("odd_open_utc", "TEXT"),
    ("odd_last", "REAL"),
    ("odd_last_utc", "TEXT"),
    ("p_model_raw", "REAL"),
    ("p_model_eff", "REAL"),
    ("p_market_fair_open", "REAL"),
    ("p_market_fair_last", "REAL"),
    ("p_shadow_local_bias", "REAL"),
    ("ev_model", "REAL"),
    ("evaluation_lane", "TEXT"),
    ("bet_authorized", "INTEGER"),
    ("stake_pct", "REAL"),
    ("llm_decision", "TEXT"),
    ("llm_stake_pct", "REAL"),
    ("llm_ratifies", "INTEGER"),
    ("source_cierre_sha256", "TEXT"),
    ("result", "INTEGER"),
    ("settlement_status", "TEXT"),
    ("settled_utc", "TEXT"),
    # Esquema 1.5 (Paso 2, docs/PLAN_CORRECCION_FLUJO.md): observaciones "paper" de TODAS las
    # opciones del lote, no solo las que llegan a cierre. Migración aditiva (ADD COLUMN).
    ("tier", "TEXT"),
    ("source_stage", "TEXT"),
    ("blocking_reasons", "TEXT"),
    ("raw_sample_n", "REAL"),
    ("effective_sample_n", "REAL"),
    ("calibration_level", "TEXT"),
    ("packet_id", "TEXT"),
    ("plausibility_flag", "TEXT"),
    # Esquema 1.7 (Paso 2, docs/PLAN_FLUJO_ANTICIPADO.md): horas entre la primera cuota registrada
    # (odd_open_utc) y el kickoff, para medir si apostar temprano rinde más. Solo se fija al insertar.
    ("hours_to_kickoff_open", "REAL"),
)

_CANDIDATE_COLUMNS = (
    "packet_id", "origin", "fixture_id", "selection_id", "bwin_event_id", "eval_dir",
    "hour_madrid", "kickoff_madrid", "competition", "match_name", "role", "market_family",
    "market_header_literal", "selection_literal", "odd_initial", "odd_close", "min_odd",
    "ev_model", "p_model", "requires_confirmed_xi", "case_for", "lineup_condition",
    "cierre_status", "effective_lineup_mode", "quant_decision", "allocation_decision",
    "stake_pct_bank", "source_file", "created_at_utc", "updated_at_utc", "analyst", "analyst_origin",
    "research_need", "research_reason",
)

_CANDIDATE_UPDATE_COLUMNS = (
    "bwin_event_id", "eval_dir", "hour_madrid", "kickoff_madrid", "competition", "match_name",
    "role", "market_family", "market_header_literal", "selection_literal", "odd_initial",
    "odd_close", "min_odd", "ev_model", "p_model", "requires_confirmed_xi", "case_for",
    "lineup_condition", "cierre_status", "effective_lineup_mode", "quant_decision",
    "allocation_decision", "stake_pct_bank", "source_file", "updated_at_utc", "analyst", "analyst_origin",
    "research_need", "research_reason",
)

_RUN_COLUMNS = (
    "run_id", "eval_dir", "window_start_madrid", "window_end_madrid", "policy",
    "generated_at_utc", "source_sha256", "fixtures_total", "eligible_count",
    "review_count", "excluded_count", "updated_at_utc",
)

_FIXTURE_COLUMNS = (
    "fixture_id", "run_id", "bwin_event_id", "bwin_url", "identity_status",
    "home", "home_id", "away", "away_id", "country", "league", "league_id",
    "season", "round", "kickoff_madrid", "kickoff_utc", "status", "filter_status",
    "filter_reason", "referee", "venue", "city", "gender", "category_level", "updated_at_utc",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    eval_dir TEXT NOT NULL,
    window_start_madrid TEXT,
    window_end_madrid TEXT,
    policy TEXT,
    generated_at_utc TEXT,
    source_sha256 TEXT,
    fixtures_total INTEGER,
    eligible_count INTEGER,
    review_count INTEGER,
    excluded_count INTEGER,
    updated_at_utc TEXT
);
CREATE TABLE IF NOT EXISTS fixtures (
    fixture_id INTEGER PRIMARY KEY,
    run_id TEXT,
    bwin_event_id TEXT,
    bwin_url TEXT,
    identity_status TEXT,
    home TEXT,
    home_id INTEGER,
    away TEXT,
    away_id INTEGER,
    country TEXT,
    league TEXT,
    league_id INTEGER,
    season INTEGER,
    round TEXT,
    kickoff_madrid TEXT,
    kickoff_utc TEXT,
    status TEXT,
    filter_status TEXT,
    filter_reason TEXT,
    referee TEXT,
    venue TEXT,
    city TEXT,
    gender TEXT,
    category_level TEXT,
    updated_at_utc TEXT
);
CREATE TABLE IF NOT EXISTS bwin_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fixture_id INTEGER NOT NULL,
    bwin_event_id TEXT,
    packet_id TEXT,
    stage TEXT,
    captured_at_utc TEXT,
    txt_path TEXT,
    txt_sha256 TEXT NOT NULL,
    catalog_path TEXT,
    total_selections INTEGER,
    all_markets_view_status TEXT,
    price_status TEXT,
    UNIQUE(fixture_id, txt_sha256)
);
CREATE TABLE IF NOT EXISTS bwin_quotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_sha256 TEXT NOT NULL,
    fixture_id INTEGER NOT NULL,
    bwin_event_id TEXT,
    selection_id TEXT NOT NULL,
    market_family TEXT,
    canonical_key TEXT,
    market_header_literal TEXT,
    selection_literal TEXT,
    direction TEXT,
    line TEXT,
    odd REAL,
    commercial_coverage TEXT,
    settlement_status TEXT,
    settlement_provider TEXT,
    UNIQUE(snapshot_sha256, selection_id)
);
CREATE TABLE IF NOT EXISTS lineups (
    fixture_id INTEGER PRIMARY KEY,
    bwin_event_id TEXT,
    refreshed_at_utc TEXT,
    lineup_status TEXT,
    confirmed_complete_22 INTEGER,
    home_formation TEXT,
    away_formation TEXT,
    home_coach TEXT,
    away_coach TEXT,
    source_path TEXT,
    source_sha256 TEXT
);
CREATE TABLE IF NOT EXISTS lineup_players (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fixture_id INTEGER NOT NULL,
    side TEXT NOT NULL,
    role TEXT NOT NULL,
    player_id INTEGER,
    player_name TEXT NOT NULL,
    pos TEXT,
    grid TEXT,
    shirt_number INTEGER,
    UNIQUE(fixture_id, side, player_name, role)
);
CREATE TABLE IF NOT EXISTS research_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fixture_id INTEGER NOT NULL,
    bwin_event_id TEXT,
    source TEXT NOT NULL,
    audit_status TEXT NOT NULL,
    reason TEXT,
    identity_binding TEXT,
    cutoff_utc TEXT,
    generated_utc TEXT,
    timestamp_status TEXT,
    citation_count INTEGER,
    has_source_registry INTEGER,
    file_path TEXT,
    sha256 TEXT,
    excerpt TEXT,
    UNIQUE(fixture_id, source, file_path)
);
CREATE TABLE IF NOT EXISTS llm_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fixture_id INTEGER NOT NULL,
    refresh_id TEXT NOT NULL,
    decision TEXT,
    selection_id TEXT,
    stake_pct REAL,
    ratifies_quant_decision INTEGER,
    veto_reasons_json TEXT,
    validation_status TEXT,
    final_hg INTEGER,
    final_ag INTEGER,
    match_status TEXT,
    settled_at_utc TEXT,
    response_path TEXT,
    response_sha256 TEXT,
    analyst TEXT,
    analyst_origin TEXT,
    UNIQUE(fixture_id, refresh_id)
);
CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fixture_id INTEGER NOT NULL,
    selection_id TEXT NOT NULL,
    bwin_event_id TEXT,
    league_id INTEGER,
    kickoff_utc TEXT,
    market_family TEXT,
    canonical_key TEXT,
    market_header_literal TEXT,
    selection_literal TEXT,
    odd_open REAL,
    odd_open_utc TEXT,
    odd_last REAL,
    odd_last_utc TEXT,
    p_model_raw REAL,
    p_model_eff REAL,
    p_market_fair_open REAL,
    p_market_fair_last REAL,
    p_shadow_local_bias REAL,
    ev_model REAL,
    evaluation_lane TEXT,
    bet_authorized INTEGER,
    stake_pct REAL,
    llm_decision TEXT,
    llm_stake_pct REAL,
    llm_ratifies INTEGER,
    source_cierre_sha256 TEXT,
    result INTEGER,
    settlement_status TEXT,
    settled_utc TEXT,
    tier TEXT,
    source_stage TEXT,
    blocking_reasons TEXT,
    raw_sample_n REAL,
    effective_sample_n REAL,
    calibration_level TEXT,
    packet_id TEXT,
    plausibility_flag TEXT,
    UNIQUE(fixture_id, selection_id)
);
CREATE TABLE IF NOT EXISTS shortlist_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    packet_id TEXT NOT NULL,
    origin TEXT NOT NULL,
    fixture_id INTEGER NOT NULL,
    selection_id TEXT NOT NULL,
    bwin_event_id TEXT,
    eval_dir TEXT,
    hour_madrid TEXT,
    kickoff_madrid TEXT,
    competition TEXT,
    match_name TEXT,
    role TEXT,
    market_family TEXT,
    market_header_literal TEXT,
    selection_literal TEXT,
    odd_initial REAL,
    odd_close REAL,
    min_odd REAL,
    ev_model REAL,
    p_model REAL,
    requires_confirmed_xi INTEGER,
    case_for TEXT,
    lineup_condition TEXT,
    cierre_status TEXT,
    effective_lineup_mode TEXT,
    quant_decision TEXT,
    allocation_decision TEXT,
    stake_pct_bank REAL,
    source_file TEXT,
    created_at_utc TEXT,
    updated_at_utc TEXT,
    analyst TEXT,
    analyst_origin TEXT,
    research_need TEXT,
    research_reason TEXT,
    UNIQUE(packet_id, origin, fixture_id, selection_id)
);
CREATE TABLE IF NOT EXISTS api_cache_index (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cache_key TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    query TEXT NOT NULL,
    params_json TEXT,
    fixture_id INTEGER,
    team_id INTEGER,
    league_id INTEGER,
    season INTEGER,
    fetched_at_utc TEXT NOT NULL,
    ttl_seconds INTEGER,
    completeness TEXT,
    cache_kind TEXT,
    results_count INTEGER,
    file_path TEXT NOT NULL UNIQUE,
    file_sha256 TEXT NOT NULL,
    payload_sha256 TEXT,
    bytes INTEGER
);
CREATE TABLE IF NOT EXISTS api_fixture_stats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fixture_id INTEGER NOT NULL,
    team_id INTEGER NOT NULL,
    team_name TEXT,
    shots_on_goal INTEGER,
    shots_off_goal INTEGER,
    total_shots INTEGER,
    blocked_shots INTEGER,
    shots_insidebox INTEGER,
    shots_outsidebox INTEGER,
    fouls INTEGER,
    corner_kicks INTEGER,
    offsides INTEGER,
    ball_possession_pct INTEGER,
    yellow_cards INTEGER,
    red_cards INTEGER,
    goalkeeper_saves INTEGER,
    total_passes INTEGER,
    passes_accurate INTEGER,
    passes_pct INTEGER,
    expected_goals REAL,
    source_sha256 TEXT,
    fetched_at_utc TEXT,
    UNIQUE(fixture_id, team_id)
);
CREATE TABLE IF NOT EXISTS api_player_stats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fixture_id INTEGER NOT NULL,
    team_id INTEGER NOT NULL,
    team_name TEXT,
    player_id INTEGER NOT NULL,
    player_name TEXT NOT NULL,
    minutes INTEGER,
    shirt_number INTEGER,
    pos TEXT,
    substitute INTEGER,
    captain INTEGER,
    rating REAL,
    shots_total INTEGER,
    shots_on INTEGER,
    goals_total INTEGER,
    goals_assists INTEGER,
    passes_total INTEGER,
    passes_key INTEGER,
    tackles_total INTEGER,
    duels_total INTEGER,
    duels_won INTEGER,
    fouls_drawn INTEGER,
    fouls_committed INTEGER,
    yellow_cards INTEGER,
    red_cards INTEGER,
    source_sha256 TEXT,
    fetched_at_utc TEXT,
    UNIQUE(fixture_id, team_id, player_id)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX IF NOT EXISTS idx_shortlist_fixture_sel
    ON shortlist_candidates(fixture_id, selection_id);
CREATE INDEX IF NOT EXISTS idx_shortlist_kickoff
    ON shortlist_candidates(kickoff_madrid);
CREATE INDEX IF NOT EXISTS idx_fixtures_kickoff
    ON fixtures(kickoff_madrid);
CREATE INDEX IF NOT EXISTS idx_bwin_snapshots_fixture
    ON bwin_snapshots(fixture_id);
CREATE INDEX IF NOT EXISTS idx_bwin_quotes_fixture
    ON bwin_quotes(fixture_id, market_family);
CREATE INDEX IF NOT EXISTS idx_lineup_players_fixture
    ON lineup_players(fixture_id, side);
CREATE INDEX IF NOT EXISTS idx_research_fixture
    ON research_reports(fixture_id, audit_status);
CREATE INDEX IF NOT EXISTS idx_llm_decisions_fixture
    ON llm_decisions(fixture_id);
CREATE INDEX IF NOT EXISTS idx_api_cache_lookup
    ON api_cache_index(endpoint, query, fetched_at_utc DESC);
CREATE INDEX IF NOT EXISTS idx_api_cache_key
    ON api_cache_index(cache_key, fetched_at_utc DESC);
CREATE INDEX IF NOT EXISTS idx_api_cache_fixture
    ON api_cache_index(fixture_id);
CREATE INDEX IF NOT EXISTS idx_api_fixture_stats_team
    ON api_fixture_stats(team_id, fixture_id);
CREATE INDEX IF NOT EXISTS idx_api_player_stats_player
    ON api_player_stats(player_id, fixture_id);
CREATE INDEX IF NOT EXISTS idx_api_player_stats_name
    ON api_player_stats(player_name);
"""

_VIEW_SQL = """
DROP VIEW IF EXISTS v_resultados_completos;
CREATE VIEW v_resultados_completos AS
SELECT
    sc.id AS candidate_row_id,
    sc.packet_id,
    -- P6 (auditoría 2026-12-06): repetir prepare en la misma hora crea otro paquete con los mismos
    -- candidatos; para medir acierto o ROI filtra es_ultimo_paquete = 1 y no cuentes dos veces.
    CASE WHEN sc.id = (SELECT MAX(sc2.id) FROM shortlist_candidates sc2
                       WHERE sc2.origin = sc.origin AND sc2.fixture_id = sc.fixture_id
                         AND sc2.selection_id = sc.selection_id) THEN 1 ELSE 0 END AS es_ultimo_paquete,
    sc.origin,
    sc.role,
    sc.kickoff_madrid,
    sc.competition,
    sc.match_name,
    sc.fixture_id,
    sc.bwin_event_id,
    sc.selection_id,
    sc.market_family,
    sc.market_header_literal,
    sc.selection_literal,
    sc.odd_initial,
    COALESCE(sc.odd_close, obs.odd_last) AS odd_close,
    obs.odd_open,
    obs.odd_last,
    sc.min_odd,
    COALESCE(obs.p_model_eff, sc.p_model) AS p_model,
    obs.p_market_fair_open,
    obs.p_market_fair_last,
    COALESCE(obs.ev_model, sc.ev_model) AS ev_model,
    obs.evaluation_lane,
    obs.bet_authorized,
    sc.quant_decision,
    sc.allocation_decision,
    COALESCE(obs.stake_pct, sc.stake_pct_bank) AS stake_pct,
    sc.cierre_status,
    obs.llm_decision,
    obs.llm_stake_pct,
    obs.llm_ratifies,
    obs.result,
    obs.settlement_status,
    obs.settled_utc,
    CASE
        WHEN obs.result = 1 THEN ROUND(COALESCE(obs.odd_open, sc.odd_initial) - 1.0, 4)
        WHEN obs.result = 0 THEN -1.0
        WHEN obs.settlement_status = 'VOID' THEN 0.0
        ELSE NULL
    END AS pnl_1u,
    sc.case_for,
    sc.lineup_condition,
    sc.source_file,
    sc.updated_at_utc
FROM shortlist_candidates sc
LEFT JOIN observations obs
    ON obs.fixture_id = sc.fixture_id AND obs.selection_id = sc.selection_id
ORDER BY sc.kickoff_madrid DESC, sc.id DESC;

DROP VIEW IF EXISTS v_partidos_resumen;
CREATE VIEW v_partidos_resumen AS
SELECT
    f.fixture_id,
    f.bwin_event_id,
    f.kickoff_madrid,
    f.country,
    f.league,
    f.home || ' vs ' || f.away AS match_name,
    f.filter_status,
    f.identity_status,
    f.referee,
    l.lineup_status,
    l.confirmed_complete_22,
    l.home_formation,
    l.away_formation,
    l.home_coach,
    l.away_coach,
    (SELECT COUNT(*) FROM bwin_snapshots bs WHERE bs.fixture_id = f.fixture_id) AS bwin_snapshots_count,
    (SELECT MAX(bs.total_selections) FROM bwin_snapshots bs WHERE bs.fixture_id = f.fixture_id) AS max_bwin_selections,
    (SELECT COUNT(*) FROM research_reports rr WHERE rr.fixture_id = f.fixture_id AND rr.audit_status = 'ACCEPTED') AS gemini_reports_accepted,
    (SELECT COUNT(DISTINCT sc.selection_id) FROM shortlist_candidates sc WHERE sc.fixture_id = f.fixture_id AND sc.origin = 'PYTHON') AS python_candidates,
    (SELECT COUNT(DISTINCT sc.selection_id) FROM shortlist_candidates sc WHERE sc.fixture_id = f.fixture_id AND sc.origin = 'LLM') AS llm_candidates,
    (SELECT ld.decision FROM llm_decisions ld WHERE ld.fixture_id = f.fixture_id ORDER BY ld.id DESC LIMIT 1) AS latest_llm_decision,
    (SELECT ld.stake_pct FROM llm_decisions ld WHERE ld.fixture_id = f.fixture_id ORDER BY ld.id DESC LIMIT 1) AS latest_llm_stake_pct,
    (SELECT ld.final_hg FROM llm_decisions ld WHERE ld.fixture_id = f.fixture_id ORDER BY ld.id DESC LIMIT 1) AS final_hg,
    (SELECT ld.final_ag FROM llm_decisions ld WHERE ld.fixture_id = f.fixture_id ORDER BY ld.id DESC LIMIT 1) AS final_ag,
    f.run_id
FROM fixtures f
LEFT JOIN lineups l ON l.fixture_id = f.fixture_id
ORDER BY f.kickoff_madrid DESC, f.fixture_id DESC;

DROP VIEW IF EXISTS v_api_cache_resumen;
CREATE VIEW v_api_cache_resumen AS
SELECT
    endpoint,
    source_kind,
    COUNT(*) AS archivos,
    SUM(CASE WHEN cache_kind = 'positive' THEN 1 ELSE 0 END) AS positivos,
    SUM(CASE WHEN cache_kind = 'negative' THEN 1 ELSE 0 END) AS negativos,
    MIN(fetched_at_utc) AS primera_captura,
    MAX(fetched_at_utc) AS ultima_captura,
    ROUND(COALESCE(SUM(bytes), 0) / 1048576.0, 2) AS mb_en_disco
FROM api_cache_index
GROUP BY endpoint, source_kind
ORDER BY archivos DESC, endpoint ASC;
"""


def default_db_path(root: Path | str | None = None) -> Path:
    """Ruta por defecto `<raíz>/outputs/ledger/ledger.sqlite`."""
    base = Path(root) if root is not None else Path(__file__).resolve().parents[2]
    return base / "outputs" / "ledger" / "ledger.sqlite"


def _connect(db_path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def get_fixture_league_id(db_path: Path | str, fixture_id: int) -> int | None:
    """`league_id` ya conocido para un fixture en la tabla `fixtures` del ledger, o None si el
    fixture no está (todavía) sincronizado. Usado por la ingesta de `lote.json` (Paso 2), cuyos
    fixtures no traen `league_id` en el nivel superior (docs/PLAN_CORRECCION_FLUJO.md, 0.a)."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        row = conn.execute("SELECT league_id FROM fixtures WHERE fixture_id = ?", (fixture_id,)).fetchone()
    return row["league_id"] if row and row["league_id"] is not None else None


def init_db(db_path: Path | str) -> None:
    """Crea carpeta padre, tablas, índices, vistas y `meta`; idempotente."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(_connect(path)) as conn:
        conn.executescript(_SCHEMA)
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(observations)")}
        for col_name, col_type in _OBS_COLUMN_TYPES:
            if col_name not in cols:
                conn.execute(f"ALTER TABLE observations ADD COLUMN {col_name} {col_type}")
        # Migración aditiva (2026-12-14): quién analizó cada prefinalista y cada cierre
        # (`bet_engine/analytics/analyst_mark.py`).
        for table in ("shortlist_candidates", "llm_decisions"):
            have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            for col_name in ("analyst", "analyst_origin"):
                if col_name not in have:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} TEXT")
        # Migración aditiva (2026-12-21): etiqueta de necesidad de research y su motivo por candidato
        # (columnas opcionales; las filas anteriores quedan en NULL).
        have = {r["name"] for r in conn.execute("PRAGMA table_info(shortlist_candidates)")}
        for col_name in ("research_need", "research_reason"):
            if col_name not in have:
                conn.execute(f"ALTER TABLE shortlist_candidates ADD COLUMN {col_name} TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_obs_kickoff ON observations(kickoff_utc)")
        # 2026-12-18: contenido de informes, cierres y marcadores (`artifact_store`), para poder
        # comprimir las corridas viejas sin que el back deje de leerlos.
        artifact_store.ensure(conn)
        conn.executescript(_VIEW_SQL)
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
        conn.commit()


def upsert_run(db_path: Path | str, row: dict[str, Any]) -> str:
    """Inserta o actualiza una corrida en `runs`."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        existing = conn.execute("SELECT run_id FROM runs WHERE run_id = ?", (row["run_id"],)).fetchone()
        values = {c: row.get(c) for c in _RUN_COLUMNS}
        if existing is None:
            cols = ", ".join(values)
            marks = ", ".join("?" for _ in values)
            conn.execute(f"INSERT INTO runs ({cols}) VALUES ({marks})", tuple(values.values()))
            status = "inserted"
        else:
            upd = [c for c in _RUN_COLUMNS if c != "run_id"]
            sets = ", ".join(f"{c} = ?" for c in upd)
            conn.execute(
                f"UPDATE runs SET {sets} WHERE run_id = ?",
                tuple(values[c] for c in upd) + (row["run_id"],),
            )
            status = "updated"
        conn.commit()
    return status


def upsert_fixtures_batch(db_path: Path | str, rows: list[dict[str, Any]]) -> dict[str, int]:
    """Inserta o actualiza en lote registros de `fixtures` preservando campos Bwin ya conocidos."""
    init_db(db_path)
    counters = {"inserted": 0, "updated": 0}
    if not rows:
        return counters
    with closing(_connect(db_path)) as conn:
        for row in rows:
            fid = row["fixture_id"]
            existing = conn.execute("SELECT * FROM fixtures WHERE fixture_id = ?", (fid,)).fetchone()
            if existing is None:
                values = {c: row.get(c) for c in _FIXTURE_COLUMNS}
                cols = ", ".join(values)
                marks = ", ".join("?" for _ in values)
                conn.execute(f"INSERT INTO fixtures ({cols}) VALUES ({marks})", tuple(values.values()))
                counters["inserted"] += 1
            else:
                upd = [c for c in _FIXTURE_COLUMNS if c != "fixture_id"]
                merged = {
                    c: (row.get(c) if row.get(c) is not None else existing[c])
                    for c in upd
                }
                sets = ", ".join(f"{c} = ?" for c in upd)
                conn.execute(
                    f"UPDATE fixtures SET {sets} WHERE fixture_id = ?",
                    tuple(merged[c] for c in upd) + (fid,),
                )
                counters["updated"] += 1
        conn.commit()
    return counters


def upsert_bwin_snapshot(
    db_path: Path | str,
    snapshot: dict[str, Any],
    quotes: list[dict[str, Any]] | None = None,
) -> dict[str, int]:
    """Registra una captura Bwin y (opcionalmente) sus cuotas normalizadas en un lote."""
    init_db(db_path)
    counters = {"snapshot_inserted": 0, "snapshot_updated": 0, "quotes_inserted": 0}
    cols = (
        "fixture_id", "bwin_event_id", "packet_id", "stage", "captured_at_utc",
        "txt_path", "txt_sha256", "catalog_path", "total_selections",
        "all_markets_view_status", "price_status",
    )
    with closing(_connect(db_path)) as conn:
        existing = conn.execute(
            "SELECT id, all_markets_view_status, price_status, catalog_path FROM bwin_snapshots "
            "WHERE fixture_id = ? AND txt_sha256 = ?",
            (snapshot["fixture_id"], snapshot["txt_sha256"]),
        ).fetchone()
        if existing is None:
            values = {c: snapshot.get(c) for c in cols}
            c_str = ", ".join(values)
            marks = ", ".join("?" for _ in values)
            conn.execute(f"INSERT INTO bwin_snapshots ({c_str}) VALUES ({marks})", tuple(values.values()))
            counters["snapshot_inserted"] += 1
        else:
            upd_cols = ("bwin_event_id", "packet_id", "stage", "captured_at_utc", "txt_path",
                        "catalog_path", "total_selections", "all_markets_view_status", "price_status")
            merged = {
                c: (snapshot.get(c) if snapshot.get(c) is not None else existing[c] if c in existing.keys() else None)
                for c in upd_cols
            }
            sets = ", ".join(f"{c} = ?" for c in upd_cols)
            conn.execute(
                f"UPDATE bwin_snapshots SET {sets} WHERE id = ?",
                tuple(merged[c] for c in upd_cols) + (existing["id"],),
            )
            counters["snapshot_updated"] += 1

        if quotes:
            q_cols = (
                "snapshot_sha256", "fixture_id", "bwin_event_id", "selection_id", "market_family",
                "canonical_key", "market_header_literal", "selection_literal", "direction", "line",
                "odd", "commercial_coverage", "settlement_status", "settlement_provider",
            )
            marks = ", ".join("?" for _ in q_cols)
            sql = f"INSERT OR IGNORE INTO bwin_quotes ({', '.join(q_cols)}) VALUES ({marks})"
            before = conn.total_changes
            conn.executemany(sql, [tuple(q.get(c) for c in q_cols) for q in quotes])
            counters["quotes_inserted"] = conn.total_changes - before
        conn.commit()
    return counters


def upsert_lineup(
    db_path: Path | str,
    lineup: dict[str, Any],
    players: list[dict[str, Any]],
) -> dict[str, int]:
    """Inserta o actualiza la alineación de un partido y su lista de jugadores."""
    init_db(db_path)
    counters = {"lineup_upserted": 0, "players_inserted": 0}
    l_cols = (
        "fixture_id", "bwin_event_id", "refreshed_at_utc", "lineup_status",
        "confirmed_complete_22", "home_formation", "away_formation",
        "home_coach", "away_coach", "source_path", "source_sha256",
    )
    p_cols = ("fixture_id", "side", "role", "player_id", "player_name", "pos", "grid", "shirt_number")
    with closing(_connect(db_path)) as conn:
        marks = ", ".join("?" for _ in l_cols)
        conn.execute(
            f"INSERT OR REPLACE INTO lineups ({', '.join(l_cols)}) VALUES ({marks})",
            tuple(lineup.get(c) for c in l_cols),
        )
        counters["lineup_upserted"] = 1
        if players:
            conn.execute("DELETE FROM lineup_players WHERE fixture_id = ?", (lineup["fixture_id"],))
            p_marks = ", ".join("?" for _ in p_cols)
            before = conn.total_changes
            conn.executemany(
                f"INSERT OR IGNORE INTO lineup_players ({', '.join(p_cols)}) VALUES ({p_marks})",
                [tuple(p.get(c) for c in p_cols) for p in players],
            )
            counters["players_inserted"] = conn.total_changes - before
        conn.commit()
    return counters


def upsert_research_report(db_path: Path | str, row: dict[str, Any]) -> str:
    """Inserta o actualiza un registro de informe cualitativo en `research_reports`."""
    init_db(db_path)
    cols = (
        "fixture_id", "bwin_event_id", "source", "audit_status", "reason",
        "identity_binding", "cutoff_utc", "generated_utc", "timestamp_status",
        "citation_count", "has_source_registry", "file_path", "sha256", "excerpt",
    )
    with closing(_connect(db_path)) as conn:
        existing = conn.execute(
            "SELECT id FROM research_reports WHERE fixture_id = ? AND source = ? AND file_path = ?",
            (row["fixture_id"], row["source"], row.get("file_path") or ""),
        ).fetchone()
        values = {c: row.get(c) for c in cols}
        values["file_path"] = values["file_path"] or ""
        if existing is None:
            marks = ", ".join("?" for _ in cols)
            conn.execute(f"INSERT INTO research_reports ({', '.join(cols)}) VALUES ({marks})", tuple(values[c] for c in cols))
            status = "inserted"
        else:
            upd = [c for c in cols if c not in {"fixture_id", "source", "file_path"}]
            sets = ", ".join(f"{c} = ?" for c in upd)
            conn.execute(
                f"UPDATE research_reports SET {sets} WHERE id = ?",
                tuple(values[c] for c in upd) + (existing["id"],),
            )
            status = "updated"
        artifact_store.store_file(conn, row.get("file_path"), "RESEARCH_REPORT", row.get("fixture_id"))
        conn.commit()
    return status


def upsert_llm_decision(db_path: Path | str, row: dict[str, Any]) -> str:
    """Inserta o actualiza una decisión final de cierre LLM / liquidación en `llm_decisions`."""
    init_db(db_path)
    cols = (
        "fixture_id", "refresh_id", "decision", "selection_id", "stake_pct",
        "ratifies_quant_decision", "veto_reasons_json", "validation_status",
        "final_hg", "final_ag", "match_status", "settled_at_utc",
        "response_path", "response_sha256", "analyst", "analyst_origin",
    )
    with closing(_connect(db_path)) as conn:
        existing = conn.execute(
            "SELECT * FROM llm_decisions WHERE fixture_id = ? AND refresh_id = ?",
            (row["fixture_id"], row["refresh_id"]),
        ).fetchone()
        if existing is None:
            values = {c: row.get(c) for c in cols}
            marks = ", ".join("?" for _ in cols)
            conn.execute(f"INSERT INTO llm_decisions ({', '.join(cols)}) VALUES ({marks})", tuple(values.values()))
            status = "inserted"
        else:
            upd = [c for c in cols if c not in {"fixture_id", "refresh_id"}]
            merged = {c: (row.get(c) if row.get(c) is not None else existing[c]) for c in upd}
            sets = ", ".join(f"{c} = ?" for c in upd)
            conn.execute(
                f"UPDATE llm_decisions SET {sets} WHERE id = ?",
                tuple(merged[c] for c in upd) + (existing["id"],),
            )
            status = "updated"
        artifact_store.store_closing(conn, row.get("response_path"), row.get("fixture_id"))
        conn.commit()
    return status


def upsert_observation(db_path: Path | str, row: dict[str, Any]) -> str:
    """Inserta o actualiza en `observations`; devuelve 'inserted' o 'updated'.
    Al actualizar conserva la cuota y la probabilidad justa de apertura."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        existing = conn.execute(
            "SELECT id FROM observations WHERE fixture_id = ? AND selection_id = ?",
            (row["fixture_id"], row["selection_id"]),
        ).fetchone()
        if existing is None:
            values = {c: row.get(c) for c in _COLUMNS}
            values["odd_last"] = values["odd_open"]
            values["odd_last_utc"] = values["odd_open_utc"]
            cols = ", ".join(values)
            marks = ", ".join("?" for _ in values)
            conn.execute(f"INSERT INTO observations ({cols}) VALUES ({marks})", tuple(values.values()))
            status = "inserted"
        else:
            sets = ", ".join(f"{c} = ?" for c in _UPDATE_COLUMNS)
            conn.execute(
                f"UPDATE observations SET {sets} WHERE fixture_id = ? AND selection_id = ?",
                tuple(row.get(c) for c in _UPDATE_COLUMNS) + (row["fixture_id"], row["selection_id"]),
            )
            status = "updated"
        conn.commit()
    return status


def upsert_lote_observation(db_path: Path | str, row: dict[str, Any]) -> str:
    """Inserta o actualiza en `observations` una opción de `lote.json` (Paso 2,
    docs/PLAN_CORRECCION_FLUJO.md): a diferencia de `upsert_observation` (pensado para
    `ingest_cierre_doc`), aquí se respeta la regla de no pisar: si la fila ya fue liquidada
    por el cierre (`source_stage='cierre'`), solo se completan columnas que estén NULL; nunca
    se sobrescribe lo que el cierre ya escribió (stake, llm_*, odd_last/odd de apertura).
    Devuelve 'inserted', 'updated' o 'skipped_cierre_protected' (cierre ya completo, nada que
    rellenar). Idempotente: reingerir la misma fila no cambia el resultado."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        existing = conn.execute(
            "SELECT * FROM observations WHERE fixture_id = ? AND selection_id = ?",
            (row["fixture_id"], row["selection_id"]),
        ).fetchone()
        if existing is None:
            values = {c: row.get(c) for c in _COLUMNS}
            values["odd_last"] = values.get("odd_open")
            values["odd_last_utc"] = values.get("odd_open_utc")
            cols = ", ".join(values)
            marks = ", ".join("?" for _ in values)
            conn.execute(f"INSERT INTO observations ({cols}) VALUES ({marks})", tuple(values.values()))
            conn.commit()
            return "inserted"

        existing_d = dict(existing)
        if existing_d.get("source_stage") == "cierre":
            fillable = tuple(c for c in _COLUMNS if c not in ("fixture_id", "selection_id")
                              if c not in _CIERRE_OWNED_COLUMNS)
            sets, vals = [], []
            for c in fillable:
                if existing_d.get(c) is None and row.get(c) is not None:
                    sets.append(f"{c} = ?")
                    vals.append(row.get(c))
            if not sets:
                return "skipped_cierre_protected"
            conn.execute(
                f"UPDATE observations SET {', '.join(sets)} WHERE fixture_id = ? AND selection_id = ?",
                tuple(vals) + (row["fixture_id"], row["selection_id"]),
            )
            conn.commit()
            return "updated"

        sets = ", ".join(f"{c} = ?" for c in _LOTE_REFRESH_COLUMNS)
        conn.execute(
            f"UPDATE observations SET {sets} WHERE fixture_id = ? AND selection_id = ?",
            tuple(row.get(c) for c in _LOTE_REFRESH_COLUMNS) + (row["fixture_id"], row["selection_id"]),
        )
        conn.commit()
        return "updated"


def upsert_shortlist_candidate(db_path: Path | str, row: dict[str, Any]) -> str:
    """Inserta o actualiza en `shortlist_candidates`; devuelve 'inserted' o 'updated'."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        existing = conn.execute(
            "SELECT id, created_at_utc FROM shortlist_candidates "
            "WHERE packet_id = ? AND origin = ? AND fixture_id = ? AND selection_id = ?",
            (row["packet_id"], row["origin"], row["fixture_id"], row["selection_id"]),
        ).fetchone()
        if existing is None:
            values = {c: row.get(c) for c in _CANDIDATE_COLUMNS}
            cols = ", ".join(values)
            marks = ", ".join("?" for _ in values)
            conn.execute(
                f"INSERT INTO shortlist_candidates ({cols}) VALUES ({marks})",
                tuple(values.values()),
            )
            status = "inserted"
        else:
            sets = ", ".join(f"{c} = ?" for c in _CANDIDATE_UPDATE_COLUMNS)
            conn.execute(
                f"UPDATE shortlist_candidates SET {sets} "
                "WHERE packet_id = ? AND origin = ? AND fixture_id = ? AND selection_id = ?",
                tuple(row.get(c) for c in _CANDIDATE_UPDATE_COLUMNS)
                + (row["packet_id"], row["origin"], row["fixture_id"], row["selection_id"]),
            )
            status = "updated"
        conn.commit()
    return status


def set_result(
    db_path: Path | str,
    fixture_id: int,
    selection_id: str,
    *,
    result: int | None,
    settlement_status: str,
    settled_utc: str,
    llm_decision: str | None = None,
    llm_stake_pct: float | None = None,
    llm_ratifies: bool | int | None = None,
) -> bool:
    """Registra el resultado (1 gana, 0 pierde, None void/no soportada). Devuelve False si
    la fila no existe. Los campos `llm_*` solo se escriben si se pasan."""
    init_db(db_path)
    sets = ["result = ?", "settlement_status = ?", "settled_utc = ?"]
    params: list[Any] = [result, settlement_status, settled_utc]
    if llm_decision is not None:
        sets += ["llm_decision = ?", "llm_stake_pct = ?", "llm_ratifies = ?"]
        params += [llm_decision, llm_stake_pct, None if llm_ratifies is None else int(bool(llm_ratifies))]
    params += [fixture_id, selection_id]
    with closing(_connect(db_path)) as conn:
        cur = conn.execute(
            f"UPDATE observations SET {', '.join(sets)} WHERE fixture_id = ? AND selection_id = ?", params
        )
        conn.commit()
        return cur.rowcount > 0


def _init_for_read(db_path: Path | str) -> None:
    """`init_db` para funciones de lectura: si la conexión es de solo lectura (exportación pública,
    2026-12-23) el ledger ya existe y no hay nada que crear."""
    try:
        init_db(db_path)
    except sqlite3.OperationalError as exc:
        if "readonly" not in str(exc):
            raise


def fetch_rows(db_path: Path | str, where_sql: str = "", params: tuple = ()) -> list[dict[str, Any]]:
    """Lectura de `observations`. `where_sql` lo construye el código propio (nunca texto externo)."""
    _init_for_read(db_path)
    query = "SELECT * FROM observations" + (f" WHERE {where_sql}" if where_sql else "") + " ORDER BY id"
    with closing(_connect(db_path)) as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]


def fetch_shortlist_candidates(db_path: Path | str, where_sql: str = "", params: tuple = ()) -> list[dict[str, Any]]:
    """Lectura de `shortlist_candidates`. `where_sql` lo construye el código propio."""
    _init_for_read(db_path)
    query = "SELECT * FROM shortlist_candidates" + (f" WHERE {where_sql}" if where_sql else "") + " ORDER BY id"
    with closing(_connect(db_path)) as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]


def query_readonly(db_path: Path | str, sql: str, params: tuple = ()) -> tuple[list[str], list[dict[str, Any]]]:
    """Ejecuta una consulta SQL de solo lectura (SELECT / WITH / PRAGMA / EXPLAIN)."""
    cleaned = str(sql or "").strip()
    first = (cleaned.split(None, 1)[0] if cleaned else "").upper()
    if first not in {"SELECT", "WITH", "PRAGMA", "EXPLAIN"}:
        raise ValueError("READONLY_SQL_ONLY: solo se permiten consultas SELECT, WITH, PRAGMA o EXPLAIN")
    path = Path(db_path)
    if not path.is_file():
        init_db(path)
    uri = f"file:{path.resolve()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(cleaned, params)
        cols = [d[0] for d in (cur.description or [])]
        rows = [dict(r) for r in cur.fetchall()]
    return cols, rows


_API_CACHE_COLS = (
    "cache_key", "source_kind", "endpoint", "query", "params_json",
    "fixture_id", "team_id", "league_id", "season", "fetched_at_utc",
    "ttl_seconds", "completeness", "cache_kind", "results_count",
    "file_path", "file_sha256", "payload_sha256", "bytes",
)

_API_FIXTURE_STATS_COLS = (
    "fixture_id", "team_id", "team_name", "shots_on_goal", "shots_off_goal",
    "total_shots", "blocked_shots", "shots_insidebox", "shots_outsidebox",
    "fouls", "corner_kicks", "offsides", "ball_possession_pct",
    "yellow_cards", "red_cards", "goalkeeper_saves", "total_passes",
    "passes_accurate", "passes_pct", "expected_goals", "source_sha256",
    "fetched_at_utc",
)

_API_PLAYER_STATS_COLS = (
    "fixture_id", "team_id", "team_name", "player_id", "player_name",
    "minutes", "shirt_number", "pos", "substitute", "captain", "rating",
    "shots_total", "shots_on", "goals_total", "goals_assists",
    "passes_total", "passes_key", "tackles_total", "duels_total",
    "duels_won", "fouls_drawn", "fouls_committed", "yellow_cards",
    "red_cards", "source_sha256", "fetched_at_utc",
)


def fetch_indexed_cache_signatures(db_path: Path | str) -> dict[str, str]:
    """Devuelve `{file_path: file_sha256}` ya indexado en `api_cache_index`."""
    init_db(db_path)
    with closing(_connect(db_path)) as conn:
        return {
            r["file_path"]: r["file_sha256"]
            for r in conn.execute("SELECT file_path, file_sha256 FROM api_cache_index")
        }


def lookup_api_cache_entries(db_path: Path | str, endpoint: str, query: str) -> list[dict[str, Any]]:
    """Consulta en `api_cache_index` todas las entradas para `(endpoint, query)` de más reciente a más antigua."""
    if not Path(db_path).is_file():
        return []
    with closing(_connect(db_path)) as conn:
        cur = conn.execute(
            "SELECT * FROM api_cache_index WHERE endpoint = ? AND query = ? ORDER BY fetched_at_utc DESC, id DESC",
            (endpoint, query),
        )
        return [dict(r) for r in cur.fetchall()]


def upsert_api_cache_batch(
    db_path: Path | str,
    cache_rows: list[dict[str, Any]],
    fixture_stats_rows: list[dict[str, Any]] | None = None,
    player_stats_rows: list[dict[str, Any]] | None = None,
) -> dict[str, int]:
    """Inserta o actualiza en lote `api_cache_index`, `api_fixture_stats` y `api_player_stats`."""
    init_db(db_path)
    counters = {"cache_upserted": 0, "fixture_stats_upserted": 0, "player_stats_upserted": 0}
    with closing(_connect(db_path)) as conn:
        if cache_rows:
            marks = ", ".join("?" for _ in _API_CACHE_COLS)
            upd = ", ".join(f"{c}=excluded.{c}" for c in _API_CACHE_COLS if c != "file_path")
            sql = (
                f"INSERT INTO api_cache_index ({', '.join(_API_CACHE_COLS)}) VALUES ({marks}) "
                f"ON CONFLICT(file_path) DO UPDATE SET {upd}"
            )
            conn.executemany(sql, [tuple(r.get(c) for c in _API_CACHE_COLS) for r in cache_rows])
            counters["cache_upserted"] = len(cache_rows)
        if fixture_stats_rows:
            marks = ", ".join("?" for _ in _API_FIXTURE_STATS_COLS)
            upd = ", ".join(
                f"{c}=excluded.{c}" for c in _API_FIXTURE_STATS_COLS if c not in {"fixture_id", "team_id"}
            )
            sql = (
                f"INSERT INTO api_fixture_stats ({', '.join(_API_FIXTURE_STATS_COLS)}) VALUES ({marks}) "
                f"ON CONFLICT(fixture_id, team_id) DO UPDATE SET {upd}"
            )
            conn.executemany(sql, [tuple(r.get(c) for c in _API_FIXTURE_STATS_COLS) for r in fixture_stats_rows])
            counters["fixture_stats_upserted"] = len(fixture_stats_rows)
        if player_stats_rows:
            marks = ", ".join("?" for _ in _API_PLAYER_STATS_COLS)
            upd = ", ".join(
                f"{c}=excluded.{c}" for c in _API_PLAYER_STATS_COLS if c not in {"fixture_id", "team_id", "player_id"}
            )
            sql = (
                f"INSERT INTO api_player_stats ({', '.join(_API_PLAYER_STATS_COLS)}) VALUES ({marks}) "
                f"ON CONFLICT(fixture_id, team_id, player_id) DO UPDATE SET {upd}"
            )
            conn.executemany(sql, [tuple(r.get(c) for c in _API_PLAYER_STATS_COLS) for r in player_stats_rows])
            counters["player_stats_upserted"] = len(player_stats_rows)
        conn.commit()
    return counters
