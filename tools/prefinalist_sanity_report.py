"""Informe de sensatez de los prefinalistas de un paquete (Paso 5 de docs/PLAN_FLUJO_ANTICIPADO.md).

Solo lectura sobre el paquete y el ledger (SQLite en modo `ro`); escribe únicamente
`revision_prefinalistas.md/.json` en la carpeta indicada (por defecto, la del paquete).
Las banderas son informativas: no bloquean ni cambian stake.

Fuentes: `prefinalistas_quant_auto.json` (Nivel A del motor) y `prefinalistas_provisionales.json`
(candidatos, props exploratorios y en vigilancia). Si el paquete es anterior al Paso 4 y no trae
el archivo provisional, se calcula en memoria con `_build_provisional_shortlist` (no se escribe).

Uso: .venv/bin/python tools/prefinalist_sanity_report.py --packet-dir <ruta> [--db <ledger>] [--out <dir>]
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
for _extra in (_ROOT, _ROOT / "tools"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

from market_family_inventory import inventory_packet  # noqa: E402

# Cortes de las banderas informativas (Paso 5.2).
EV_SUSPICIOUS = 0.20
HIGH_DIVERGENCE_PP = 10.0
LOW_ODD = 1.30
SMALL_EFFECTIVE_N = 10.0
MAX_PROPS_IN_MARKDOWN = 25
# Sesgo medido del modelo (L20, clubes, OOS n=2197): sobrestima empate, visitante y BTTS sí, e
# infravalora local y over 2,5 → el EV de empate/visitante/under/BTTS sí puede estar inflado.
_BIAS_KEYS = {"draw", "away_win", "dnb_away", "double_chance_x2", "btts_yes"}

HOW_TO_READ = [
    "1. Cada fila es un candidato del motor (AUTO_QUANT), de la lista provisional sin XI o un prop exploratorio.",
    "2. Las banderas no cambian stake: señalan por qué desconfiar o qué comprobar antes de apostar.",
    "3. EV_SOSPECHOSO o DIVERGENCIA_ALTA frente a un mercado líquido suelen indicar error de modelo o de dato.",
    "4. SESGO_MODELO_FAVORECE_SELECCION: el modelo sobrestima esa salida; exige divergencia pequeña.",
    "5. Props: stake 0 (exploratorio). Mira el perfil de rol, la regla de anulación y si falta ajuste por rival.",
]


def _f(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def biased_selection(option: dict[str, Any]) -> bool:
    key = str(option.get("canonical_key") or "")
    family = str(option.get("market_family") or "")
    if key in _BIAS_KEYS or key.endswith("_away") and family.startswith(("EUROPEAN_HANDICAP", "DNB")):
        return True
    if family.startswith("HANDICAP") and key.startswith("ah_away"):
        return True
    return family == "GOALS_FT" and key.startswith("under_")


def seen_once(db_path: Path | None, fixture_id: Any, selection_id: Any) -> bool | None:
    if db_path is None or not Path(db_path).is_file():
        return None
    with closing(sqlite3.connect(f"file:{Path(db_path).resolve()}?mode=ro", uri=True)) as conn:
        (count,) = conn.execute("SELECT COUNT(DISTINCT snapshot_sha256) FROM bwin_quotes WHERE fixture_id = ? "
                                "AND selection_id = ?", (fixture_id, str(selection_id))).fetchone()
    return count <= 1


def build_row(source: str, fx: dict[str, Any], option: dict[str, Any], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    qp = option.get("quant_policy") or {}
    extra = extra or {}
    is_prop = option.get("target_scope") == "PLAYER" or qp.get("evaluation_lane") == "TACTICAL_PROP_LLM_GATED"
    odd = _f(option.get("odd"))
    p_model = _f(qp.get("p_model"))
    p_fair = _f(qp.get("p_market_fair"))
    eff_n = _f(qp.get("effective_sample_n"))
    if eff_n is None and is_prop and qp.get("usable_minutes") is not None:
        eff_n = round(float(qp["usable_minutes"]) / 90.0, 2)
    return {
        "source": source, "fixture_id": fx.get("fixture_id"), "selection_id": option.get("selection_id"),
        "match": f"{fx.get('home')} – {fx.get('away')}", "market_family": option.get("market_family"),
        "canonical_key": option.get("canonical_key"), "market": option.get("market_header_literal"),
        "selection": option.get("selection_literal"), "odd": odd, "is_prop": is_prop,
        "p_model_raw": _f(qp.get("p_model_raw")), "p_model": p_model, "p_market_fair": p_fair,
        "divergence_pp": round(100 * (p_model - p_fair), 2) if p_model is not None and p_fair is not None else None,
        "ev": _f(qp.get("ev_model")), "ev_conservative": _f(qp.get("ev_conservative_low")),
        "raw_n": _f(qp.get("raw_sample_n") if qp.get("raw_sample_n") is not None else qp.get("starter_sample_n")),
        "effective_n": eff_n, "calibration_level": qp.get("calibration_level"),
        "blocking_reasons": list(qp.get("blocking_reasons") or []), "correlation_axis": qp.get("correlation_axis"),
        "lineup_status": fx.get("lineup_status", "PROBABLE"), "lineup_risk": (fx.get("lineup_risk") or {}).get("level"),
        "role_profile": (extra.get("role_profile") or {}).get("level"), "void_rule": extra.get("void_rule"),
        "void_rule_discrepancy": extra.get("void_rule_discrepancy"), "void_rule_verified": extra.get("void_rule_verified"),
        "prop_flags": list(extra.get("flags") or []),
        "family_has_model": p_model is not None or _f(qp.get("p_model_raw")) is not None,
    }


def flag_row(row: dict[str, Any], *, seen_once_value: bool | None) -> list[str]:
    flags = []
    if row["ev"] is not None and row["ev"] > EV_SUSPICIOUS:
        flags.append("EV_SOSPECHOSO")
    if row["divergence_pp"] is not None and abs(row["divergence_pp"]) > HIGH_DIVERGENCE_PP:
        flags.append("DIVERGENCIA_ALTA")
    if row["odd"] is not None and row["odd"] < LOW_ODD:
        flags.append("CUOTA_BAJA")
    if row["effective_n"] is None or row["effective_n"] < SMALL_EFFECTIVE_N:
        flags.append("MUESTRA_CHICA")
    if row["p_market_fair"] is None:
        flags.append("SIN_DEVIG")
    if not row["is_prop"] and biased_selection(row):
        flags.append("SESGO_MODELO_FAVORECE_SELECCION")
    if seen_once_value:
        flags.append("MERCADO_VISTO_UNA_VEZ")
    if not row["family_has_model"]:
        flags.append("FAMILIA_SIN_MODELO")
    if row["is_prop"]:
        if row["role_profile"] == "ROTA":
            flags.append("PROP_ROL_VARIABLE")
        if row["role_profile"] in ("INESTABLE", "DESCONOCIDO", "NO_DISPONIBLE"):
            flags.append("PROP_ROL_INESTABLE")
        if "PROP_SIN_AJUSTE_RIVAL" in row["prop_flags"] or not row["prop_flags"]:
            flags.append("PROP_SIN_AJUSTE_RIVAL")
        if not row["void_rule_verified"] or row["void_rule_discrepancy"]:
            flags.append("PROP_ANULACION_NO_VERIFICADA")
    return flags


def _load(path: Path) -> dict[str, Any] | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def build_report(packet: dict[str, Any], auto: dict[str, Any] | None, provisional: dict[str, Any] | None,
                 *, db_path: Path | None = None, catalogs: dict[int, dict[str, Any]] | None = None) -> dict[str, Any]:
    index = {(fx["fixture_id"], opt["selection_id"]): (fx, opt)
             for fx in packet.get("fixtures") or [] for opt in fx.get("priced_and_linked_options") or []}
    rows: list[dict[str, Any]] = []
    prov = provisional or {}
    prop_info = {(p["fixture_id"], p["selection_id"]): p
                 for p in (prov.get("props_exploratorios") or []) + (prov.get("en_vigilancia") or [])}
    for cand in (auto or {}).get("candidates") or []:
        fx, opt = index.get((cand["fixture_id"], cand["selection_id"]), (None, None))
        if opt is not None:
            rows.append(build_row("AUTO_QUANT", fx, opt, prop_info.get((cand["fixture_id"], cand["selection_id"]))))
    for section, source in (("candidatos", "PROVISIONAL"), ("props_exploratorios", "PROP_EXPLORATORIO"),
                            ("en_vigilancia", "PROP_EN_VIGILANCIA")):
        for item in prov.get(section) or []:
            fx, opt = index.get((item["fixture_id"], item["selection_id"]), (None, None))
            if opt is not None:
                rows.append(build_row(source, fx, opt, item))
    axes = Counter((r["fixture_id"], r["correlation_axis"]) for r in rows
                   if r["correlation_axis"] and r["source"] in ("AUTO_QUANT", "PROVISIONAL"))
    for row in rows:
        row["flags"] = flag_row(row, seen_once_value=seen_once(db_path, row["fixture_id"], row["selection_id"]))
        if row["source"] in ("AUTO_QUANT", "PROVISIONAL") and axes[(row["fixture_id"], row["correlation_axis"])] >= 2:
            row["flags"].append("CORRELACION")
    inventory = inventory_packet(packet, catalogs or {})
    blocks = Counter(str(reason).split("(")[0] for fx in packet.get("fixtures") or []
                     for opt in fx.get("priced_and_linked_options") or []
                     for reason in ((opt.get("quant_policy") or {}).get("blocking_reasons") or [])[:1])
    return {
        "packet_id": packet.get("packet_id"),
        "options_by_family": {r["family"]: r["en_lote"] for r in inventory["families"] if r["en_lote"]},
        "authorized": inventory["totals"]["autorizadas"],
        "candidates_auto": len((auto or {}).get("candidates") or []),
        "candidates_provisional": len(prov.get("candidatos") or []),
        "props_exploratory": len(prov.get("props_exploratorios") or []),
        "props_watch": len(prov.get("en_vigilancia") or []),
        "provisional_source": prov.get("_source", "ARCHIVO" if provisional else "AUSENTE"),
        "top_blocking_reasons": blocks.most_common(8),
        "ledger_checked": bool(db_path and Path(db_path).is_file()),
        "rows": rows,
        "how_to_read": HOW_TO_READ,
    }


def _fmt(value: Any, digits: int = 3) -> str:
    if value is None:
        return "—"
    return f"{value:.{digits}f}" if isinstance(value, float) else str(value)


def render_markdown(report: dict[str, Any]) -> str:
    lines = [f"# Revisión de prefinalistas · paquete `{report['packet_id']}`", "",
             f"- Opciones evaluadas por familia: " + (", ".join(f"{k} {v}" for k, v in report["options_by_family"].items()) or "—"),
             f"- Autorizadas por el motor: **{report['authorized']}** · candidatos AUTO_QUANT: **{report['candidates_auto']}** · "
             f"provisionales: **{report['candidates_provisional']}** · props exploratorios: {report['props_exploratory']} · "
             f"en vigilancia: {report['props_watch']} (lista provisional: {report['provisional_source']})",
             "- Bloqueos más frecuentes: " + (", ".join(f"{r} ({n})" for r, n in report["top_blocking_reasons"]) or "—"),
             f"- Ledger consultado para `MERCADO_VISTO_UNA_VEZ`: {'sí' if report['ledger_checked'] else 'no'}", "",
             "## Cómo leer esto", "", *report["how_to_read"], "",
             "## Candidatos", "",
             "| Origen | Partido | Mercado | Selección | Cuota | p_raw | p_model | p_fair | Δpp | EV | EVcons | n/neff | Calib. | XI | Riesgo | Rol | Banderas |",
             "|" + "---|" * 17]
    rows = [r for r in report["rows"] if r["source"] in ("AUTO_QUANT", "PROVISIONAL")]
    props = sorted((r for r in report["rows"] if r["source"].startswith("PROP")),
                   key=lambda r: (bool(r["blocking_reasons"]), -(r["ev"] or 0.0)))
    for row in rows + props[:MAX_PROPS_IN_MARKDOWN]:
        lines.append(" | ".join([
            f"| {row['source']}", row["match"], str(row["market"]), str(row["selection"]), _fmt(row["odd"], 2),
            _fmt(row["p_model_raw"]), _fmt(row["p_model"]), _fmt(row["p_market_fair"]), _fmt(row["divergence_pp"], 1),
            _fmt(row["ev"]), _fmt(row["ev_conservative"]), f"{_fmt(row['raw_n'], 0)}/{_fmt(row['effective_n'], 1)}",
            _fmt(row["calibration_level"]), _fmt(row["lineup_status"]), _fmt(row["lineup_risk"]),
            _fmt(row["role_profile"]), ", ".join(row["flags"]) or "—"]) + " |")
    if len(props) > MAX_PROPS_IN_MARKDOWN:
        lines += ["", f"_{len(props) - MAX_PROPS_IN_MARKDOWN} props más en `revision_prefinalistas.json` "
                      "(ordenados: primero sin bloqueo del motor, después por EV)._"]
    if any(r["is_prop"] for r in report["rows"]):
        lines += ["", "> Props: stake 0 (`PROPS_EXPLORATORY_ONLY`). Bwin anula si el jugador no arranca de titular "
                      "(confirmado 2026-12-04); si es titular y sale pronto, la apuesta corre. "
                      "`PROP_ANULACION_NO_VERIFICADA` solo aparece en familias sin política de liquidación local. "
                      "Sin ajuste por rival en el modelo (`PROP_SIN_AJUSTE_RIVAL`)."]
    return "\n".join(lines) + "\n"


def load_report(packet_dir: Path, *, db_path: Path | None) -> dict[str, Any]:
    packet = _load(packet_dir / "lote.json")
    if packet is None:
        raise FileNotFoundError(packet_dir / "lote.json")
    provisional = _load(packet_dir / "prefinalistas_provisionales.json")
    if provisional is None:
        import prematch_hour_batch as batch

        provisional = {**batch._build_provisional_shortlist(packet), "_source": "CALCULADA_EN_MEMORIA"}
    catalogs = {}
    for fx in packet.get("fixtures") or []:
        catalog = _load(packet_dir / "events" / str(fx.get("fixture_id")) / "catalogo.json")
        if catalog:
            catalogs[fx["fixture_id"]] = catalog
    return build_report(packet, _load(packet_dir / "prefinalistas_quant_auto.json"), provisional,
                        db_path=db_path, catalogs=catalogs)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--packet-dir", required=True, type=Path)
    parser.add_argument("--db", type=Path, default=_ROOT / "outputs/ledger/ledger.sqlite",
                        help="Ledger para MERCADO_VISTO_UNA_VEZ (solo lectura)")
    parser.add_argument("--out", type=Path, help="Carpeta de salida (por defecto, la del paquete)")
    args = parser.parse_args(argv)
    report = load_report(args.packet_dir, db_path=args.db)
    out = args.out or args.packet_dir
    out.mkdir(parents=True, exist_ok=True)
    (out / "revision_prefinalistas.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    markdown = render_markdown(report)
    (out / "revision_prefinalistas.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    print(f"revision_prefinalistas: {out / 'revision_prefinalistas.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
