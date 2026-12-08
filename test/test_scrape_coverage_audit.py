"""Auditoría de cobertura del scraper (Paso 1 de docs/PLAN_FLUJO_ANTICIPADO.md)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
for extra in (_ROOT, _ROOT / "tools"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from scrape_coverage_audit import audit, normalize_header, render_markdown  # noqa: E402


def _entries(markets: dict[str, tuple[str, int]], *, odd: str | None = "1.90") -> list[dict]:
    rows = []
    for header, (family, n) in markets.items():
        for i in range(n):
            rows.append({"market_header_literal": header, "market_family": family,
                         "selection_literal": f"s{i}", "odd": odd})
    return rows


def _base_markets(extra: dict[str, tuple[str, int]] | None = None, size: int = 10) -> dict[str, tuple[str, int]]:
    markets = {f"Mercado goles {i}": ("GOALS_FT", 2) for i in range(size)}
    markets.update(extra or {})
    return markets


def _write_packet(root: Path, packet: str, fixtures: list[tuple[int, str, list[dict], dict | None]]) -> None:
    pdir = root / "hour_batches" / "2026-12-05_1800" / "packets" / packet
    lote = {"packet_id": packet, "created_at_utc": "2026-12-04T10:00:00+00:00", "fixtures": []}
    for fid, comp, entries, coverage in fixtures:
        edir = pdir / "events" / str(fid)
        edir.mkdir(parents=True, exist_ok=True)
        catalog = {"captured_at_utc": "2026-12-04T09:00:00+00:00", "entries": entries,
                   "capture_coverage": coverage or {"status": "GAPS_RECORDED", "declared_selection_rows": len(entries),
                                                    "parsed_selection_rows": len(entries), "gaps": {}}}
        (edir / "catalogo.json").write_text(json.dumps(catalog), encoding="utf-8")
        lote["fixtures"].append({"fixture_id": fid, "home": f"H{fid}", "away": f"A{fid}",
                                 "football_context": {"competition": comp}})
    (pdir / "lote.json").write_text(json.dumps(lote), encoding="utf-8")


class ScrapeCoverageAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _flags(self, report: dict, fid: int) -> list[str]:
        return next(r["flags"] for r in report["rows"] if r["fixture_id"] == fid)

    def test_catalogo_completo_sin_banderas(self) -> None:
        shots = {"Tiros totales": ("SHOTS_TOTAL", 2)}
        _write_packet(self.root, "p1", [(1, "Liga A", _entries(_base_markets(shots)), None),
                                        (2, "Liga A", _entries(_base_markets(shots)), None)])
        report = audit(self.root)
        self.assertEqual(self._flags(report, 1), [])
        self.assertEqual(report["competition_family_matrix"]["Liga A"], {"GOALS_FT": 2, "SHOTS_TOTAL": 2})

    def test_catalogo_truncado_en_un_tope(self) -> None:
        _write_packet(self.root, "p1", [(1, "Liga A", _entries(_base_markets(size=25)), None)])
        report = audit(self.root, caps=[25])
        self.assertIn("COINCIDE_CON_TOPE(markets=25)", self._flags(report, 1))

    def test_familia_ausente_en_competicion_que_la_ofrece(self) -> None:
        shots = {"Tiros totales": ("SHOTS_TOTAL", 2)}
        _write_packet(self.root, "p1", [(1, "Liga A", _entries(_base_markets(shots)), None),
                                        (2, "Liga A", _entries(_base_markets(shots)), None),
                                        (3, "Liga A", _entries(_base_markets()), None)])
        report = audit(self.root)
        self.assertIn("FAMILIA_AUSENTE(SHOTS_TOTAL:2/2)", self._flags(report, 3))
        self.assertFalse(any(f.startswith("FAMILIA_AUSENTE") for f in self._flags(report, 1)))

    def test_sin_tiros_en_competicion_que_no_los_ofrece_no_marca(self) -> None:
        _write_packet(self.root, "p1", [(1, "Liga A", _entries(_base_markets({"Tiros": ("SHOTS_TOTAL", 2)})), None),
                                        (2, "Liga B", _entries(_base_markets()), None),
                                        (3, "Liga B", _entries(_base_markets()), None)])
        report = audit(self.root)
        self.assertEqual(self._flags(report, 2), [])
        self.assertNotIn("SHOTS_TOTAL", report["competition_family_matrix"]["Liga B"])

    def test_pocos_mercados_y_mercado_de_una_seleccion_y_sin_cuota(self) -> None:
        small = _entries({"Único": ("UNMAPPED_COMMERCIAL_MARKET", 1)}) + _entries({"Sin precio": ("GOALS_FT", 2)}, odd=None)
        _write_packet(self.root, "p1", [(1, "Liga A", _entries(_base_markets(size=20)), None),
                                        (2, "Liga A", _entries(_base_markets(size=20)), None),
                                        (3, "Liga A", small, None)])
        flags = self._flags(audit(self.root), 3)
        self.assertTrue(any(f.startswith("POCOS_MERCADOS") for f in flags))
        self.assertIn("MERCADO_DE_UNA_SELECCION(1)", flags)
        self.assertIn("SELECCIONES_SIN_CUOTA(2)", flags)

    def test_huecos_declarados_por_el_catalogo(self) -> None:
        coverage = {"status": "GAPS_RECORDED", "declared_selection_rows": 30, "parsed_selection_rows": 20,
                    "gaps": {"scroll_bottom_not_reached": True, "unavailable_options": 3}}
        _write_packet(self.root, "p1", [(1, "Liga A", _entries(_base_markets()), coverage)])
        row = audit(self.root)["rows"][0]
        self.assertTrue(row["summary"]["capture_stats"]["truncated"])
        self.assertIn("CAPTURA_CON_HUECOS(scroll_bottom_not_reached)", row["flags"])

    def test_ultima_captura_por_fixture_y_markdown(self) -> None:
        _write_packet(self.root, "p1", [(1, "Liga A", _entries(_base_markets()), None)])
        report = audit(self.root)
        self.assertEqual(report["fixtures"], 1)
        self.assertIn("Matriz competición × familia", render_markdown(report))
        self.assertEqual(normalize_header("Total de goles 2,5 | 1ª parte"), "Total de goles N")


if __name__ == "__main__":
    unittest.main()
