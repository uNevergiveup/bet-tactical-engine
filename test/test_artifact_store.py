import json
import sqlite3
import tarfile
import tempfile
from contextlib import closing
import unittest
from datetime import datetime, timezone
from pathlib import Path

from bet_engine.ledger import artifact_store, llm_pivots, pick_ranking, store


def _closing_folder(root: Path, run: str, fid: int) -> Path:
    folder = root / "outputs" / "discovery" / run / "hour_batches" / "x" / "refresh" / "r1" / str(fid)
    folder.mkdir(parents=True)
    (folder / "resultado_cierre_llm.md").write_text("# cierre\n```json\n{}\n```\n", encoding="utf-8")
    (folder / "numeros_motor.json").write_text(json.dumps({"filas": [{"selection_id": "s1", "ancla": 0.6}]}),
                                               encoding="utf-8")
    (folder / "catalogo_cierre.json").write_text(json.dumps({"entries": [{"selection_id": "s1", "odd": 1.5}]})
                                                 + " " * 2048, encoding="utf-8")
    return folder


class ArtifactStoreTests(unittest.TestCase):
    def test_decision_guarda_cierre_y_se_lee_sin_disco(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db = root / "outputs" / "ledger" / "ledger.sqlite"
            folder = _closing_folder(root, "2026-12-01_run", 7)
            response = folder / "resultado_cierre_llm.md"
            store.upsert_llm_decision(db, {"fixture_id": 7, "refresh_id": "r1", "decision": "NO_BET",
                                           "response_path": str(response)})
            before = pick_ranking.signals_for_folder(folder, db)
            for name in ("numeros_motor.json", "catalogo_cierre.json", "resultado_cierre_llm.md"):
                (folder / name).unlink()
            self.assertEqual(pick_ranking.signals_for_folder(folder, db), before)
            self.assertIn("s1", before)
            self.assertEqual(artifact_store.read_text(response, db), "# cierre\n```json\n{}\n```\n")
            self.assertEqual(pick_ranking.signals_for_folder(folder), {})

    def test_research_y_backfill_idempotente(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db = root / "outputs" / "ledger" / "ledger.sqlite"
            report = root / "r.md"
            report.write_text("informe", encoding="utf-8")
            store.upsert_research_report(db, {"fixture_id": 3, "source": "gemini", "audit_status": "ACCEPTED",
                                              "file_path": str(report)})
            score = root / "outputs" / "ledger" / "final_scores" / "3" / "liquidacion.json"
            score.parent.mkdir(parents=True)
            score.write_text(json.dumps({"final_score": {"hg": 2, "ag": 1}}), encoding="utf-8")
            res = artifact_store.backfill(db, root / "outputs")
            self.assertEqual(res["por_tipo"]["RESEARCH_REPORT"], {"unchanged": 1})
            self.assertEqual(res["por_tipo"]["FINAL_SCORE"], {"stored": 1})
            again = artifact_store.backfill(db, root / "outputs")
            self.assertEqual(again["por_tipo"]["FINAL_SCORE"], {"unchanged": 1})
            score.unlink()
            from bet_engine.ledger.paper_settlement import _find_final_score

            self.assertEqual(_find_final_score(root / "outputs", 3), {"hg": 2, "ag": 1})

    def test_archive_runs_respeta_pendientes_y_lo_no_guardado(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out = root / "outputs"
            db = out / "ledger" / "ledger.sqlite"
            closed = _closing_folder(root, "2026-12-01_cerrada", 1)
            pending = _closing_folder(root, "2026-12-02_pendiente", 2)
            for folder in (closed, pending):
                (folder / "estado.json").write_text("x" * 4096, encoding="utf-8")
            store.init_db(db)
            llm_pivots.ensure_table(db)
            with closing(sqlite3.connect(db)) as conn:
                conn.execute("INSERT INTO llm_pivots (fixture_id, refresh_id, selection_id, kind, registered_at_utc, "
                             "odd_at_pivot, response_path) VALUES (2, 'r1', 's1', 'RESPALDO', 'x', 1.5, ?)",
                             (str(pending / "resultado_cierre_llm.md"),))
                conn.commit()
            now = datetime(2026, 12, 18, tzinfo=timezone.utc)
            # Sin backfill el catálogo de cierre no está en la BD y no se comprime.
            res = artifact_store.archive_runs(db, out / "discovery", min_bytes=1024, today=now, dry_run=True)
            by_run = {r["run"]: r for r in res["corridas"]}
            self.assertEqual(by_run["2026-12-02_pendiente"]["estado"], "PENDIENTES")
            self.assertEqual(by_run["2026-12-01_cerrada"]["archivos"], 1)
            store.upsert_llm_decision(db, {"fixture_id": 1, "refresh_id": "r1",
                                           "response_path": str(closed / "resultado_cierre_llm.md")})
            res = artifact_store.archive_runs(db, out / "discovery", min_bytes=1024, today=now)
            run = out / "discovery" / "2026-12-01_cerrada"
            self.assertEqual({r["run"]: r["estado"] for r in res["corridas"]}["2026-12-01_cerrada"], "ARCHIVADO")
            self.assertFalse((closed / "estado.json").exists())
            self.assertFalse((closed / "catalogo_cierre.json").exists())
            self.assertTrue((closed / "resultado_cierre_llm.md").exists())
            with tarfile.open(run / artifact_store.ARCHIVE_NAME) as tar:
                self.assertEqual(len(tar.getnames()), 2)
            self.assertIn("s1", pick_ranking.signals_for_folder(closed, db))
            self.assertTrue((pending / "estado.json").exists())


if __name__ == "__main__":
    unittest.main()
