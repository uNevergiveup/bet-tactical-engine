"""Copia de seguridad del ledger (paso 9 del plan)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from bet_engine.ledger import store

_spec = importlib.util.spec_from_file_location("backup_ledger", Path(__file__).resolve().parents[1] / "tools" / "backup_ledger.py")
bk = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bk)

NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)


class BackupTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        self.root = self.tmp / "repo"
        (self.root / "config/calibration").mkdir(parents=True)
        (self.root / "config/calibration/a.json").write_text("{}", encoding="utf-8")
        (self.root / "config/.env").write_text("SECRETO=1", encoding="utf-8")
        (self.root / "audit/x").mkdir(parents=True)
        (self.root / "audit/x/d.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        (self.root / "audit/x/n.txt").write_text("no", encoding="utf-8")
        (self.root / "outputs/discovery").mkdir(parents=True)
        (self.root / "outputs/discovery/c.json").write_text("{}", encoding="utf-8")
        self.db = self.tmp / "l.sqlite"
        store.upsert_observation(self.db, {"fixture_id": 1, "selection_id": "S", "odd_open": 2.0})
        self.dest = self.tmp / "dest"
        self.dest.mkdir()

    def test_manifiesto_coincide_y_sin_env(self) -> None:
        target = bk.make_backup(self.dest, self.db, root=self.root, now=NOW)
        manifest = json.loads((target / "MANIFEST.json").read_text(encoding="utf-8"))
        paths = {f["path"] for f in manifest["files"]}
        self.assertEqual(paths, {"ledger/ledger.sqlite", "config/calibration/a.json", "audit/x/d.csv"})
        for f in manifest["files"]:
            p = target / f["path"]
            self.assertEqual(p.stat().st_size, f["size"])
            self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), f["sha256"])
        self.assertFalse(any(".env" in p or "discovery" in p for p in paths))
        self.assertFalse(list(target.rglob(".env*")))
        copied = store.fetch_rows(target / "ledger/ledger.sqlite")
        self.assertEqual(len(copied), 1)

    def test_aborta_si_destino_existe(self) -> None:
        bk.make_backup(self.dest, self.db, root=self.root, now=NOW)
        with self.assertRaises(FileExistsError):
            bk.make_backup(self.dest, self.db, root=self.root, now=NOW)

    def test_dest_inexistente(self) -> None:
        with self.assertRaises(FileNotFoundError):
            bk.make_backup(self.tmp / "nada", self.db, root=self.root, now=NOW)


if __name__ == "__main__":
    unittest.main()
