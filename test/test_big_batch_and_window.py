"""Ventana 12:00–04:00, rejilla de lotes de 2 h y tope ampliado en lotes grandes (decisión del usuario, 2026-12-23)."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import prematch_console as console
import prematch_hour_batch as batch
import prematch_steps as steps
from bet_engine.ledger import llm_pivots, picks_view

TZ = steps.trial.TZ


def _run(root, begin, end):
    run = Path(root) / "run"
    run.mkdir()
    steps._atomic_json(run / "fixtures.json", {"window": {"start_madrid": begin + " x", "end_madrid": end + " x"}})
    return run


class GridTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = _run(tmp.name, "2026-12-24T12:00:00", "2026-12-25T04:00:00")

    def _slot(self, hour, day=24):
        return datetime(2026, 12, day, hour, tzinfo=TZ)

    def test_rejilla_y_ultimo_lote(self):
        grid = batch.batch_grid(*batch._window_bounds(self.run_dir, steps))
        self.assertEqual([s.hour for s in grid], [12, 14, 16, 18, 20, 22])
        ends = [batch._batch_end(self.run_dir, steps, s) for s in grid]
        self.assertEqual(ends[:-1], grid[1:])  # sin huecos ni solapes
        self.assertEqual(ends[-1], self._slot(4, 25))

    def test_jornada_anterior_sigue_por_horas(self):
        self.assertIsNone(batch.batch_grid(datetime(2026, 12, 23, 15, tzinfo=TZ), datetime(2026, 12, 24, 3, tzinfo=TZ)))

    def test_hora_fuera_de_la_rejilla(self):
        args = SimpleNamespace(hour=self._slot(13).time(), date=None)
        with mock.patch.object(steps, "_resolve_eval_dir", return_value=(None, self.run_dir, None, None)):
            with self.assertRaisesRegex(ValueError, "HOUR_NOT_IN_BATCH_GRID"):
                batch._scope(args, steps, None)

    def _list(self, kickoffs, now):
        rows = [{"fixture_id": i, "identity_state": "VERIFIED", "kickoff_utc": k.isoformat()} for i, k in enumerate(kickoffs)]
        with mock.patch.object(steps, "_load_major_doc", return_value=(None, {})), \
                mock.patch.object(steps, "_bwin_reconcile_records", return_value={"all": rows}):
            return console.list_batches(steps, self.run_dir, now)

    def test_lista_incluye_las_cuatro_en_punto_y_cada_partido_una_vez(self):
        kickoffs = [self._slot(12), self._slot(13), self._slot(22), self._slot(1, 25), self._slot(4, 25)]
        rows = self._list(kickoffs, self._slot(2))
        self.assertEqual([(b["hour"], b["fixture_ids"]) for b in rows], [("12:00", [0, 1]), ("22:00", [2, 3, 4])])

    def test_ultimo_lote_visible_hasta_su_ultimo_partido(self):
        kickoffs = [self._slot(22), self._slot(3, 25)]
        self.assertFalse(self._list(kickoffs, self._slot(1, 25))[0]["hidden"])
        self.assertTrue(self._list(kickoffs, self._slot(3, 25) + timedelta(minutes=1))[0]["hidden"])


class ExtraTests(unittest.TestCase):
    def _packet(self, n, day="2026-12-24"):
        return {"packet_id": "a" * 32, "eval_dir": "/r", "hour_madrid": f"{day}T14:00:00+01:00", "fixtures": [
            {"fixture_id": i, "status": "REVISABLE", "priced_and_linked_options": [{"selection_id": f"S{i}"}]}
            for i in range(n)]}

    def _read(self, n, roles, day="2026-12-24"):
        packet = self._packet(n, day)
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            out = folder / "packets" / packet["packet_id"]
            out.mkdir(parents=True)
            (out / "lote.json").write_text(json.dumps(packet))
            (out / "prefinalistas.json").write_text(json.dumps({"packet_id": packet["packet_id"], "candidates": [
                {"fixture_id": i, "selection_id": f"S{i}", "role": r, "case_for": "t", "lineup_condition": "c"}
                for i, r in enumerate(roles)]}))
            return batch._read_shortlist(steps, Path("/r"), datetime.fromisoformat(packet["hour_madrid"]), folder,
                                         out / "prefinalistas.json")[1]

    FULL = ["prefinalist"] * 3 + ["reserve"]

    def test_seis_en_lote_grande_y_pasan_por_todo(self):
        self.assertEqual(len(self._read(11, self.FULL + ["extra", "extra"])), 6)

    def test_rechazos(self):
        for n, roles, day in ((10, self.FULL + ["extra"], "2026-12-24"), (11, self.FULL + ["extra"], "2026-12-23"),
                              (11, ["prefinalist", "extra"], "2026-12-24"), (12, self.FULL + ["extra"] * 3, "2026-12-24"),
                              (12, self.FULL + ["extra", "paper", "paper"], "2026-12-24")):
            with self.subTest(n=n, roles=roles, day=day), self.assertRaises(ValueError):
                self._read(n, roles, day)

    def test_encargo_segun_tamano(self):
        self.assertIn('"extra"', batch._additional_candidates_line(self._packet(11)))
        self.assertIn('"paper"', batch._additional_candidates_line(self._packet(10)))

    def test_respaldo_del_extra_va_en_papel(self):
        rows = [{"id": 1, "fixture_id": 1, "origin": "LLM", "role": "extra", "created_at_utc": "1"},
                {"id": 2, "fixture_id": 2, "origin": "LLM", "role": "extra", "created_at_utc": "1"},
                {"id": 3, "fixture_id": 2, "origin": "LLM", "role": "prefinalist", "created_at_utc": "2"},
                {"id": 4, "fixture_id": 1, "origin": "PYTHON", "role": "prefinalist", "created_at_utc": "3"}]
        self.assertEqual(llm_pivots.paper_backup_fixtures(rows), {1})
        pick = picks_view._pick("RESPALDO_PAPEL", selection_id="x")
        self.assertFalse(pick["es_apuesta"])
        self.assertEqual(picks_view._playable([pick], {})["sin_pick_jugable_motivo"], "RESPALDO_SOLO_EN_PAPEL")


if __name__ == "__main__":
    unittest.main()
