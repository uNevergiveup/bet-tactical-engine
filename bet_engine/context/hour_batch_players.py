"""Join catalogued player props to timestamped API-Football observations."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from bet_engine.context.evidence_aggregator import (
    MIN_PLAYER_SAMPLE_MATCHES, MIN_PLAYER_SAMPLE_MINUTES, _norm_name,
)
from prematch_cache_record import acquisition_before, historical_available, temporal_stamp


METRICS = {
    "PLAYER_SHOTS": ("total_shots", (("shots", "total"),)),
    "PLAYER_ON_TARGET": ("shots_on_target", (("shots", "on"),)),
    # Bwin "Jugador - Total de faltas (N+)" sin "a favor" = regla 60: solo faltas COMETIDAS (reglamento
    # Bwin, confirmado por el usuario el 2026-12-08; sustituye a la inferencia del 2026-12-07 de cometidas +
    # recibidas). Las recibidas solo cuentan en mercados "a favor" (regla 61), que no se modelan aquí.
    "PLAYER_FOULS_COMMITTED": ("fouls_committed", (("fouls", "committed"),)),
    "PLAYER_ASSISTS": ("assists", (("goals", "assists"),)),
    # Bwin "Recibe una tarjeta": amarilla o roja (2026-12-07; antes solo amarillas y sin precio).
    "PLAYER_CARDS": ("cards_yellow_or_red", (("cards", "yellow"), ("cards", "red"))),
    "PLAYER_SCORER": ("goals", (("goals", "total"),)),
    "PLAYER_GOAL_OR_ASSIST": ("goals_plus_assists", (("goals", "total"), ("goals", "assists"))),
    # 2026-12-08: fuera de juego = `offsides` (campo suelto del bloque de estadísticas, clave None).
    # Entradas = solo `tackles.total`: la regla 56 de Bwin dice que interceptar un pase no es entrada
    # (confirmado por el usuario; sustituye a la inferencia de entradas + intercepciones de ~4.300 cuotas).
    "PLAYER_TACKLES": ("tackles", (("tackles", "total"),)),
    "PLAYER_OFFSIDES": ("offsides", (("offsides", None),)),
}


def load_player_history(preselection, ranked_sources, fixture_ids, cutoff):
    """Read only the cache versions cited by this run and index historical fixtures once."""
    refs = list(ranked_sources.get("raw_cache_sources") or [])
    for request in preselection.get("api_request_ledger") or []:
        if request.get("endpoint") == "fixtures":
            refs.extend(request.get("cache_sources") or [])
            refs.append({"path": request.get("cache_path"), "sha256": request.get("cache_sha256")})
    records = defaultdict(list)
    keys = {(ref.get("path"), ref.get("sha256")) for ref in refs if ref.get("path") and ref.get("sha256")}
    for path, digest in sorted(keys):
        original = Path(path)
        for candidate in (original, original.parent / "versions" / f"{digest}.json"):
            try:
                data = candidate.read_bytes()
                if sha256(data).hexdigest() != digest:
                    continue
                payload = json.loads(data)
            except (OSError, ValueError):
                continue
            if not isinstance(payload, dict) or payload.get("endpoint") != "fixtures":
                break
            acquired = temporal_stamp(payload.get("retrieved_at_utc"))
            if acquired is None or acquired > cutoff:
                break
            source = {"path": str(candidate), "sha256": digest, "retrieved_at_utc": acquired.isoformat()}
            for raw in payload.get("response") or []:
                if not isinstance(raw, dict) or not raw.get("players"):
                    continue
                fixture = raw.get("fixture") or {}
                if (fixture.get("id") in fixture_ids and (fixture.get("status") or {}).get("short") == "FT"
                        and historical_available(raw, acquired)):
                    records[fixture["id"]].append((acquired, raw, source))
            break
    return {fid: sorted(items, key=lambda record: record[0], reverse=True) for fid, items in records.items()}


def _parse_pct(value):
    if value is None:
        return None
    if isinstance(value, (int, float)) and isfinite(value):
        return int(round(value))
    text = str(value).strip().rstrip("%").strip()
    return int(text) if text.isdigit() else None


def _extract_fixture_team_context(raw, team_id, home):
    teams = raw.get("teams") or {}
    opp_block = (teams.get("away") if home else teams.get("home")) or {}
    ctx = {}
    if opp_block.get("name"):
        ctx["opponent"] = str(opp_block["name"])
    goals = raw.get("goals") or {}
    gf = _count(goals.get("home" if home else "away"))
    ga = _count(goals.get("away" if home else "home"))
    if gf is not None and ga is not None:
        gf_i, ga_i = int(gf), int(ga)
        ctx["score_ft"] = f"{gf_i}-{ga_i}"
        ctx["result"] = "W" if gf_i > ga_i else ("L" if gf_i < ga_i else "D")
    ht = ((raw.get("score") or {}).get("halftime")) or {}
    ht_gf = _count(ht.get("home" if home else "away"))
    ht_ga = _count(ht.get("away" if home else "home"))
    if ht_gf is not None and ht_ga is not None:
        ctx["score_ht"] = f"{int(ht_gf)}-{int(ht_ga)}"

    grid_by_pid = {}
    coach_name = None
    for lu in raw.get("lineups") or []:
        if not isinstance(lu, dict) or (lu.get("team") or {}).get("id") != team_id:
            continue
        if lu.get("formation"):
            ctx["team_formation"] = str(lu["formation"])
        if isinstance(lu.get("coach"), dict) and lu["coach"].get("name"):
            coach_name = str(lu["coach"]["name"])
        for starter in lu.get("startXI") or []:
            p_info = (starter.get("player") if isinstance(starter, dict) else None) or {}
            if isinstance(p_info.get("id"), int) and p_info.get("grid"):
                grid_by_pid[p_info["id"]] = str(p_info["grid"])
        break

    for st_block in raw.get("statistics") or []:
        if not isinstance(st_block, dict) or (st_block.get("team") or {}).get("id") != team_id:
            continue
        stat_map = {
            str(item.get("type")): item.get("value")
            for item in (st_block.get("statistics") or [])
            if isinstance(item, dict) and item.get("type")
        }
        poss = _parse_pct(stat_map.get("Ball Possession"))
        t_shots = _count(stat_map.get("Total Shots"))
        t_fouls = _count(stat_map.get("Fouls"))
        if poss is not None:
            ctx["team_possession_pct"] = poss
        if t_shots is not None:
            ctx["team_shots"] = int(t_shots)
        if t_fouls is not None:
            ctx["team_fouls"] = int(t_fouls)
        break

    return ctx, grid_by_pid, coach_name


def _extract_player_micro(stats_obj, primary_metric):
    micro_candidates = {
        "fouls_drawn": ("fouls", "drawn"),
        "fouls_committed": ("fouls", "committed"),
        "tackles": ("tackles", "total"),
        "duels": ("duels", "total"),
        "total_shots": ("shots", "total"),
        "shots_on_target": ("shots", "on"),
        "yellow_cards": ("cards", "yellow"),
    }
    micro = {}
    for label, (blk, key) in micro_candidates.items():
        if label == primary_metric:
            continue
        val = _count((stats_obj.get(blk) or {}).get(key))
        if val is not None:
            micro[label] = int(val) if float(val).is_integer() else val
    return micro


def _appearances(records, match, cutoff):
    players = defaultdict(dict)
    sources = {}
    coaches = {}
    for side, observations in (match.get("statistical_observations") or {}).items():
        if side not in ("home", "away"):
            continue
        team_id = match[f"{side}_id"]
        for row in sorted(observations, key=lambda item: str(item.get("kickoff_utc") or ""), reverse=True):
            fid = row.get("fixture_id")
            kickoff = temporal_stamp(row.get("kickoff_utc"))
            acquired = row.get("acquired_at_utc")
            if (row.get("status") != "FT" or fid == match["fixture_id"] or kickoff is None or kickoff >= cutoff
                    or (acquired and not acquisition_before(acquired, cutoff))
                    or row.get("team_id") != team_id or not row.get("opponent_id")
                    or row.get("season") != match["season"] or _is_friendly(row)):
                continue
            same_comp = row.get("league_id") == match["league_id"]
            for stamp, raw, source in records.get(fid, []):
                teams = raw.get("teams") or {}
                league = raw.get("league") or {}
                if (stamp > cutoff or temporal_stamp(raw["fixture"].get("date")) != kickoff
                        or (league.get("id"), league.get("season")) != (row["league_id"], row["season"])
                        or {(teams.get(s) or {}).get("id") for s in ("home", "away")} != {team_id, row["opponent_id"]}):
                    continue
                blocks = [block for block in raw["players"] if (block.get("team") or {}).get("id") == team_id]
                if len(blocks) != 1 or not blocks[0].get("players"):
                    continue
                home = (teams.get("home") or {}).get("id") == team_id
                if row.get("venue") in ("home", "away") and (row["venue"] == "home") != home:
                    continue
                fx_ctx, grid_by_pid, coach_name = _extract_fixture_team_context(raw, team_id, home)
                missing_shots = missing_blocked_shots(raw, team_id)
                if coach_name and side not in coaches:
                    coaches[side] = coach_name
                reported = blocks[0]["players"]
                ids = Counter((player.get("player") or {}).get("id") for player in reported)
                for player in reported:
                    info = player.get("player") or {}
                    pid = info.get("id")
                    stats = player.get("statistics") or []
                    if type(pid) is not int or pid <= 0 or ids[pid] != 1 or not info.get("name") or len(stats) != 1:
                        continue
                    games = stats[0].get("games") or {}
                    minutes = _count(games.get("minutes"))
                    if not minutes:
                        continue
                    substitute = games.get("substitute")
                    role = "SUBSTITUTE" if substitute is True else "STARTER" if substitute is False else "UNKNOWN"
                    entry_row = {
                        "name": info["name"], "fixture_id": fid, "kickoff_utc": kickoff.isoformat(),
                        "venue": "home" if home else "away", "minutes": minutes, "position": games.get("position"),
                        "role": role, **fx_ctx, "stats": stats[0],
                        "league_id": row.get("league_id"), "league_name": row.get("league_name"),
                        "same_competition": same_comp,
                    }
                    if missing_shots != 0:  # al jugador le pueden faltar remates bloqueados (None = no se sabe)
                        entry_row["blocked_shots_missing"] = missing_shots
                    if pid in grid_by_pid:
                        entry_row["grid"] = grid_by_pid[pid]
                    players[side, pid][fid] = entry_row
                    sources[source["sha256"]] = source
                break
    return players, sources, coaches


# 2026-12-09 (decisión del usuario): la muestra del jugador ya no se limita a la competición del
# partido. Un jugador no cambia de juego entre torneos; lo que cambia es el rival y el bloque que tiene
# delante (eso lo recoge `opponent_factor` y el analista). En la jornada 6 de Champions nadie llegaba a
# los 6 partidos que exige `MUESTRA_CORTA_PROP` y el 100 % de los props quedaba bloqueado. Regla: si la
# misma competición ya da SAME_COMPETITION_MIN_MATCHES partidos válidos se usa solo ella (las ligas se
# comportan como antes y como en la calibración fuera de muestra); si no, se usan todos los partidos
# oficiales de la temporada (liga, copa y continental; nunca amistosos), cada uno etiquetado con su
# competición.
SAME_COMPETITION_MIN_MATCHES = 6
SCOPE_SAME = "MISMA_COMPETICION"
SCOPE_SEASON = "TEMPORADA_OFICIAL"


def _is_friendly(row):
    from bet_engine.context.observation_store import _CLUB_FRIENDLY_LEAGUE_IDS, _FRIENDLY_NAME_RE

    return (row.get("league_id") in _CLUB_FRIENDLY_LEAGUE_IDS
            or bool(_FRIENDLY_NAME_RE.search(str(row.get("league_name") or "").lower())))


def choose_sample_scope(sample):
    """(muestra, alcance): solo la misma competición si llega al mínimo; si no, la temporada oficial."""
    same = [game for game in sample if game.get("same_competition", True)]
    if len(same) >= SAME_COMPETITION_MIN_MATCHES or len(same) == len(sample):
        return same, SCOPE_SAME
    return sample, SCOPE_SEASON


# Casado de nombres (2026-12-09). Yo Sports/Kambi usa nombres largos ("Antony Matheus dos Santos",
# "Abde Ezzalzouli") y API-Football cortos ("Antony", "A. Ezzalzouli"). Tres niveles, siempre con
# respuesta única entre los dos clubes: nombre exacto; apellidos + iniciales; último apellido.
NAME_EXACT = "UNIQUE_NORMALIZED_NAME_IN_BOTH_CLUBS_HISTORICAL_SAMPLE"
NAME_TOKENS = "UNIQUE_SURNAME_AND_INITIALS_MATCH"
NAME_LAST = "UNIQUE_LAST_NAME_MATCH"


def _tokens(name):
    return [tok for tok in _norm_name(name).replace("-", " ").split() if tok]


def _token_match(offered, history):
    """Todos los apellidos de la forma corta están en la larga y cada inicial casa con algún nombre."""
    off = _tokens(offered)
    hist = _tokens(history)
    if not off or not hist:
        return False
    words = [tok for tok in hist if not tok.endswith(".") and len(tok) > 1]
    initials = [tok.rstrip(".") for tok in hist if tok.endswith(".") or len(tok) == 1]
    if not words or any(word not in off for word in words):
        return False
    rest = [tok for tok in off if tok not in words]
    return all(any(tok.startswith(ini) for tok in rest) for ini in initials)


def resolve_player(offered, names):
    """(claves, base) del jugador ofrecido en el historial `names` (nombre normalizado -> claves)."""
    exact = names.get(_norm_name(offered)) or set()
    if exact:
        return exact, NAME_EXACT
    hits = set()
    for hist_name, keys in names.items():
        if _token_match(offered, hist_name) or _token_match(hist_name, offered):
            hits |= keys
    if hits:
        return hits, NAME_TOKENS
    off = _tokens(offered)
    if len(off) >= 2:
        last = off[-1]
        hits = set()
        for hist_name, keys in names.items():
            hist = _tokens(hist_name)
            if hist and hist[-1] == last and len(last) > 3:
                hits |= keys
        if hits:
            return hits, NAME_LAST
    return set(), None


def missing_blocked_shots(raw, team_id):
    """Remates de equipo que no aparecen en los remates de sus jugadores (2026-12-29); None = no se sabe.

    API-Football casi siempre deja los bloqueados fuera de `shots.total` del jugador, pero los cuenta en
    "Total Shots" del equipo; Bwin sí se los cuenta al jugador (confirmado por el usuario). En 9.435
    partidos la suma de jugadores = total del equipo menos bloqueados, salvo en una minoría que ya los
    incluye: por eso se mira partido a partido y no se corrige siempre."""
    block = next((b for b in raw.get("players") or [] if (b.get("team") or {}).get("id") == team_id), None)
    stats = next((b for b in raw.get("statistics") or [] if (b.get("team") or {}).get("id") == team_id), None)
    if not block or not block.get("players") or not stats:
        return None
    total = next((_count(s.get("value")) for s in stats.get("statistics") or [] if s.get("type") == "Total Shots"), None)
    if total is None:
        return None
    counted = 0
    for player in block["players"]:
        shots = ((player.get("statistics") or [{}])[0] or {}).get("shots") or {}
        counted += _count(shots.get("total")) or 0
    return int(total - counted) if counted <= total else None


def stat_value(stats, block, key):
    """Valor de una estadística de jugador con minutos. API-Football escribe el cero como `0` o
    como `null` según el partido (nunca mezcla ambos en el mismo partido: 2.200 partidos de la
    caché, 2026-12-07), así que `null` dentro de un bloque presente es 0. Tratarlo como dato
    ausente dejaba en la muestra solo los partidos con el suceso e inflaba la tasa. Bloque ausente
    = sin dato."""
    if key is None:  # campo suelto (p. ej. `offsides`): presente con null = 0; ausente = sin dato
        if block not in stats:
            return None
        value = stats.get(block)
        return 0 if value is None else _count(value)
    block_doc = stats.get(block)
    if not isinstance(block_doc, dict):
        return None
    value = block_doc.get(key)
    return 0 if value is None else _count(value)


def _count(value):
    return value if type(value) in (int, float) and isfinite(value) and value >= 0 else None


def _threshold(entry):
    family = entry["market_family"]
    if family in ("PLAYER_CARDS", "PLAYER_GOAL_OR_ASSIST"):
        return 1
    line = str(entry.get("line") or "")
    return int(line) if line.isdecimal() and int(line) > 0 and entry.get("direction") == f"{line}+" else None


# Yo Sports (2026-12-09): familias que se modelan con la estadística de otra (goleador en la 1.ª
# parte = goles; duelos = a puerta o goles de cada jugador). Priors, escala y rival de la base.
BASE_FAMILY = {"PLAYER_SCORER_H1": "PLAYER_SCORER", "PLAYER_H2H_ON_TARGET": "PLAYER_ON_TARGET",
               "PLAYER_H2H_GOALS": "PLAYER_SCORER", "PLAYER_EITHER_SCORES": "PLAYER_SCORER"}
PAIR_FAMILIES = frozenset({"PLAYER_H2H_ON_TARGET", "PLAYER_H2H_GOALS", "PLAYER_EITHER_SCORES"})


def player_profiles(history, match, cutoff, params=None):
    """{(lado, player_id): perfil por 90'} de todos los jugadores del historial (`wing_duels`)."""
    from bet_engine.context.wing_duels import player_profile

    players, _, _ = _appearances(history, match, cutoff)
    out = {}
    for key, games in players.items():
        rows = sorted(games.values(), key=lambda g: g["kickoff_utc"], reverse=True)
        prof = player_profile(rows, params=params)
        prof["name"] = rows[0]["name"] if rows else None
        out[key] = prof
    return out


def link_player_props(entries, history, match, cutoff, duel_factors=None):
    """`duel_factors` (2026-12-09): {(lado, player_id): {familia: factor, "attacker": nombre}} del
    duelo de banda con el XI confirmado (`wing_duels.defender_factors`); multiplica el factor rival
    de las faltas y tarjetas del defensor. Sin él, igual que antes."""
    props = [entry for entry in entries if entry["target_scope"] == "PLAYER"]
    if not props:
        return {}, {"priced_player_options": 0, "by_family": {}}, []
    players, sources, coaches = _appearances(history, match, cutoff)
    names = defaultdict(set)  # nombre normalizado -> {(lado, id)}
    for key, games in players.items():
        for game in games.values():
            names[_norm_name(game["name"])].add(key)

    def evidence_for(offered, family, threshold):
        """(estado, evidencia o None) de un jugador para la estadística de `family`."""
        matches, identity_basis = resolve_player(offered, names)
        base = BASE_FAMILY.get(family, family)
        if base not in METRICS or threshold is None:
            return "STATISTIC_OR_THRESHOLD_NOT_IMPLEMENTED", None
        if not players:
            return "NO_LINKED_PLAYER_HISTORY", None
        if len(matches) != 1:
            return ("AMBIGUOUS_PLAYER_NAME" if matches else "PLAYER_ID_NOT_RESOLVED_FROM_HISTORY"), None
        side, pid = next(iter(matches))
        games = players[side, pid]
        metric, fields = METRICS[base]
        blocked_factor = None
        if base == "PLAYER_SHOTS":
            from bet_engine.markets.staking_and_policy import player_props_params

            blocked_factor = ((player_props_params().get("families") or {}).get(base) or {}).get("blocked_factor")
        sample = []
        for game in sorted(games.values(), key=lambda item: item["kickoff_utc"], reverse=True):
            values = [stat_value(game["stats"], block, key) for block, key in fields]
            if all(value is not None for value in values):
                row_out = {k: v for k, v in game.items() if k not in {"name", "stats"}}
                micro = _extract_player_micro(game["stats"], metric)
                if micro:
                    row_out["micro"] = micro
                row_out["value"] = sum(values)
                missing = "blocked_shots_missing" in row_out
                if base != "PLAYER_SHOTS":
                    row_out.pop("blocked_shots_missing", None)
                elif missing and blocked_factor:
                    # `value` sigue siendo lo que da la API; la tasa del motor usa el valor compensado.
                    row_out["value_model"] = round(row_out["value"] * float(blocked_factor), 4)
                sample.append(row_out)
        sample, sample_scope = choose_sample_scope(sample)
        minutes = sum(game["minutes"] for game in sample)
        if len(sample) < MIN_PLAYER_SAMPLE_MATCHES or minutes < MIN_PLAYER_SAMPLE_MINUTES:
            return "INSUFFICIENT_OBSERVED_SAMPLE", None
        status = "DESCRIPTIVE_XI_PENDING"
        ev_doc = {
            "status": status, "player_id": pid, "side": side,
            "identity_basis": identity_basis,
            "sample_competition_id": match["league_id"], "sample_season": match["season"],
            "sample_scope": sample_scope,
            "sample_competitions": dict(Counter(str(game.get("league_name") or game.get("league_id"))
                                                for game in sample)),
            "metric": metric, "threshold_at_least": threshold, "n_valid": len(sample),
            "n_missing_metric_in_observed_appearances": sum(
                1 for game in games.values()
                if sample_scope == SCOPE_SEASON or game.get("same_competition", True)) - len(sample), "valid_minutes": minutes,
            "hits": sum(game["value"] >= threshold for game in sample), "sample": sample,
        }
        if side in coaches:
            ev_doc["recent_coach_in_sample"] = coaches[side]
        from bet_engine.markets.staking_and_policy import player_props_params

        ev_doc["opponent_factor"] = round(
            opponent_factor(match, side, base, cutoff, player_props_params().get("opponent")), 4)
        duel = (duel_factors or {}).get((side, pid)) or {}
        if base in duel:
            ev_doc["duel_factor"] = duel[base]
            ev_doc["duel_attacker"] = duel.get("attacker")
            ev_doc["opponent_factor"] = round(ev_doc["opponent_factor"] * float(duel[base]), 4)
        return status, ev_doc

    linked, coverage = {}, defaultdict(Counter)
    for entry in props:
        family = entry["market_family"]
        if entry["temporal_scope"] != "FT":
            status = "PERIOD_NOT_SUPPORTED"
        elif family in PAIR_FAMILIES:
            pair = [p.strip() for p in str(entry.get("target_entity") or "").split("||")]
            docs = [evidence_for(name, family, 1) for name in pair] if len(pair) == 2 else []
            bad = next((st for st, doc in docs if doc is None), None) if docs else "PAIR_NOT_PARSED"
            status = bad or "DESCRIPTIVE_XI_PENDING"
            if not bad:
                (_, ev_a), (_, ev_b) = docs
                pick = str(entry.get("direction") or "")
                # La evidencia de primer nivel es la del jugador elegido (o la del primero en empate /
                # "cualquiera"), para el contexto de XI; las dos van en `pair`.
                lead = ev_b if pick == "b" else ev_a
                linked[entry["selection_id"]] = {**lead, "pair": [ev_a, ev_b], "pair_names": pair,
                                                 "pair_pick": pick, "pair_family": family}
        else:
            status, ev_doc = evidence_for(entry.get("target_entity"), family, _threshold(entry))
            if ev_doc is not None:
                linked[entry["selection_id"]] = ev_doc
        coverage[family][status] += 1
    return linked, {"priced_player_options": len(props), "by_family": coverage}, list(sources.values())


# 2026-12-07: ajuste por rival de los props de jugador. Lo que concede el rival por partido en la
# estadística de equipo de la familia (remates, a puerta, faltas, amarillas, goles) frente a la media
# de la liga, encogido con `k_matches` partidos de la media y elevado a `beta`; ambos ajustados fuera
# de muestra (`tools/evaluate_player_props.py` → `config/player_props.json`).
OPPONENT_METRIC = {
    "PLAYER_SHOTS": "shots", "PLAYER_ON_TARGET": "on_target", "PLAYER_FOULS_COMMITTED": "fouls",  # faltas del rival
    "PLAYER_CARDS": "yellow", "PLAYER_SCORER": "goals", "PLAYER_ASSISTS": "goals", "PLAYER_GOAL_OR_ASSIST": "goals",
}


def opponent_factor_from_rows(opp_conceded, league_values, k_matches, beta):
    """`opp_conceded`: valores por partido que concede el rival; `league_values`: valores de la liga
    (producción y concesión de los partidos de ambos equipos) para la media."""
    league = [v for v in league_values if v is not None]
    opp = [v for v in opp_conceded if v is not None]
    if not league or not beta:
        return 1.0
    mean = sum(league) / len(league)
    if mean <= 0:
        return 1.0
    shrunk = (sum(opp) + k_matches * mean) / (len(opp) + k_matches)
    return (shrunk / mean) ** beta


def opponent_factor(match, side, family, cutoff, params):
    """Factor para un jugador del lado `side` con las observaciones de equipo de la preselección."""
    metric = OPPONENT_METRIC.get(family)
    spec = (params or {}).get(family) or {}
    if not metric or not spec.get("beta") or side not in ("home", "away"):
        return 1.0
    obs = match.get("statistical_observations") or {}
    other = "away" if side == "home" else "home"

    def rows(s):
        out = []
        for row in obs.get(s) or []:
            kickoff = temporal_stamp(row.get("kickoff_utc"))
            if (row.get("status") == "FT" and kickoff is not None and kickoff < cutoff
                    and (row.get("league_id"), row.get("season")) == (match.get("league_id"), match.get("season"))):
                out.append(row)
        return out

    opp_rows = rows(other)
    conceded = [_count((r.get("conceded") or {}).get(metric)) for r in opp_rows]
    league = [_count((r.get(k) or {}).get(metric)) for s in ("home", "away") for r in rows(s) for k in ("own", "conceded")]
    return opponent_factor_from_rows(conceded, league, float(spec.get("k_matches", 10)), float(spec["beta"]))
