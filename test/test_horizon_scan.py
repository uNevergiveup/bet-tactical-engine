"""Escáner por horizonte (Paso 3 de docs/PLAN_FLUJO_ANTICIPADO.md) con runner falso: sin red."""

from __future__ import annotations

import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
for _extra in (_ROOT, _ROOT / "tools"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

import horizon_scan as hs  # noqa: E402

DAYS = [date(2026, 12, 5), date(2026, 12, 6), date(2026, 12, 7)]


class FakeRunner:
    """Simula los comandos: el día con candidatos publica un lote con 2 candidatos de Nivel A."""

    def __init__(self, candidates_by_day: dict[str, int]) -> None:
        self.candidates_by_day = candidates_by_day
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str]) -> tuple[int, str]:
        self.calls.append(cmd)
        day = cmd[cmd.index("--date") + 1]
        if "phase1-list" in cmd:
            return 0, f"/runs/{day}\n"
        if "hour-batch-prepare" in cmd:
            if cmd[cmd.index("--hour") + 1] == "19:00":
                return 0, f"  lote_json: /runs/{day}/packets/x/lote.json\n"
            return 1, "NO_VERIFIED_FIXTURES_IN_HOUR\n"
        return 0, ""

    def summary(self, lote: Path) -> dict:
        day = lote.parts[2]
        return {"packet_dir": str(lote.parent), "fixtures": 4, "authorized": self.candidates_by_day.get(day, 0),
                "level_a_candidates": self.candidates_by_day.get(day, 0), "options_by_family": {}, "markets_seen": {}}


def _scan(runner: FakeRunner, **kwargs):
    return hs.scan(DAYS, runner=runner, packet_summary=runner.summary, api_spent=lambda _run: 50, **kwargs)


class HorizonScanTests(unittest.TestCase):
    def test_se_detiene_en_el_primer_dia_con_candidatos(self) -> None:
        runner = FakeRunner({"2026-12-06": 2})
        out = _scan(runner)
        self.assertEqual(out["status"], "CANDIDATOS_EN_2026-12-06")
        self.assertEqual([d["date"] for d in out["days"]], ["2026-12-05", "2026-12-06"])
        self.assertEqual(out["days"][1]["level_a_candidates"], 2)
        self.assertFalse(any("2026-12-07" in c for c in runner.calls))
        self.assertEqual(out["api_calls_spent"], 100)

    def test_all_days_recorre_los_tres(self) -> None:
        out = _scan(FakeRunner({"2026-12-06": 2}), all_days=True)
        self.assertEqual(len(out["days"]), 3)

    def test_presupuesto_de_api_excedido_aborta(self) -> None:
        runner = FakeRunner({})
        out = _scan(runner, max_api_calls=hs.estimate_day_api_calls() + 10)
        self.assertTrue(out["status"].startswith("ABORTADO_PRESUPUESTO_API"))
        self.assertEqual(len(out["days"]), 1)

    def test_lote_vacio_se_anota_como_error_de_hora_sin_abortar(self) -> None:
        out = _scan(FakeRunner({}))
        self.assertEqual(out["status"], "SIN_CANDIDATOS_EN_HORIZONTE")
        self.assertIn("prepare 15:00 exit=1", out["days"][0]["errors"])

    def test_plan_only_imprime_comandos_y_estimacion_sin_ejecutar(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(hs.main(["--plan-only", "--start-date", "2026-12-05", "--max-days", "2"]), 0)
        plan = json.loads(buf.getvalue())
        self.assertEqual(len(plan["days"]), 2)
        self.assertEqual(plan["days"][0]["phase1"][2:5], ["phase1-run", "--date", "2026-12-05"])
        self.assertEqual([c[c.index("--hour") + 1] for c in plan["days"][0]["prepare"]],
                         ["15:00", "17:00", "19:00", "21:00", "23:00"])
        self.assertEqual(plan["estimate_api_calls_total"], 2 * hs.estimate_day_api_calls())
        self.assertEqual(len(plan["recapture"]), 3)

    def test_execute_exige_confirm_external(self) -> None:
        with self.assertRaises(SystemExit), redirect_stdout(io.StringIO()):
            import contextlib
            with contextlib.redirect_stderr(io.StringIO()):
                hs.main(["--execute", "--start-date", "2026-12-05"])


if __name__ == "__main__":
    unittest.main()
