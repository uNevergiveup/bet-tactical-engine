"""Ranking de picks por partido y entre partidos (decisión del usuario, 2026-12-13)."""
import json
import tempfile
from pathlib import Path
from unittest import TestCase

from bet_engine.context import paper_pick_rules
from bet_engine.ledger import pick_ranking as pr


def _pick(tipo, sid, odd, **extra):
    base = {"tipo": tipo, "orden": 0, "selection_id": sid, "cuota": odd, "vigente": True, "estado": "PENDIENTE",
            "seleccion": sid, "mercado": "m", "familia": None, "decision": None, "p_ancla": None, "p_llm": None, "p_motor": None}
    base.update(extra)
    return base


class ScoreTest(TestCase):
    def test_vetoed_candidate_never_beats_a_solid_backup(self):
        picks = [_pick("FINALISTA", "cand", 2.2, decision="NO_BET", familia="SHOTS_COLLECTIVE", p_llm=0.50),
                 _pick("RESPALDO", "resp", 1.5, familia="GOALS_FT", p_ancla=0.62)]
        out = pr.rank_match(picks)
        self.assertEqual(out["top_pick"]["selection_id"], "resp")
        self.assertEqual([p["ranking"]["seccion"] for p in picks], ["TRAZABILIDAD", "TOP"])
        codes = [a["codigo"] for a in picks[0]["ranking"]["ajustes"]]
        self.assertIn("VETADO_POR_EL_CIERRE", codes)
        self.assertIn("LIQUIDACION_NO_VERIFICADA", codes)

    def test_prefinalist_with_engine_decision_is_not_a_veto(self):
        p = _pick("PREFINALISTA", "a", 1.8, decision="NO_BET", familia="GOALS_FT", p_ancla=0.60)
        self.assertNotIn("VETADO_POR_EL_CIERRE", [a["codigo"] for a in pr.score_pick(p, None, None)["ajustes"]])

    def test_player_prop_penalised_unless_role_and_minutes_are_solid(self):
        plain = pr.score_pick(_pick("SECUNDARIO", "s", 1.7, familia="PLAYER_SHOTS", p_ancla=0.60), None, None)
        solid = {"numeros": {"perfil_minutos": {"fiable": True}, "perfil_rol": {"habitual": {"nivel": "ESTABLE"}, "efecto": "NEUTRO"}}}
        good = pr.score_pick(_pick("SECUNDARIO", "s", 1.7, familia="PLAYER_SHOTS", p_ancla=0.60), solid, None)
        adverse = {"numeros": {"perfil_minutos": {"fiable": True}, "perfil_rol": {"habitual": {"nivel": "ESTABLE"}, "efecto": "ADVERSO"}}}
        bad = pr.score_pick(_pick("SECUNDARIO", "s", 1.7, familia="PLAYER_SHOTS", p_ancla=0.60), adverse, None)
        self.assertGreater(good["puntuacion"], plain["puntuacion"])
        self.assertLess(bad["puntuacion"], plain["puntuacion"])
        self.assertIn("PROP_ROL_ADVERSO", [a["codigo"] for a in bad["ajustes"]])

    def test_pinnacle_and_motor_divergence(self):
        sig = {"numeros": {"p_motor": 0.80, "ancla": {"p": 0.60}, "calibracion": "LIMITADA", "muestra_n": 14,
                           "referencia_externa": {"p_justa": 0.50}}, "catalogo": {"settlement_status": "VERIFIED_STANDARD"}}
        out = pr.score_pick(_pick("PREFINALISTA", "a", 1.6, familia="GOALS_FT", p_ancla=0.60), sig, None)
        codes = [a["codigo"] for a in out["ajustes"]]
        self.assertIn("DIVERGENCIA_MOTOR_MERCADO", codes)
        self.assertIn("PINNACLE_EN_CONTRA", codes)
        self.assertNotIn("LIQUIDACION_NO_VERIFICADA", codes)

    def test_not_rankable(self):
        self.assertIsNone(pr.score_pick(_pick("AJUSTE_LLM", "a", 1.5), None, None))
        self.assertIsNone(pr.score_pick(_pick("RESPALDO", None, 1.5), None, None))
        self.assertIsNone(pr.score_pick(_pick("RESPALDO", "a", None), None, None))

    def test_semaforo_adjusts(self):
        rec = {"GOALS_FT": {"n": 10, "won": 2, "required": 0.6, "profit": -5.0, "hit": 0.2}}
        out = pr.score_pick(_pick("RESPALDO", "a", 1.6, familia="GOALS_FT", p_ancla=0.6), None, rec, paper_pick_rules.light_info)
        self.assertIn("FAMILIA_EN_ROJO", [a["codigo"] for a in out["ajustes"]])


class MatchAndDayTest(TestCase):
    def test_top_gap_and_levels(self):
        picks = [_pick("RESPALDO", "r", 1.4, familia="GOALS_FT", p_ancla=0.72),
                 _pick("PIVOTE", "p", 1.9, familia="GOALS_FT", p_ancla=0.70)]
        out = pr.rank_match(picks)
        self.assertEqual(picks[0]["ranking"]["posicion"], 1)
        self.assertGreater(picks[0]["ranking"]["ventaja_sobre_siguiente_pp"], 0)
        self.assertIsNone(picks[1]["ranking"]["ventaja_sobre_siguiente_pp"])
        self.assertIn(out["top_pick"]["nivel"], ("VERDE", "AMARILLO"))
        self.assertFalse(out["sin_pick_fiable"])

    def test_historic_and_empty(self):
        old = _pick("RESPALDO", "r", 1.4, vigente=False, p_ancla=0.7)
        self.assertEqual(pr.rank_match([old])["top_pick"], None)
        self.assertIsNone(old["ranking"])

    def test_day_ranking_orders_matches_and_flags_only_reliable_best(self):
        def match(fid, p_anchor):
            m = {"fixture_id": fid, "match": f"M{fid}", "kickoff_madrid": f"2026-12-13T{10 + fid}:00", "picks": [
                _pick("RESPALDO", f"s{fid}", 1.5, familia="GOALS_FT", p_ancla=p_anchor)]}
            m.update(pr.rank_match(m["picks"]))
            return m
        matches = [match(1, 0.55), match(2, 0.75), match(3, 0.20)]
        rows = pr.rank_matches(matches)
        self.assertEqual([r["fixture_id"] for r in rows], [2, 1, 3])
        self.assertTrue(rows[0]["es_mejor_del_dia"])
        self.assertEqual(matches[2]["ranking_partido"]["posicion"], 3)
        only_red = [match(4, 0.20)]
        self.assertFalse(pr.rank_matches(only_red)[0]["es_mejor_del_dia"])

    def test_best_is_per_batch_and_dynamic(self):
        def match(fid, packet, p_anchor):
            m = {"fixture_id": fid, "match": f"M{fid}", "packet_id": packet, "hour_madrid": "x", "kickoff_madrid": f"2026-12-13T{10 + fid}:00",
                 "picks": [_pick("RESPALDO", f"s{fid}", 1.5, familia="GOALS_FT", p_ancla=p_anchor)]}
            m.update(pr.rank_match(m["picks"]))
            return m
        a1, a2, b1 = match(1, "A", 0.60), match(2, "A", 0.75), match(3, "B", 0.55)
        batches = pr.rank_batches([a1, a2, b1], {"A": "2026-12-13T10", "B": "2026-12-13T12"})
        self.assertEqual([b["packet_id"] for b in batches], ["B", "A"])  # el más reciente arriba
        by = {b["packet_id"]: b for b in batches}
        self.assertEqual(by["A"]["mejor_del_lote"]["fixture_id"], 2)  # no el primero: el de mayor puntuación
        self.assertEqual(by["B"]["mejor_del_lote"]["fixture_id"], 3)
        self.assertTrue(a2["ranking_partido"]["es_mejor_del_lote"])
        self.assertFalse(a1["ranking_partido"]["es_mejor_del_lote"])

    def test_signals_from_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "numeros_motor.json").write_text(json.dumps({"filas": [{"selection_id": "a", "ancla": {"p": 0.61}}]}))
            (Path(tmp) / "catalogo_cierre.json").write_text(json.dumps({"entries": [{"selection_id": "a", "settlement_status": "VERIFIED_STANDARD"}]}))
            sig = pr.signals_for_folder(tmp)
            self.assertEqual(sig["a"]["numeros"]["ancla"]["p"], 0.61)
            self.assertEqual(sig["a"]["catalogo"]["settlement_status"], "VERIFIED_STANDARD")
        self.assertEqual(pr.signals_for_folder(None), {})
        self.assertEqual(pr.signals_for_folder("/no/existe"), {})


class MarginFreeBaseTest(TestCase):
    """2026-12-17, Midtjylland–Hajduk: un pivote sin ancla partía de 1/cuota (con margen) y pasaba al respaldo."""

    def test_pivot_without_anchor_uses_margin_free_price_from_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            entries = [{"selection_id": sid, "market_header_literal": "1er equipo en marcar | Tiempo reglamentario",
                        "selection_literal": sel, "odd": odd, "market_family": "FIRST_TO_SCORE"}
                       for sid, sel, odd in (("h", "Midtjylland", "1.41"), ("n", "Ninguno", "9.50"), ("a", "Hajduk", "3.60"))]
            Path(tmp, "catalogo_cierre.json").write_text(json.dumps({"entries": entries}), encoding="utf-8")
            Path(tmp, "numeros_motor.json").write_text(json.dumps({"filas": [], "margen_max_2vias_partido": 0.07}), encoding="utf-8")
            signals = pr.signals_for_folder(tmp)
        inv = 1 / 1.41 + 1 / 9.5 + 1 / 3.6
        self.assertAlmostEqual(signals["h"]["p_sin_margen"], round((1 / 1.41) / inv, 4))
        pivot = _pick("PIVOTE", "h", 1.41, familia="FIRST_TO_SCORE")
        backup = _pick("RESPALDO", "r", 1.42, familia="CORNERS_MOST", p_llm=0.6247)
        out = pr.rank_match([pivot, backup], signals)
        self.assertEqual(pivot["ranking"]["p_base_fuente"], "PRECIO_SIN_MARGEN")
        self.assertEqual(out["top_pick"]["selection_id"], "r")

    def test_last_resort_base_removes_a_typical_margin(self):
        s = pr.score_pick(_pick("PIVOTE", "x", 1.41, familia="FIRST_TO_SCORE"), None, None)
        self.assertEqual(s["p_base_fuente"], "PRECIO_SIN_MARGEN_ESTIMADO")
        self.assertLess(s["p_base"], 1 / 1.41)


class PlayableTest(TestCase):
    def test_playable_is_the_backup_even_when_a_paper_pick_ranks_first(self):
        from bet_engine.ledger.picks_view import _playable
        paper = _pick("PIVOTE", "p", 1.41, es_apuesta=False, ranking={"puntuacion": 0.70})
        backup = _pick("RESPALDO", "r", 1.42, es_apuesta=True, ranking={"puntuacion": 0.66, "nivel": "VERDE"})
        out = _playable([paper, backup], {"top_pick": {"selection_id": "p"}})
        self.assertEqual(out["pick_jugable"]["selection_id"], "r")
        self.assertFalse(out["top_es_jugable"])
        none = _playable([paper], {"top_pick": {"selection_id": "p"}})
        self.assertIsNone(none["pick_jugable"])
        self.assertEqual(none["sin_pick_jugable_motivo"], "SIN_RESPALDO_VIGENTE")


class OddsFloorTest(TestCase):
    def _pick(self, sid, odd, tipo="RESPALDO", p=0.86):
        return {"selection_id": sid, "tipo": tipo, "vigente": True, "cuota": odd, "p_ancla": p,
                "mercado": "m", "seleccion": sid, "estado": "PENDIENTE", "orden": 1}

    def test_below_floor_never_top(self):
        low = self._pick("LOW", 1.17, p=0.90)
        ok = self._pick("OK", 1.45, tipo="SECUNDARIO", p=0.62)
        out = pr.rank_match([low, ok])
        self.assertEqual(out["top_pick"]["selection_id"], "OK")
        self.assertTrue(low["ranking"]["bajo_piso_cuota"])
        self.assertFalse(low["ranking"]["es_top"])

    def test_only_low_odds_leaves_no_top(self):
        out = pr.rank_match([self._pick("LOW", 1.17)])
        self.assertIsNone(out["top_pick"])
        self.assertTrue(out["sin_pick_fiable"])
        self.assertEqual(out["sin_top_motivo"], pr.REASON_LOW_ODD)

    def test_floor_is_inclusive(self):
        self.assertFalse(pr.below_floor({"cuota": 1.30}))
        self.assertTrue(pr.below_floor({"cuota": 1.29}))
