"""Fija del día y fija del lote (2027-01-02): cierre, papel, cuentas, freno y exportación."""
import json
import sqlite3
import sys
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import public_history_export as phe  # noqa: E402
from bet_engine.ledger import daily_pick as dp  # noqa: E402
from bet_engine.ledger import llm_pivots, picks_view, placed_bets  # noqa: E402
from test_pick_validity import LedgerCase as _LedgerCase  # noqa: E402


def t(hour, minute=0, day=20):
    return datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)


class DailyCase(_LedgerCase):
    def setUp(self):
        super().setUp()
        self.config(desde="2026-12-20")

    def config(self, **doc):
        path = Path(self.tmp.name) / f"fija{len(list(Path(self.tmp.name).glob('fija*')))}.json"
        path.write_text(json.dumps(doc), encoding="utf-8")
        patch = mock.patch.object(dp, "CONFIG", path)
        patch.start()
        self.addCleanup(patch.stop)

    def sql(self, statement, *params):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute(statement, params)
            conn.commit()

    def add(self, fid, sel, p, kick, at, *, odd=1.5, packet="P", refresh="R1", save=True):
        """Importa un cierre como lo hace `check-cierre-decision`: registra el respaldo y rehace las fijas."""
        with closing(sqlite3.connect(self.db)) as conn:
            known = conn.execute("SELECT 1 FROM fixtures WHERE fixture_id = ?", (fid,)).fetchone()
        if not known:
            self.fixture(fid, kick.isoformat())
            self.sql("INSERT INTO shortlist_candidates (packet_id, origin, fixture_id, selection_id, role, match_name,"
                     " kickoff_madrid, hour_madrid, created_at_utc, updated_at_utc) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     packet, "LLM", fid, f"c{fid}", "prefinalist", "L vs V", kick.isoformat(), kick.isoformat(),
                     at.isoformat(), at.isoformat())
        out = llm_pivots.record_pivots(
            self.db, fixture_id=fid, refresh_id=f"{refresh}#RESPALDO", kickoff_utc=kick.isoformat(), llm_decision="NO_BET",
            vetoed_selection_id=None, kind="RESPALDO", now_utc=at.isoformat(),
            pivots=[{"selection_id": sel, "reason": "r", "odd_at_pivot": odd, "market_family": "GOALS_FT", "p_llm": p,
                     "p_anchor": p, "context_pp": 0.0, "market_header_literal": "M", "selection_literal": sel}])
        if save:
            dp.capture(self.db, at)
        return out

    def today(self, now):
        return dp.view(self.db, now)["fija_dia"]

    def match(self, fid, now):
        return next(m for m in picks_view.list_picks(self.db, now=now)["matches"] if m["fixture_id"] == fid)

    def result(self, sel, won):
        self.sql("UPDATE llm_pivots SET result=?, settlement_status='SETTLED', profit_units=odd_at_pivot * ? - 1, "
                 "settled_utc='2026-12-21T09:00:00+00:00' WHERE selection_id=?", int(won), int(won), sel)


class LockTest(DailyCase):
    def test_provisional_until_ten_minutes_before_the_first_ready_match(self):
        self.add(1, "a", 0.66, t(15), t(11))
        self.add(2, "b", 0.70, t(20), t(13))
        fix = self.today(t(13))
        self.assertEqual((fix["estado"], fix["selection_id"], fix["candidatos"]), ("PROVISIONAL", "b", 2))
        self.assertEqual(dp.parse_utc(fix["cierre_utc"]), t(14, 50))
        self.assertEqual(self.today(t(14, 49))["estado"], "PROVISIONAL")
        self.assertEqual(self.today(t(14, 50))["estado"], "CERRADA")
        # Un pick más probable guardado después del cierre va a papel.
        self.add(3, "c", 0.90, t(21), t(16))
        self.assertEqual((self.today(t(16))["selection_id"], self.today(t(16))["candidatos"]), ("b", 2))
        plays = {f: self.match(f, t(16))["pick_jugable"] for f in (1, 2, 3)}
        self.assertEqual({f: (p["unidades"], p["papel_motivo"], p["fija"]) for f, p in plays.items()},
                         {1: (0.0, "FUERA_DE_FIJA", None), 2: (1.0, None, "CERRADA"), 3: (0.0, "GUARDADO_TARDE", None)})

    def test_match_without_final_analysis_in_time_does_not_set_the_hour(self):
        # El primer partido del día se cerró 5 minutos antes de empezar: ni compite ni adelanta la hora.
        self.add(1, "a", 0.90, t(15), t(14, 55))
        self.assertEqual(self.today(t(14, 56))["estado"], "SIN_FIJA")
        self.add(2, "b", 0.60, t(20), t(17))
        fix = self.today(t(17))
        self.assertEqual((fix["selection_id"], fix["candidatos"], dp.parse_utc(fix["cierre_utc"])), ("b", 1, t(19, 50)))

    def test_never_rebuilt_after_the_hour(self):
        self.add(1, "a", 0.66, t(15), t(11), save=False)
        self.add(2, "b", 0.70, t(20), t(16))  # primera vez que se guarda: la hora (14:50) ya pasó
        self.assertEqual(self.today(t(16))["estado"], "SIN_FIJA")
        self.assertEqual(self.match(2, t(16))["pick_jugable"]["unidades"], 0.0)

    def test_tie_goes_to_the_earlier_match_and_small_hours_belong_to_the_day_before(self):
        self.add(1, "a", 0.70, t(1, day=21), t(11))  # 02:00 de Madrid: jornada del 20
        self.add(2, "b", 0.70, t(20), t(12))
        fix = self.today(t(12))
        self.assertEqual((fix["jornada"], fix["selection_id"], fix["candidatos"]), ("2026-12-20", "b", 2))
        self.assertEqual(dp.matchday(t(4, 59, day=21)), date(2026, 12, 20))
        self.assertEqual(dp.matchday(t(5, day=21)), date(2026, 12, 21))

    def test_withdrawn_before_the_hour_leaves_and_another_takes_its_place(self):
        self.add(1, "a", 0.80, t(15), t(11))
        self.add(2, "b", 0.60, t(20), t(11))
        self.sql("UPDATE llm_pivots SET settlement_status='WITHDRAWN' WHERE selection_id='a'")
        dp.capture(self.db, t(12))
        fix = self.today(t(12))
        self.assertEqual((fix["selection_id"], dp.parse_utc(fix["cierre_utc"])), ("b", t(19, 50)))
        self.sql("UPDATE llm_pivots SET settlement_status='WITHDRAWN' WHERE selection_id='b'")
        dp.capture(self.db, t(13))
        self.assertEqual(self.today(t(13))["estado"], "SIN_FIJA")

    def test_low_odd_never_competes(self):
        self.add(1, "a", 0.85, t(15), t(11), odd=1.2)
        self.assertEqual(self.today(t(12))["estado"], "SIN_FIJA")

    def test_each_batch_has_its_own_in_paper(self):
        self.add(1, "a", 0.66, t(15), t(11), packet="P1")
        self.add(2, "b", 0.70, t(20), t(11), packet="P2")
        lots = {b["packet_id"]: b["fija_lote"] for b in picks_view.list_picks(self.db, now=t(15))["lotes"]}
        self.assertEqual({k: (v["selection_id"], v["estado"], v["en_papel"], v["unidades"]) for k, v in lots.items()},
                         {"P1": ("a", "CERRADA", True, None), "P2": ("b", "PROVISIONAL", True, None)})


class FrozenTest(DailyCase):
    def setUp(self):
        super().setUp()
        self.add(1, "a", 0.66, t(15), t(11))
        self.add(2, "b", 0.70, t(20), t(11), odd=1.5)

    def test_same_refresh_cannot_change_or_delete_the_closed_pick(self):
        self.assertEqual(self.add(2, "b", 0.50, t(20), t(16), odd=1.9)["frozen"], 1)
        self.add(2, "z", 0.95, t(20), t(17))  # misma respuesta con otra selección: la fila de la fija no se borra
        fix = self.today(t(17))
        self.assertEqual((fix["selection_id"], fix["cuota"], fix["descartada_despues"]), ("b", 1.5, True))
        play = self.match(2, t(17))["pick_jugable"]
        self.assertEqual((play["selection_id"], play["cuota"], play["unidades"]), ("b", 1.5, 1.0))

    def test_before_the_hour_it_still_changes(self):
        self.add(2, "b", 0.72, t(20), t(12), odd=1.6)
        self.assertEqual((self.today(t(12))["cuota"], self.today(t(12))["probabilidad"]), (1.6, 0.72))

    def test_discarded_later_still_counts(self):
        llm_pivots.record_backup_discard(self.db, fixture_id=2, refresh_id="R2", kickoff_utc=t(20).isoformat(),
                                         reason="once", now_utc=t(18).isoformat())
        dp.capture(self.db, t(18))
        self.assertTrue(self.today(t(18))["descartada_despues"])
        self.assertEqual(self.match(2, t(18))["pick_jugable"]["unidades"], 1.0)
        self.result("b", False)
        self.assertEqual(llm_pivots.backup_report(self.db, now_utc=t(10, day=21).isoformat())["balance"]["v2"]["unidades"], -1.0)

    def test_withdrawn_after_the_hour_is_zero_and_has_no_replacement(self):
        self.sql("UPDATE llm_pivots SET settlement_status='WITHDRAWN' WHERE selection_id='b'")
        dp.capture(self.db, t(18))
        fix = self.today(t(18))
        self.assertEqual((fix["selection_id"], fix["resultado"], fix["unidades"]), ("b", "RETIRADA", 0.0))
        self.assertEqual(self.match(1, t(18))["pick_jugable"]["unidades"], 0.0)


class AccountsTest(DailyCase):
    def test_only_the_daily_pick_moves_the_new_balance_and_the_brake_starts_from_zero(self):
        for i in range(6):  # v1: seis perdidos, carril en pausa
            self.record(100 + i, f"v{i}", at=t(10, day=10 + i).isoformat(), kick=t(20, day=10 + i).isoformat())
            self.result(f"v{i}", False)
        before = llm_pivots.backup_report(self.db, now_utc=t(10, day=19).isoformat())
        self.assertEqual((before["lane"]["state"], before["lane"]["balance_units"]), ("PAUSADO", -6.0))
        self.add(1, "a", 0.66, t(15), t(11))
        self.add(2, "b", 0.70, t(20), t(11))
        after = llm_pivots.backup_report(self.db, now_utc=t(16).isoformat())
        self.assertEqual((after["lane"]["state"], after["lane"]["balance_units"], after["lane_v1"]["state"]),
                         ("JUGABLE", 0.0, "PAUSADO"))
        self.result("a", False)
        self.result("b", True)
        bal = llm_pivots.backup_report(self.db, now_utc=t(10, day=21).isoformat())["balance"]
        self.assertEqual((bal["v1"]["unidades"], bal["v2"]["unidades"], bal["v2"]["liquidados"], bal["total"]["unidades"]),
                         (-6.0, 0.5, 1, -5.5))
        self.assertEqual((bal["v1"]["hasta"], bal["v2"]["desde"]), ("2026-12-19", "2026-12-20"))

    def test_resume_belongs_to_the_running_account(self):
        for i in range(6):
            self.add(i + 1, f"s{i}", 0.7, t(20, day=20 + i), t(11, day=20 + i))
            self.result(f"s{i}", False)
        now = t(10, day=27).isoformat()
        self.assertEqual(llm_pivots.backup_report(self.db, now_utc=now)["lane"]["state"], "PAUSADO")
        self.assertEqual(llm_pivots.resume_backup_lane(self.db, "revisado", now_utc=now)["state"], "JUGABLE")
        self.assertEqual([r["lane"] for r in llm_pivots.lane_reviews(self.db, dp.LANE_DAY)], ["FIJA_DIA"])
        self.assertEqual(llm_pivots.lane_reviews(self.db), [])

    def test_report_compares_with_chance(self):
        self.add(1, "a", 0.66, t(15), t(11))
        self.add(2, "b", 0.70, t(20), t(11))
        self.result("a", False)
        self.result("b", True)
        r = dp.report(self.db, t(10, day=21))
        self.assertEqual((r["fija_dia"]["aciertos"], r["fija_dia"]["aciertos_al_azar"]), (1, 0.5))
        self.assertTrue(r["estado"].startswith("ACUMULANDO (1/30"))

    def test_bet_on_a_paper_pick_is_warned(self):
        self.add(1, "a", 0.66, t(15), t(11))
        self.add(2, "b", 0.70, t(20), t(11))
        self.assertTrue(any(w.startswith("NO_ES_LA_FIJA") for w in placed_bets._lane_warnings(self.db, 1, "a")))
        self.assertFalse(any(w.startswith("NO_ES_LA_FIJA") for w in placed_bets._lane_warnings(self.db, 2, "b")))


class InactiveTest(DailyCase):
    def test_without_a_date_nothing_is_written_and_every_pick_keeps_its_unit(self):
        self.config(desde=None)
        self.add(1, "a", 0.66, t(15), t(11))
        self.add(2, "b", 0.70, t(20), t(11))
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='daily_picks'").fetchone())
        doc = picks_view.list_picks(self.db, now=t(12))
        self.assertEqual([m["pick_jugable"]["unidades"] for m in doc["matches"]], [1.0, 1.0])
        self.assertEqual((doc["fija_dia"]["estado"], doc["fijas_dia"], doc["balance"]["v2"]["desde"]), ("INACTIVA", [], None))

    def test_days_before_the_date_stay_as_they_were(self):
        self.config(desde="2026-12-21")
        self.add(1, "a", 0.66, t(15), t(11))
        self.add(2, "b", 0.70, t(20, day=21), t(11))  # el de mañana ya va por fija
        self.assertEqual(self.today(t(12))["estado"], "INACTIVA")
        self.assertEqual([self.match(f, t(12))["pick_jugable"]["serie"] for f in (1, 2)], ["v1", "v2"])
        self.assertEqual([d["jornada"] for d in dp.view(self.db, t(12))["fijas_dia"]], ["2026-12-21"])

    def test_broken_file_is_an_error_not_a_silent_return_to_one_unit_each(self):
        self.config(desde="mañana")
        with self.assertRaisesRegex(ValueError, "fija_dia.json"):
            dp.start()


class ExportTest(DailyCase):
    def doc(self, now):
        root = Path(self.tmp.name)
        with phe.read_only_sqlite():
            view = picks_view.list_picks(self.db, outputs_root=root, now=now)
        return phe.build(phe.collect(self.db, root, view), open_=phe.collect_open(self.db, view),
                         fija_desde=dp.start())

    def test_open_shows_every_pick_with_its_label(self):
        self.add(1, "a", 0.66, t(15), t(11))
        self.add(2, "b", 0.70, t(20), t(11))

        def labels(now):
            return {m["pick"]["seleccion"]: (m["pick"]["etiqueta"], m["pick"]["fija_cierre_utc"]) for m in self.doc(now)["abiertos"]}

        lock = phe._iso_utc(t(14, 50).isoformat())
        self.assertEqual(labels(t(12)), {"a": ("FIJA_POR_DECIDIR", lock), "b": ("FIJA_POR_DECIDIR", lock)})
        self.assertEqual(labels(t(14, 55)), {"a": ("EN_PAPEL", None), "b": ("FIJA_DIA", None)})
        self.add(3, "c", 0.90, t(21), t(16))  # cerrado después de decidir la fija
        self.assertEqual(labels(t(16, 5))["c"], ("EN_PAPEL", None))

    def test_open_labels_do_not_reveal_the_brake(self):
        self.add(1, "a", 0.66, t(15), t(11))
        self.add(2, "b", 0.70, t(20), t(11))
        with phe.read_only_sqlite():
            view = picks_view.list_picks(self.db, now=t(14, 55))
        for m in view["matches"]:
            m["pick_jugable"]["carril"] = {"state": "PAUSADO"}
        got = {m["picks"][0]["selection_id"]: m["picks"][0]["etiqueta"] for m in phe.collect_open(self.db, view)}
        self.assertEqual(got, {"a": "EN_PAPEL", "b": "FIJA_DIA"})

    def test_history_separates_daily_pick_and_paper(self):
        self.record(9, "v", at=t(10, day=15).isoformat(), kick=t(20, day=15).isoformat())
        self.add(1, "a", 0.66, t(15), t(11))
        self.add(2, "b", 0.70, t(20), t(11))
        for sel, won in (("v", True), ("a", False), ("b", True)):
            self.result(sel, won)
        doc = self.doc(t(10, day=21))
        rows = {p["seleccion"]: (p["grupo"], p["serie"], p["fija_dia"], p["unidades"]) for m in doc["partidos"] for p in m["picks"]}
        self.assertEqual(rows, {"v": ("principal", "v1", False, 0.5), "a": ("papel", "v2", False, None),
                                "b": ("principal", "v2", True, 0.5)})
        self.assertEqual([doc[k]["unidades"] for k in ("resumen_principal", "resumen_v1", "resumen_v2")], [1.0, 0.5, 0.5])
        self.assertEqual((doc["resumen_papel"]["liquidados"], "unidades" in doc["resumen_papel"]), (1, False))
        self.assertEqual(sum(doc["fallos_por_tipo"]["principal"].values()), 0)
        self.assertEqual(phe.privacy_problems(doc), [])
