"""Exportador del historial público (`tools/public_history_export.py`, 2026-12-21): clasificación de fallos,
filtro de liquidados y de corte de versión, notas editoriales y que no salgan datos privados."""

import json
import sqlite3
import sys
import tempfile
from datetime import date
from pathlib import Path
from unittest import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bet_engine.ledger import llm_pivots
from bet_engine.markets.stats_settlement import MatchFacts
from test_pick_validity import LedgerCase
from tools import public_history_export as phe


def _pick(**kw):
    base = {"tipo": "RESPALDO", "vigente": True, "selection_id": "abc123def", "mercado": "Total de goles | Tiempo reglamentario",
            "seleccion": "Menos de 2,5", "cuota": 1.5, "liquidacion": "PERDIDA", "profit_units": -1.0,
            "familia": "GOALS_FT", "canonical_key": "under_2_5_goals", "clv_pct": None,
            "reason_full": "Total de goles -> Menos de 2,5 @ 1.50 (ancla 66 %, motor 70 %). Los dos equipos cierran "
                           "partidos, con 7/10 por debajo de 2,5. Ancla +2 pp por contexto.",
            "response_path": "/Users/alguien/outputs/resultado_cierre_llm.md", "analista": "claude_code"}
    base.update(kw)
    return base


def _match(picks, facts=None, half=None, events=None, **kw):
    base = {"fixture_id": 999001, "home": "Local FC", "away": "Visitante CF", "competition": "Liga Test",
            "kickoff_utc": "2026-12-15T19:00:00+00:00", "kickoff_madrid": "2026-12-15T20:00:00+01:00",
            "packet_id": "pkt", "marcador": {"ft": [facts.hg, facts.ag] if facts else [1, 0],
                                              "ht": list(facts.ht) if facts and facts.ht else None},
            "picks": picks, "facts": facts, "half": half, "events": events or {}, "summary": None,
            "plan": "Partido cerrado de pocas ocasiones."}
    base.update(kw)
    return base


def _facts(hg, ag, ht, goals, shots=(10, 10), on_target=(4, 4), corners=(5, 5)):
    return MatchFacts(hg=hg, ag=ag, status="FT", ht=ht, corners=corners, yellows=(2, 2), reds=(0, 0),
                      goals=tuple(goals), shots=shots, on_target=on_target)


def _half(h1_home, h1_away, h2_home=None, h2_away=None):
    def side(shots, on, corners, xg):
        return {"shots": shots, "on_target": on, "corners": corners, "xg": xg, "yellow": 0, "red": 0}
    return {1: {"home": side(*h1_home), "away": side(*h1_away)},
            2: {"home": side(*(h2_home or (5, 2, 2, 0.5))), "away": side(*(h2_away or (5, 2, 2, 0.5)))}}


class ClassifyLossTest(TestCase):
    def test_late_goal_is_variance(self):
        # Menos de 2,5 perdido por el 2-1 del 90+4'.
        facts = _facts(2, 1, (1, 0), [("home", 30, None), ("away", 50, None), ("home", 90, 4)])
        m = _match([], facts)
        out = phe.classify_loss(_pick(), m)
        self.assertEqual(out["tipo"], "VARIANZA")
        self.assertIn("90+4'", out["explicacion"])

    def test_early_goal_overload_is_wrong_read(self):
        # 3-1 con los goles repartidos y sin dominio raro: lectura equivocada, no mala suerte.
        facts = _facts(3, 1, (2, 0), [("home", 10, None), ("home", 30, None), ("away", 55, None), ("home", 70, None)])
        out = phe.classify_loss(_pick(), _match([], facts))
        self.assertEqual(out["tipo"], "LECTURA_EQUIVOCADA")
        self.assertTrue(any("Final 3-1" in d for d in out["datos"]))

    def test_first_half_siege_without_goal_is_variance(self):
        # «Local gana la 1.ª parte» con 0-0 al descanso y 11-1 en remates y 9-1 en córners en esa parte.
        facts = _facts(1, 0, (0, 0), [("home", 52, None)], shots=(26, 3), corners=(13, 1))
        pick = _pick(mercado="Resultado del partido | 1ª parte", seleccion="Local FC", familia="1X2_H1",
                     canonical_key="h1_home_win", cuota=1.32)
        half = _half((11, 0, 9, 0.93), (1, 0, 1, 0.33))
        out = phe.classify_loss(pick, _match([], facts, half=half))
        self.assertEqual(out["tipo"], "VARIANZA")
        self.assertTrue(any("1.ª parte" in d and "11-1" in d for d in out["datos"]))

    def test_shots_without_xg_are_not_dominance(self):
        # Muchos remates pero xG bajo: no basta para llamarlo varianza.
        facts = _facts(0, 0, (0, 0), [], shots=(15, 2), on_target=(3, 1))
        pick = _pick(seleccion="Sí", familia="BTTS", canonical_key="btts_yes", mercado="Ambos equipos marcan")
        m = _match([], facts, events={"xg": [0.6, 0.3]})
        self.assertEqual(phe.classify_loss(pick, m)["tipo"], "LECTURA_EQUIVOCADA")

    def test_early_red_is_unforeseen(self):
        facts = _facts(0, 4, (0, 2), [("away", 18, None), ("away", 39, None), ("away", 51, None), ("away", 63, None)])
        m = _match([], facts, events={"rojas": [{"equipo": "home", "minuto": 45, "extra": 3}]})
        out = phe.classify_loss(_pick(canonical_key="under_3_5_goals", seleccion="Menos de 3,5"), m)
        self.assertEqual(out["tipo"], "IMPREVISTO")
        self.assertIn("45+3'", out["explicacion"])

    def test_red_to_the_rival_does_not_excuse(self):
        # El pick necesitaba goles del local; la roja fue del visitante: no es imprevisto.
        facts = _facts(0, 1, (0, 0), [("away", 70, None)])
        pick = _pick(seleccion="Local FC", familia="1X2", canonical_key="home_win", mercado="Resultado del partido")
        m = _match([], facts, events={"rojas": [{"equipo": "away", "minuto": 30, "extra": None}]})
        self.assertNotEqual(phe.classify_loss(pick, m)["tipo"], "IMPREVISTO")

    def test_without_facts_never_blames_luck(self):
        out = phe.classify_loss(_pick(), _match([], None))
        self.assertEqual(out["tipo"], "SIN_DATOS_SUFICIENTES")
        facts = MatchFacts(hg=3, ag=0, status="FT", ht=(1, 0), goals=(("home", 10, None), ("home", 40, None),
                                                                        ("home", 60, None)))
        self.assertEqual(phe.classify_loss(_pick(), _match([], facts))["tipo"], "SIN_DATOS_SUFICIENTES")

    def test_player_subbed_early_is_unforeseen(self):
        facts = MatchFacts(hg=1, ag=0, status="FT", ht=(0, 0), goals=(("home", 52, None),), shots=(10, 5),
                           players={"starters": [[7, "J. Pérez"]], "played": [[7, "J. Pérez"]],
                                    "stats": {"7": {"shots": 0, "on_target": 0, "fouls_committed": 0, "assists": 0,
                                                    "tackles": 0}}})
        pick = _pick(tipo="SECUNDARIO", familia="PLAYER_SCORER", seleccion="Juan Pérez",
                     canonical_key="player_player_scorer_1_plus_juan_perez", mercado="Goleadores")
        m = _match([], facts, events={"cambios": [{"equipo": "home", "minuto": 46, "extra": None,
                                                     "jugadores": ["Juan Pérez", "Otro"]}]})
        self.assertEqual(phe.classify_loss(pick, m)["tipo"], "IMPREVISTO")


class BuildTest(TestCase):
    def setUp(self):
        facts = _facts(2, 1, (1, 0), [("home", 30, None), ("away", 50, None), ("home", 90, 4)])
        self.matches = [
            _match([_pick(), _pick(tipo="PIVOTE", selection_id="p1", liquidacion="GANADA", profit_units=0.8, cuota=1.8),
                    _pick(tipo="SECUNDARIO", selection_id="p2", liquidacion=None, profit_units=None),  # pendiente
                    _pick(tipo="AJUSTE_LLM", selection_id="p3", liquidacion="GANADA"),  # no es un pick
                    _pick(tipo="PIVOTE", selection_id="p4", vigente=False, liquidacion="GANADA")], facts),
            _match([_pick(liquidacion="GANADA", profit_units=0.5)], facts, fixture_id=999002, home="Viejo", away="Antiguo",
                   kickoff_utc="2026-12-05T19:00:00+00:00", kickoff_madrid="2026-12-05T20:00:00+01:00"),
            _match([_pick(liquidacion="GANADA", profit_units=0.4, cuota=1.4)], facts, fixture_id=999003,
                   home="Otro", away="Rival", kickoff_utc="2026-12-16T19:00:00+00:00"),
        ]

    def test_only_settled_public_types_since_epoch(self):
        doc = phe.build(self.matches, epoch_start=date(2026, 12, 8), generated_utc="2026-12-21T00:00:00Z")
        self.assertEqual([m["local"] for m in doc["partidos"]], ["Local FC", "Otro"])  # el de antes del corte, fuera
        first = doc["partidos"][0]["picks"]
        self.assertEqual([(p["grupo"], p["resultado"]) for p in first], [("principal", "PERDIDA")])  # el pivote en papel no sale
        rp = doc["resumen_principal"]
        self.assertEqual((rp["liquidados"], rp["ganados"]), (2, 1))
        self.assertAlmostEqual(rp["acierto_exigido"], (1 / 1.5 + 1 / 1.4) / 2, places=4)
        self.assertAlmostEqual(rp["unidades"], -0.6, places=3)
        self.assertEqual(rp["evolucion"][-1]["acumulado"], -0.6)
        self.assertNotIn("resumen_papel", doc)
        self.assertEqual(set(doc["fallos_por_tipo"]), {"principal"})
        self.assertTrue(all(p["grupo"] == "principal" for m in doc["partidos"] for p in m["picks"]))
        self.assertEqual(doc["fallos_por_tipo"]["principal"]["VARIANZA"], 1)

    def test_no_private_data_leaks(self):
        doc = phe.build(self.matches, epoch_start=date(2026, 12, 8))
        self.assertEqual(phe.privacy_problems(doc), [])
        text = json.dumps(doc, ensure_ascii=False)
        for secret in ("/Users/", "abc123def", "999001", "claude_code", "resultado_cierre", "pkt"):
            self.assertNotIn(secret, text)
        reason = doc["partidos"][0]["picks"][0]["por_que"]
        self.assertNotIn("ancla", reason.lower())
        self.assertNotIn("pp", reason.split())
        self.assertIn("7/10", reason)

    def test_privacy_check_catches_leaks(self):
        self.assertTrue(phe.privacy_problems({"partidos": [{"fixture_id": 1}]}))
        self.assertTrue(phe.privacy_problems({"x": "ver /Users/yo/outputs/a.json"}))
        self.assertTrue(phe.privacy_problems({"x": "correo yo@example.com"}))

    def test_editorial_note_overrides(self):
        doc = phe.build(self.matches, epoch_start=date(2026, 12, 8))
        key = doc["partidos"][0]["picks"][0]["clave"]
        notes = {key: {"por_que_fallo": "Texto editorial.", "tipo_fallo": "LECTURA_EQUIVOCADA", "autor": "claude_code"}}
        doc2 = phe.build(self.matches, notes=notes, epoch_start=date(2026, 12, 8))
        p = doc2["partidos"][0]["picks"][0]
        self.assertEqual((p["fallo"]["tipo"], p["fallo"]["explicacion"], p["nota_editorial"]),
                         ("LECTURA_EQUIVOCADA", "Texto editorial.", True))
        self.assertNotIn("claude_code", json.dumps(doc2))
        self.assertEqual(phe.build(self.matches, epoch_start=date(2026, 12, 8))["partidos"][0]["picks"][0]["clave"], key)


class TextTest(TestCase):
    def test_plain_spanish_drops_jargon_and_keeps_football(self):
        txt = ("Ambos marcan -> Sí @ 1.64 (ancla 61 %, semáforo verde). El Dinamo marcó en 6/7 con Leko; "
               "motor +3 pp. Lo rompería un gol temprano (`VENTAJA_TEMPRANA`) seguido de repliegue.")
        out = phe.plain_spanish(txt)
        self.assertEqual(out, "El Dinamo marcó en 6/7 con Leko. Lo rompería un gol temprano seguido de repliegue.")

    def test_dropped_clause_takes_its_relative_with_it(self):
        self.assertEqual(phe.plain_spanish("Gana corto. Sin respaldo del motor, que en resultado no ajusta por rival. "
                                           "El Porto, que es líder, ganó 1-2."),
                         "Gana corto. El Porto, que es líder, ganó 1-2.")

    def test_extract_plan_variants(self):
        md1 = "## 8. Doble conclusión\n\n- **(a) Lectura futbolística.** Partido abierto con goles.\n- **(b) Veredicto.** NO BET\n"
        md2 = "## 8. Doble conclusión\n\n**(a) Lectura futbolística.**\n\nEl Ahli es favorito y marca en casa.\n\n**(b)** x\n"
        md3 = "## 8. Doble conclusión final\n\n1. **Mejor lectura futbolística del partido**: duelo asimétrico en Múnich.\n"
        self.assertEqual(phe.extract_plan(md1), "Partido abierto con goles.")
        self.assertEqual(phe.extract_plan(md2), "El Ahli es favorito y marca en casa.")
        self.assertEqual(phe.extract_plan(md3), "Duelo asimétrico en Múnich.")
        md4 = "## 8. Conclusión\n\n- **Futbolística:** Al Ahly superior ante un bloque ordenado.\n- **Financiera:** sin apuesta.\n"
        self.assertEqual(phe.extract_plan(md4), "Al Ahly superior ante un bloque ordenado.")
        self.assertIsNone(phe.extract_plan("## 2. Ficha\nnada"))


class HandicapSignTest(TestCase):
    def test_sign_comes_from_the_selection_not_the_header(self):
        for header, literal, expected in (
                ("Hándicap 1X2 (2) - Tiempo reglamentario", "CS Marítimo Funchal 2", "CS Marítimo Funchal +2"),
                ("Hándicap 1X2 (-3) - Tiempo reglamentario", "Torino 3", "Torino +3"),
                ("Hándicap 1X2 (1) - Tiempo reglamentario", "Al Hilal Saudi FC -1", "Al Hilal Saudi FC -1"),
                ("Hándicap 1-2 (-1,5)", "AFC Bournemouth (1,5)", "AFC Bournemouth (+1,5)"),
                ("Hándicap 1-2 (-1,5)", "Arsenal (-1,5)", "Arsenal (-1,5)"),
                ("Hándicap 1X2 (1) - 1ª parte", "Schalke 04", "Schalke 04"),
                ("Total de goles | Tiempo reglamentario", "Menos de 2,5", "Menos de 2,5"),
                ("Multigol", "2-5", "2-5")):
            self.assertEqual(phe.selection_text(header, literal), expected)

    def test_missing_registration_time_is_null(self):
        m = _match([_pick(liquidacion=None, registrado_utc=None)])
        self.assertIsNone(phe.build([], open_=[m])["abiertos"][0]["pick"]["registrado_utc"])


class CountryTest(TestCase):
    def test_spanish_null_and_untranslated(self):
        for raw, want in (("Egypt", "Egipto"), ("Saudi-Arabia", "Arabia Saudí"), ("Saudi Arabia", "Arabia Saudí"),
                          ("England", "Inglaterra"), ("World", None), ("Europe", None), ("Unknown", None), ("", None), (None, None),
                          ("Bhutan", "Bhutan")):
            self.assertEqual(phe.country_text(raw), want, raw)


class ReadOnlyTest(TestCase):
    def test_sqlite_is_read_only_inside_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "l.sqlite"
            with sqlite3.connect(db) as conn:
                conn.execute("CREATE TABLE t (x INTEGER)")
            with phe.read_only_sqlite():
                conn = sqlite3.connect(db)
                with self.assertRaises(sqlite3.OperationalError):
                    conn.execute("INSERT INTO t VALUES (1)")
                conn.close()


class OpenPicksTest(LedgerCase):
    """`abiertos` (2026-12-28) contra un ledger temporal real: qué entra, qué no y el paso al historial."""
    KICK = "2026-12-20T20:00:00+00:00"
    BEFORE, AFTER = "2026-12-20T18:00:00+00:00", "2026-12-21T09:00:00+00:00"

    def doc(self, now=BEFORE, notes=None, lane=None):
        view = phe.load_view(self.db, Path(self.tmp.name))
        if lane:
            view["respaldo"]["carril"]["state"] = lane
        return phe.build(phe.collect(self.db, Path(self.tmp.name), view),
                         open_=phe.collect_open(self.db, view), notes=notes)

    def sql(self, statement, *params):
        with sqlite3.connect(self.db) as conn:
            conn.execute(statement, params)

    def add(self, fid=1, **kw):
        self.fixture(fid, self.KICK)
        self.record(fid, **kw)

    def test_empty_list_without_open_picks(self):
        self.assertEqual(self.doc()["abiertos"], [])

    def test_shape_and_move_to_history_when_settled(self):
        self.add()
        doc = self.doc()
        self.assertEqual((len(doc["abiertos"]), doc["partidos"], doc["resumen_principal"]["liquidados"]), (1, [], 0))
        item = doc["abiertos"][0]
        self.assertEqual(set(item), {"clave", "fecha", "inicio_utc", "liga", "pais", "local", "visitante", "lectura_partido",
                                     "pick"})
        self.assertEqual(set(item["pick"]), {"clave", "mercado", "seleccion", "cuota", "registrado_utc", "por_que",
                                             "lote", "lote_hora", "mayor_puntuacion", "mayor_puntuacion_fija",
                                             "etiqueta", "etiqueta_texto", "fija_cierre_utc"})
        self.assertEqual(item["pick"]["registrado_utc"], "2026-12-20T15:00:00Z")
        self.assertEqual((item["fecha"], item["inicio_utc"], item["pick"]["cuota"]),
                         ("2026-12-20", "2026-12-20T20:00:00Z", 1.5))
        self.assertEqual(phe.privacy_problems(doc), [])
        self.assertEqual(len(self.doc(now=self.AFTER)["abiertos"]), 1)  # empezado y sin liquidar: sigue
        self.settle(1, True)
        doc = self.doc(now=self.AFTER)
        self.assertEqual((doc["abiertos"], len(doc["partidos"])), ([], 1))
        self.assertEqual(doc["partidos"][0]["picks"][0]["registrado_utc"], "2026-12-20T15:00:00Z")
        self.assertEqual(doc["partidos"][0]["picks"][0]["clave"], item["pick"]["clave"])  # misma clave al pasar

    def test_country_in_open_and_history(self):
        self.add(1)
        self.add(2)
        self.sql("UPDATE fixtures SET country='Egypt' WHERE fixture_id=1")
        self.assertEqual({m["pais"] for m in self.doc()["abiertos"]}, {"Egipto", None})  # el 2 no lo tiene en el ledger
        self.settle(1, True)
        self.assertEqual([m["pais"] for m in self.doc(now=self.AFTER)["partidos"]], ["Egipto"])

    def test_void_leaves_and_manual_settlement_stays(self):
        self.add()
        self.sql("UPDATE llm_pivots SET settlement_status='NOT_SUPPORTED'")
        self.assertEqual(len(self.doc()["abiertos"]), 1)
        self.sql("UPDATE llm_pivots SET settlement_status='VOID', profit_units=0")
        doc = self.doc()
        self.assertEqual((doc["abiertos"], len(doc["partidos"])), ([], 1))

    def test_not_playable_picks_stay_out(self):
        self.add(1, odd=1.25)                                  # bajo la cuota mínima
        self.add(2)                                            # retirado por la casa
        self.sql("UPDATE llm_pivots SET settlement_status='WITHDRAWN' WHERE fixture_id=2")
        self.add(3, at=self.KICK)                              # registrado al empezar
        self.add(4)                                            # descartado por un cierre posterior
        self.sql("INSERT INTO backup_discards (fixture_id, refresh_id, reason, registered_at_utc) "
                 "VALUES (4, 'R2', 'x', ?)", self.BEFORE)
        self.add(5)                                            # en papel: espera el once
        self.sql("UPDATE llm_pivots SET lineup_wait='{}' WHERE fixture_id=5")
        self.fixture(6, self.KICK)                             # otra idea en papel, no el principal
        self.record(6)
        self.sql("UPDATE llm_pivots SET kind='PIVOT' WHERE fixture_id=6")
        self.assertEqual(self.doc()["abiertos"], [])

    def test_only_the_replacement_is_open(self):
        self.add(sel="A")
        self.record(1, sel="B", refresh="R2", at="2026-12-20T16:00:00+00:00")
        self.assertEqual([m["pick"]["seleccion"] for m in self.doc()["abiertos"]], ["B"])

    def test_brake_never_hides_a_pick_nor_shows_in_the_file(self):
        self.add()
        docs = [self.doc(now, lane=lane) for now in (self.BEFORE, self.AFTER)
                for lane in (llm_pivots.LANE_PLAYABLE, llm_pivots.LANE_HELD, llm_pivots.LANE_PAUSED)]
        for d in docs:
            d.pop("generado_utc")
            self.assertEqual(len(d["abiertos"]), 1)
            self.assertIsNone(d["abiertos"][0]["pick"]["etiqueta"])
            self.assertEqual(d, docs[0])

    def test_texts_have_no_bookmaker_or_analyst(self):
        self.add()
        self.sql("UPDATE llm_pivots SET market_header_literal='Total de goles', selection_literal='Menos de 2,5', reason=?",
                 "Total de goles Menos de 2,5 @ 1.50. El local marca poco. Yo Sports paga bien esta línea. "
                 "Según Gemini habrá lluvia.")
        self.assertEqual(self.doc()["abiertos"][0]["pick"]["por_que"], "El local marca poco.")

    def test_open_picks_do_not_change_the_history(self):
        self.add(1)
        self.settle(1, True)
        before = self.doc()
        self.add(2)
        after = self.doc()
        self.assertEqual((len(before.pop("abiertos")), len(after.pop("abiertos"))), (0, 1))
        for d in (before, after):
            d.pop("generado_utc")
        self.assertEqual(before, after)


class BatchFieldsTest(TestCase):
    """Lote de cada pick (versión 1.2, 2026-12-30)."""
    A, B = "a" * 32, "b" * 32
    HOUR = "2026-12-29T18:00:00+01:00"

    def _m(self, fid, packet, hour=HOUR, kickoff="2026-12-29T18:00:00+00:00", state="PERDIDA"):
        return _match([_pick(selection_id=f"s{fid}", liquidacion=state)], _facts(2, 1, (1, 0), []), fixture_id=fid,
                      home=f"Local {fid}", packet_id=packet, hour_madrid=hour, kickoff_utc=kickoff, lote=packet)

    def _first(self, packet, fid, score, lock="2026-12-29T18:00:00+00:00"):
        return {packet: {"packet_id": packet, "fixture_id": fid, "selection_id": f"s{fid}" if fid else None,
                         "score": score, "lock_utc": lock}}

    def _build(self, matches, open_=(), firsts=None, now="2026-12-29T23:00:00+00:00"):
        doc = phe.build(matches, open_=list(open_), firsts=firsts, generated_utc=now)
        self.assertEqual(phe.privacy_problems(doc), [])
        out = {m["local"]: m["picks"][0] for m in doc["partidos"]}
        out.update({m["local"]: m["pick"] for m in doc["abiertos"]})
        return {int(k.split()[1]): (p["lote"], p["lote_hora"], p["mayor_puntuacion"], p["mayor_puntuacion_fija"])
                for k, p in out.items()}

    def test_two_packets_of_the_same_hour_are_one_batch_with_one_first(self):
        firsts = {**self._first(self.A, 1, 0.70), **self._first(self.B, 2, 0.75)}
        got = self._build([self._m(1, self.A), self._m(2, self.B)], firsts=firsts)
        self.assertEqual(got, {1: ("2026-12-29-1", "18:00", False, True), 2: ("2026-12-29-1", "18:00", True, True)})

    def test_batches_are_numbered_by_hour_and_after_midnight_keep_their_day(self):
        got = self._build([self._m(1, self.B, "2026-12-29T22:00:00+01:00", "2026-12-30T01:00:00+00:00"),
                           self._m(2, self.A)])
        self.assertEqual(got[2], ("2026-12-29-1", "18:00", None, None))
        self.assertEqual(got[1], ("2026-12-29-2", "22:00", None, None))

    def test_open_and_settled_share_the_batch_and_first_is_not_fixed_before_start(self):
        got = self._build([self._m(1, self.A)], [self._m(2, self.A, state=None)], self._first(self.A, 2, 0.7))
        self.assertEqual(got, {1: ("2026-12-29-1", "18:00", False, True), 2: ("2026-12-29-1", "18:00", True, True)})
        got = self._build([], [self._m(2, self.A, state=None)], self._first(self.A, 2, 0.7), "2026-12-29T17:59:00+00:00")
        self.assertEqual(got[2], ("2026-12-29-1", "18:00", True, False))

    def test_changed_pick_or_batch_without_reliable_first_is_never_marked(self):
        changed = self._first(self.A, 1, 0.7)
        changed[self.A]["selection_id"] = "otra"
        for firsts in (changed, self._first(self.A, None, None)):
            self.assertEqual(self._build([self._m(1, self.A)], firsts=firsts)[1][2], False)

    def test_unknown_batch_is_null(self):
        self.assertEqual(self._build([self._m(1, None, None)])[1], (None, None, None, None))

    def test_internal_packet_id_is_private(self):
        self.assertTrue(phe.privacy_problems({"lote": self.A}))

    def test_saved_firsts_without_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "l.sqlite"
            sqlite3.connect(db).close()
            self.assertEqual(phe.saved_firsts(db), {})
