"""Acreditación de calibración por familia a partir de artefactos verificables.

Sustituye la constante `{"GOALS_FT"}` (auditoría hour_batches 2026-12-02, hallazgo 1).
Cada familia se clasifica en tres niveles según un artefacto JSON en `config/calibration/`:

- ACREDITADA: evidencia propia de la familia y de la liga con muestra suficiente.
- LIMITADA: calibración agregada aceptable para el tipo de competición, pero liga no cubierta
  o muestra de liga corta. Reutiliza OUT_OF_SAMPLE_EVALUATED_LIMITED_SAMPLE_NOT_DECLARED_CALIBRATED.
- NO_ACREDITADA: sin artefacto válido. Falla cerrado: solo exploratorio.

Formato mínimo del artefacto (`schema_version` = ARTIFACT_SCHEMA_VERSION):

    {
      "schema_version": "1.0-calibration-accreditation",
      "family": "GOALS_FT",
      "competition_type": "DOMESTIC_LEAGUE",
      "model_version": "CoherentMatchModeler_...",
      "generated_utc": "2026-12-01T00:00:00+00:00",
      "generator_command": "PYTHONPATH=. .venv/bin/python tools/...",
      "code_hashes": {"bet_engine/modeling/distributions.py": "<sha256>", ...},
      "corpus_sources": [{"path": "audit/...csv", "sha256": "<sha256>"}],
      "oos_window": {"start_utc": "...", "end_utc": "..."},
      "leakage_violations": 0,
      "aggregate": {"oos_n": 0, "ece": 0.0, "brier": 0.0, "baseline_brier": 0.0,
                    "log_loss": 0.0, "baseline_log_loss": 0.0, "brier_improvement_ci95_low": 0.0},
      "by_league": {"<league_id>": {<mismas métricas que aggregate>}}
    }

El sha256 del propio artefacto se calcula al cargarlo y viaja en la evaluación.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
ACCREDITATION_DIR = REPO_ROOT / "config" / "calibration"
ARTIFACT_SCHEMA_VERSION = "1.0-calibration-accreditation"

LEVEL_ACCREDITED = "ACREDITADA"
LEVEL_LIMITED = "LIMITADA"
LEVEL_NONE = "NO_ACREDITADA"

STATUS_BY_LEVEL = {
    LEVEL_ACCREDITED: "CALIBRATED_OUT_OF_SAMPLE",
    LEVEL_LIMITED: "OUT_OF_SAMPLE_EVALUATED_LIMITED_SAMPLE_NOT_DECLARED_CALIBRATED",
    LEVEL_NONE: "NOT_ACCREDITED_NO_VALID_ARTIFACT",
}

# PROVISIONAL (auditoría 2026-12-02): umbrales propuestos, NO validados empíricamente.
# 200 = objetivo prospectivo CLUB del manifiesto audit/fase2b_backtesting; ECE 0.10 = tolerancia
# de calibration.py para "baseline superior"; 0.05 exige el doble de precisión para acreditar liga.
ACCREDITED_MIN_LEAGUE_OOS_N: int = 200
ACCREDITED_MAX_ECE: float = 0.05
LIMITED_MIN_AGGREGATE_OOS_N: int = 500
LIMITED_MAX_ECE: float = 0.10
# Auditoría del 2026-12-25: antes 90 días. Caduca también por la edad de sus DATOS: regenerar el artefacto con el
# mismo corpus renueva `generated_utc` pero no añade ni un partido.
ARTIFACT_MAX_AGE_DAYS: int = 30
ARTIFACT_MAX_DATA_AGE_DAYS: int = 60
# PROVISIONAL: reglas de riesgo del nivel LIMITADA.
LIMITED_MAX_STAKE_PCT: float = 0.75
LIMITED_MARKET_SHRINK_MODEL_WEIGHT: float = 0.50
LIMITED_MAX_MODEL_MARKET_DIVERGENCE: float = 0.12

# Alias entre familias del catálogo Bwin y del evaluador.
FAMILY_ALIASES = {
    "1X2": "MATCH_RESULT_1X2",
    "DNB": "DRAW_NO_BET",
    "GOALS_TOTAL": "GOALS_FT",
}

_METRIC_KEYS = ("oos_n", "ece", "brier", "baseline_brier", "log_loss", "baseline_log_loss")


def canonical_family(family: str | None) -> str:
    fam = str(family or "").upper()
    return FAMILY_ALIASES.get(fam, fam)


def not_accredited(family: str | None, reason: str, **extra: Any) -> dict[str, Any]:
    return {
        "family": canonical_family(family),
        "level": LEVEL_NONE,
        "calibration_status": STATUS_BY_LEVEL[LEVEL_NONE],
        "reason": reason,
        "artifact_path": None,
        "artifact_sha256": None,
        **extra,
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _metrics_ok(block: Any) -> bool:
    return isinstance(block, dict) and all(_num(block.get(k)) for k in _METRIC_KEYS)


def _parse_utc(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else None


def _validate_artifact(doc: Any, now_utc: datetime, repo_root: Path) -> str | None:
    """Devuelve el motivo de rechazo o None si el artefacto es íntegro y vigente."""
    if not isinstance(doc, dict) or doc.get("schema_version") != ARTIFACT_SCHEMA_VERSION:
        return "ARTIFACT_SCHEMA_INVALID"
    for key in ("family", "competition_type", "model_version", "generator_command"):
        if not isinstance(doc.get(key), str) or not doc[key].strip():
            return f"ARTIFACT_FIELD_MISSING({key})"
    generated = _parse_utc(doc.get("generated_utc"))
    if generated is None:
        return "ARTIFACT_FIELD_MISSING(generated_utc)"
    if generated > now_utc:
        return "ARTIFACT_GENERATED_IN_FUTURE"
    if now_utc - generated > timedelta(days=ARTIFACT_MAX_AGE_DAYS):
        return f"ARTIFACT_STALE(>{ARTIFACT_MAX_AGE_DAYS}d)"
    if doc.get("leakage_violations") != 0:
        return "ARTIFACT_LEAKAGE_NOT_ZERO"
    window = doc.get("oos_window") or {}
    if _parse_utc(window.get("start_utc")) is None or _parse_utc(window.get("end_utc")) is None:
        return "ARTIFACT_FIELD_MISSING(oos_window)"
    if now_utc - _parse_utc(window["end_utc"]) > timedelta(days=ARTIFACT_MAX_DATA_AGE_DAYS):
        return f"ARTIFACT_DATA_STALE(>{ARTIFACT_MAX_DATA_AGE_DAYS}d)"
    code_hashes = doc.get("code_hashes")
    if not isinstance(code_hashes, dict) or not code_hashes:
        return "ARTIFACT_FIELD_MISSING(code_hashes)"
    for rel, sha in code_hashes.items():
        path = repo_root / rel
        if not path.is_file():
            return f"CODE_FILE_MISSING({rel})"
        if _sha256(path) != sha:
            return f"CODE_HASH_MISMATCH({rel})"
    sources = doc.get("corpus_sources")
    if not isinstance(sources, list) or not sources:
        return "ARTIFACT_FIELD_MISSING(corpus_sources)"
    for src in sources:
        rel = (src or {}).get("path") if isinstance(src, dict) else None
        if not rel or not (src or {}).get("sha256"):
            return "ARTIFACT_FIELD_MISSING(corpus_sources)"
        path = repo_root / rel
        if not path.is_file():
            return f"CORPUS_SOURCE_MISSING({rel})"
        if _sha256(path) != src["sha256"]:
            return f"CORPUS_SOURCE_HASH_MISMATCH({rel})"
    if not _metrics_ok(doc.get("aggregate")):
        return "ARTIFACT_FIELD_MISSING(aggregate)"
    if not isinstance(doc.get("by_league") or {}, dict):
        return "ARTIFACT_FIELD_MISSING(by_league)"
    return None


def _level_from_metrics(doc: dict[str, Any], league_id: Any) -> tuple[str, str, dict[str, Any]]:
    agg = doc["aggregate"]
    league = (doc.get("by_league") or {}).get(str(league_id)) if league_id is not None else None
    info = {"oos_n_aggregate": agg["oos_n"], "oos_n_league": (league or {}).get("oos_n") if isinstance(league, dict) else None}
    if league_id is not None and _metrics_ok(league):
        ci_low = league.get("brier_improvement_ci95_low")
        if (
            league["oos_n"] >= ACCREDITED_MIN_LEAGUE_OOS_N
            and league["ece"] < ACCREDITED_MAX_ECE
            and league["brier"] < league["baseline_brier"]
            and league["log_loss"] < league["baseline_log_loss"]
            and _num(ci_low) and ci_low > 0
        ):
            return LEVEL_ACCREDITED, "LEAGUE_EVIDENCE_SUFFICIENT", info
    if (
        agg["oos_n"] >= LIMITED_MIN_AGGREGATE_OOS_N
        and agg["ece"] < LIMITED_MAX_ECE
        and agg["brier"] < agg["baseline_brier"]
    ):
        reason = "LEAGUE_NOT_COVERED" if league is None else "LEAGUE_EVIDENCE_INSUFFICIENT"
        return LEVEL_LIMITED, reason, info
    return LEVEL_NONE, "AGGREGATE_EVIDENCE_INSUFFICIENT", info


def _apply_market_comparison(doc: dict[str, Any], level: str, why: str,
                             info: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """P5 (auditoría del lote 2026-12-06 16:00): ganar al pronóstico constante no basta; el
    modelo tiene que acertar mejor que la cuota de Bwin. El bloque `market_comparison` del
    artefacto (bet_engine/markets/market_benchmark.py, `tools/update_market_benchmark.py`) lo mide
    sobre observaciones liquidadas del ledger:

    - SIN_VENTAJA (ni el modelo crudo ni el de la política baten al precio sin margen, con al
      menos 30 partidos): la familia pasa a NO_ACREDITADA con motivo `SIN_VENTAJA_VS_MERCADO`.
      Es lo que ya pasaba en la práctica con una regla de stake casi imposible, ahora dicho claro.
    - ACREDITADA exige además VENTAJA_SIGNIFICATIVA (IC 95 % por encima de cero); si no, baja a
      LIMITADA.
    - SIN_CONTRASTE (sin bloque o con pocos partidos): el nivel no cambia; solo se informa.
    No relaja ninguna regla: solo puede bajar el nivel, nunca subirlo."""
    from bet_engine.markets.market_benchmark import verdict

    block = doc.get("market_comparison")
    state, detail = verdict(block)
    info = {**info, "market_comparison": state, "market_comparison_detail": detail}
    if state == "SIN_VENTAJA" and level in (LEVEL_ACCREDITED, LEVEL_LIMITED):
        return LEVEL_NONE, f"SIN_VENTAJA_VS_MERCADO({detail})", info
    if level == LEVEL_ACCREDITED and state != "VENTAJA_SIGNIFICATIVA":
        return LEVEL_LIMITED, f"{why};VENTAJA_VS_MERCADO_NO_PROBADA({state})", info
    return level, why, info


def assess_accreditations(
    *,
    league_id: Any,
    competition_type: str | None,
    now_utc: datetime,
    cross_league: bool = False,
    artifact_dir: Path = ACCREDITATION_DIR,
    repo_root: Path = REPO_ROOT,
) -> dict[str, dict[str, Any]]:
    """Evalúa todos los artefactos del directorio para el ámbito del partido.

    Devuelve {familia: evaluación}. Las familias sin artefacto no aparecen; usa `lookup`
    para obtener NO_ACREDITADA por defecto.
    """
    out: dict[str, dict[str, Any]] = {}
    if not artifact_dir.is_dir():
        return out
    ctype = str(competition_type or "").upper()
    matches: dict[str, list[tuple[Path, Any]]] = {}
    for path in sorted(artifact_dir.glob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict) or str(doc.get("competition_type") or "").upper() != ctype:
            continue
        fam = canonical_family(doc.get("family"))
        if fam:
            matches.setdefault(fam, []).append((path, doc))
    for fam, docs in matches.items():
        if cross_league:
            out[fam] = not_accredited(fam, "CROSS_LEAGUE_NOT_COVERED")
            continue
        if not ctype or ctype == "UNKNOWN":
            out[fam] = not_accredited(fam, "COMPETITION_TYPE_UNKNOWN")
            continue
        if len(docs) > 1:
            out[fam] = not_accredited(fam, "AMBIGUOUS_ARTIFACTS", artifact_paths=[str(p) for p, _ in docs])
            continue
        path, doc = docs[0]
        reason = _validate_artifact(doc, now_utc, repo_root)
        sha = _sha256(path)
        if reason:
            out[fam] = not_accredited(fam, reason, artifact_path=str(path), artifact_sha256=sha)
            continue
        level, why, info = _level_from_metrics(doc, league_id)
        level, why, info = _apply_market_comparison(doc, level, why, info)
        out[fam] = {
            "family": fam,
            "level": level,
            "calibration_status": STATUS_BY_LEVEL[level],
            "reason": why,
            "artifact_path": str(path),
            "artifact_sha256": sha,
            "competition_type": ctype,
            "league_id": league_id,
            **info,
        }
    return out


def artifact_scopes(artifact_dir: Path = ACCREDITATION_DIR) -> list[tuple[str, str]]:
    """(familia, tipo de competición) de cada artefacto presente, sin validarlo. Sirve para decir
    en los encargos qué familias pueden llegar a recibir stake del motor; la acreditación real
    del partido la sigue dando `assess_accreditations`."""
    out = []
    for path in sorted(artifact_dir.glob("*.json")) if artifact_dir.is_dir() else []:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        fam = canonical_family(doc.get("family")) if isinstance(doc, dict) else None
        if not fam:
            continue
        # P5: una familia cuyo modelo no bate al mercado no puede recibir stake: no se anuncia.
        from bet_engine.markets.market_benchmark import verdict

        if verdict(doc.get("market_comparison"))[0] == "SIN_VENTAJA":
            continue
        out.append((fam, str(doc.get("competition_type") or "UNKNOWN").upper()))
    return out


def expiry_notice(now_utc: datetime, artifact_dir: Path = ACCREDITATION_DIR, *, warn_days: int = 7) -> str | None:
    """Aviso para el lote si alguna calibración ha caducado o caduca en `warn_days` días. None si no hay ninguna."""
    soon: dict[str, list[str]] = {}
    for path in sorted(artifact_dir.glob("*.json")) if artifact_dir.is_dir() else []:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        made = _parse_utc(doc.get("generated_utc")) if isinstance(doc, dict) else None
        data = _parse_utc((doc.get("oos_window") or {}).get("end_utc")) if made else None
        if not made or not data:
            continue
        ends = min(made + timedelta(days=ARTIFACT_MAX_AGE_DAYS), data + timedelta(days=ARTIFACT_MAX_DATA_AGE_DAYS))
        if ends <= now_utc + timedelta(days=warn_days):
            soon.setdefault(f"{ends:%Y-%m-%d}", []).append(canonical_family(doc.get("family")))
    if not soon:
        return None
    return ("AVISO calibración: " + "; ".join(f"caduca el {day}: {', '.join(f)}" for day, f in sorted(soon.items()))
            + ". Caducada, la familia pierde el permiso de stake del motor y su ancla vuelve al precio.")


def lookup(assessments: dict[str, dict[str, Any]] | None, family: str | None) -> dict[str, Any]:
    fam = canonical_family(family)
    return (assessments or {}).get(fam) or not_accredited(fam, "NO_ARTIFACT_FOR_FAMILY")


def accredited_families(assessments: dict[str, dict[str, Any]] | None) -> frozenset[str]:
    return frozenset(f for f, a in (assessments or {}).items() if a.get("level") == LEVEL_ACCREDITED)
