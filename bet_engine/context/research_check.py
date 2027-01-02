"""Contraste automático de un informe de investigación con la ficha del partido (decisión del usuario, 2026-12-29).

Un informe con un dato falso puede llevar al cierre a deducciones erróneas. Antes de que lo lea se contrasta lo que
se puede comprobar sin IA: resultados citados, once probable frente a bajas, sancionados y plantilla del rival,
entrenador actual y enlaces. Son avisos: nunca bloquean ni corrigen el informe. Leer texto libre puede dar algún
aviso falso, y una mala interpretación táctica no se detecta; por eso «SIN_AVISOS» no significa «verdadero».
"""
from __future__ import annotations

import ipaddress
import json
import re
import socket
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from hashlib import sha256
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import quote, urlsplit, urlunsplit

from bet_engine.context.lineup_dependency import _tokens
from bet_engine.context.match_dossier import same_coach

# DUDOSO se muestra pero no cambia el semáforo: sin fecha no se sabe seguro de qué partido habla el texto.
GRAVE, REVISAR, DUDOSO = "GRAVE", "REVISAR", "DUDOSO"
MONTHS = {m: i for i, group in enumerate((
    "enero january jan ene", "febrero february feb", "marzo march mar", "abril april apr abr", "mayo may",
    "junio june jun", "julio july jul", "agosto august aug ago", "septiembre september sept sep",
    "octubre october oct", "noviembre november nov", "diciembre december dec dic"), 1) for m in group.split()}
SCORE = re.compile(r"(?<![\d\-–.,:/%])(\d)\s?[-–]\s?(\d)(?![\d\-–%]|[.,:/]\d)")
GENERIC = {"club", "city", "united", "real", "sporting", "deportivo", "atletico", "athletic", "town", "rovers",
           "football", "women", "the", "del", "los", "las", "and", "sport", "sports", "team", "new", "san", "bank",
           "national", "nacional", "racing", "union", "future", "stade", "olympic", "olympique", "county", "saint"}
OLD = re.compile(r"\b(?:19\d\d|20[01]\d|202[0-5])\b|temporada (?:pasada|anterior)|\bida\b|hist[oó]ric", re.I)
NOT_FULL_TIME = re.compile(r"penal|tanda|c[oó]rner|remate|tiro|tarjeta|amarilla|balance|global|agregado|descanso|"
                           r"minuto|\d['’′]|parte|\bHT\b|marcador|adelant|ventaja|parcial|guion|escenario|si el|probable|"
                           r"autor|ganando|perdiendo|remont|abajo|\bgol\b|goles|anot|marc[oó]|asist|primer tiempo|"
                           r"encaj|puntos|pr[oó]rroga|err[oó]ne|suspendid|curso|\biba|temporada|encuentros|partidos|duelos",
                           re.I)
RESULT_WORD = re.compile(r"derrota|victoria|empat|gan[oóa]|perdi|venci|cay[oó]|triunf|gole", re.I)
# «el 0-1 de X nació de…» es el momento de un gol, no un resultado final.
ARTICLE = re.compile(r"\b(?:el|del|al|un|con)\s*$", re.I)
AFTER = re.compile(r"^\s*(?:(?:vs\.?|en|ante|al?|contra|frente al?|del?|con)\s+(?:el |la |los )?)?(?=[A-ZÀ-ÞĀ-Ž])")
DATE = re.compile(r"\b(\d{1,2})(?:[/-](\d{1,2})(?:[/-]20\d\d)?|\s+(?:de\s+)?([A-Za-z]{3,10}))\b")
XI_HEAD = re.compile(r"^\W*(?:[\d.]+\W+)?(?:XI|once)\s+(?:titular\s+)?probable\b", re.I)
# «A sancionado 3 partidos»; «vuelve de sanción» o «cumplió» no son una baja de hoy.
BANNED_WORD = re.compile(r"sancionad|suspendid|suspensi[oó]n|sanci[oó]n", re.I)
NOT_BANNED = re.compile(r"vuelv|regres|recuper|cumpli|tras (?:la |su )?(?:sanci|suspens)|sin sanci|\bno (?:est[aá]|hay|tiene)|"
                        r"apercib|riesgo|evit|si ve|a una amarilla|levant|para el partido de|copp?a|liga|cuando|no afecta", re.I)
NAME = re.compile(r"[A-ZÀ-ÞĀ-Ž][\w'’\-]+(?:\s+(?:(?:de|da|do|dos|van|der|den|el|al|bin|di|la|le)\s+)*[A-ZÀ-ÞĀ-Ž][\w'’\-]+)*")
BANNED = re.compile(rf"(?P<a>{NAME.pattern})\s+(?:est[aá]\s+|sigue\s+|fue\s+)?(?:sancionado|suspendido|\d+ partidos?\b(?=$|\s*(?:de |y multa)))"
                    rf"|(?:[Ss]anción|[Ss]uspensión)\s+(?:oficial\s+)?(?:de|a)\s+(?P<b>{NAME.pattern})")
# Una sanción que el informe no da por segura no contradice el once (Jagiellonia–Crystal Palace: «Confirmación oficial de la
# sanción de Pino: no se encontró»). La duda debe ir pegada a la sanción: «Navarro está sancionado y no se encontró quién lo
# sustituye» sigue siendo una sanción dada por cierta.
_BAN = r"(?:sancionad|suspendid|suspensi[oó]n|sanci[oó]n)\w*"
BAN_IN_DOUBT = re.compile(
    rf"\b(?:posibles?|presunt[oa]s?|supuest[oa]s?|eventual|probable|podr[ií]an?|estar[ií]an?|(?:falta|queda|pendiente|sin|por|hay que|habr[aá] que)"
    rf"(?:\s+\w+){{0,2}}\s+(?:confirm|verific|aclar|comprob)\w*)\s+(?:[\w'’\-]+\s+){{0,6}}?{_BAN}"
    rf"|{_BAN}(?:\s+(?:de|a)(?:\s+[\w'’\-]+){{1,4}}?)?\W{{1,4}}(?:(?:a[uú]n|todav[ií]a|est[aá]|sigue|queda)\s+){{0,2}}"
    r"(?:sin (?:confirm|verific)\w*|por (?:confirm|verific)\w*|pendiente de (?:confirm|verific)\w*|NOVERIFICAD[OA])", re.I)
NOT_FOUND = re.compile(r"\bno (?:se )?(?:ha |han |pudo |pudieron )?(?:podido |sido )?(?:encontr|localiz|hall|verific|confirm|consta)\w*", re.I)
MISSING_HEAD = re.compile(r"^#.*(?:faltante|por confirmar|sin confirmar|no verificad|pendiente)", re.I)
# «jugó sin su columna titular (Vila, Spenhay y Gonzales sancionados…)» habla de un partido pasado.
PAST_BAN = re.compile(rf"\bjug(?:[oó]|aron)\s+sin\b.*{_BAN}", re.I)
URL = re.compile(r"https?://[^\s<>\]\"]+")


# Reparto del balón que el informe atribuye a un equipo (2026-12-29; El Geish–Ceramica: «Ceramica cede el balón» salía
# de un solo partido, con 63, 64 y 80 % de posesión en los demás).
CEDES = re.compile(r"\bced(?:e|er|er[aá]|iendo|e[nr]?)\s+(?:la |el )?(?:pelota|bal[oó]n|posesi[oó]n)|"
                   r"\besper(?:a|ar[aá])\s+(?:atr[aá]s|para (?:correr|salir))|\bconcede posesi[oó]n", re.I)
DOMINATES = re.compile(r"\b(?:tendr[aá]|domina(?:r[aá]|ndo)?|acapara|monopoliza)\s+(?:m[aá]s |la |el )*(?:pelota|bal[oó]n|posesi[oó]n)", re.I)
# Conductas de un tramo o de un tipo de rival, no una descripción general.
ONLY_SOMETIMES = re.compile(r"ante rivales|por delante|ventaja|tras (?:marcar|adelantarse)|\bsi\b|puede|no (?:cede|domina)|"
                            r"a veces|alterna|m[aá]s posesi[oó]n que", re.I)
# «sin ceder el balón», «no quiere ceder la pelota» dicen lo contrario (Beitar–Bnei Sakhnin, 2026-12-29); «no solo domina…» afirma.
NEGATED = re.compile(r"\b(?:sin|no(?!\s+s[oó]lo\b)|nunca|jam[aá]s|tampoco|ni|evita\w*|lejos de|en vez de|en lugar de)"
                     r"(?:\s+\w+){0,3}\s*$", re.I)
HIGH, LOW, MIN_POSSESSION = 55, 45, 3
# Qué debe hacer el analista final con cada fallo: se añade al aviso y va escrito en su encargo.
GUIDANCE = {
    "SANCIONADO_EN_EL_ONCE": "No lo cuentes como titular ni uses los duelos en que aparece hasta confirmarlo; di quién ocuparía su puesto.",
    "JUGADOR_DEL_RIVAL": "Descarta los duelos y roles que el informe le da en ese equipo.",
    "BAJA_EN_EL_ONCE": "Comprueba si llega y si la sanción vale para esta competición; mientras tanto, no apoyes nada en su presencia.",
    "ENTRENADOR_DISTINTO": "Comprueba a qué entrenador describe el informe; si es al anterior, no uses su lectura táctica.",
    "RESULTADO_NO_COINCIDE": "Usa el marcador de la ficha y no la racha que el informe saca del suyo, salvo que hable de otro partido.",
    "ENLACES_QUE_NO_EXISTEN": "Los datos que solo se apoyan en esos enlaces son NO_VERIFICADO.",
    "ESTILO_NO_COINCIDE": "No des ese guion por hecho: razona con toda la muestra quién tendrá el balón hoy, según el rival, y dilo en tu plan. "
                          "Si aun así lo mantienes, explica por qué este partido sería distinto.",
}


MAYBE_FALSE = "Puede ser una falsa alarma: contrástalo con la ficha antes de darlo por error."


def _plain(text: str) -> str:
    """Texto sin URL ni marcas Markdown, conservando las líneas."""
    text = re.sub(r"\]\((?:[^()\s]|\([^()]*\))*\)", "]", text)
    text = re.sub(r"<sup>.*?</sup>", "", URL.sub(" ", text))
    return re.sub(r"[*_`\\\[\]]", "", text)


def _similar(a: str, b: str) -> bool:
    return a == b or (min(len(a), len(b)) >= 5 and SequenceMatcher(None, a, b).ratio() >= 0.86)


def same_player(a: Any, b: Any) -> bool:
    """«J. Arthur», «Arthur Justice» y «Justice Arthur» son el mismo; «A. Tarek» y «Karim Tarek», no."""
    ta, tb = _tokens(a), _tokens(b)
    fa, fb = [t for t in ta if len(t) > 2], [t for t in tb if len(t) > 2]
    if not fa or not fb:
        return False
    short, long_, other_short, other_long = (fa, fb, ta, tb) if len(fa) <= len(fb) else (fb, fa, tb, ta)
    if not all(any(_similar(s, t) for t in long_) for s in short):
        return False
    initials = {t for t in other_short if len(t) == 1}
    long_initials = {t for t in other_long if len(t) == 1}
    rest = {t[0] for t in long_ if not any(_similar(s, t) for s in short)} | long_initials
    return not initials or not rest or bool(initials & rest)


# «XI probable: el de Exeter con pocas variantes»: remite a una alineación ya descrita (Newport–Shrewsbury, 2026-12-29).
SAME_XI = re.compile(r"\W*(?:(?:ser[ií]a|repetir[ií]a)\s+)?(?:(?:el|la)\s+(?:mism[oa]\b|de\s|del\s)|sin cambios|repetir)", re.I)
LINED_UP = re.compile(r"\b(?:jugaron|aline[oó] a|form[oó] con|sali[oó] con|salieron)\s*:?\s+(.+?)(?=\.\s|\.?$)")


# Lo que se escribe junto al once no siempre son titulares (Southampton–Cardiff, 2026-12-31: «Ausentes: Salech»;
# Al-Qadisiyah–Al Khaleej, 2027-01-02: «Kanabah no aparece como titular»). Reglas que no dependen de una redacción:
# cubiertos los once puestos, lo que sigue es comentario; una frase que habla de ausencias no añade titulares; y en
# «Sano: pivote, baja entre centrales» el titular es Sano, no quien salga en su descripción. Quien está en la propia
# lista sigue contando aunque después se le dé por sancionado: esa contradicción es la que hay que avisar.
OUT = re.compile(r"\b(?:no|tampoco|ni|nunca)\s+(?:\w+\s+){0,2}?(?:aparec\w*|figura\w*|est[aá]n?|estar[aá]n?|jueg\w*|jugar\w*|"
                 r"entra\w*|viaj\w*|cuenta\w*|disponib\w*|titular\w*|incluy\w*)\b|"
                 r"\b(?:ausentes?|lesionad[oa]s?|sancionad[oa]s?|suspendid[oa]s?|descartad[oa]s?|indisponibles?|excluid[oa]s?|"
                 r"se (?:lo )?pierden?|(?:sigue|est[aá]|queda)n? fuera|ausencias?\s+(?:de|del|por|confirmad\w+)|"
                 r"(?:las?|es|son|ser[aá]n?|sigue|siguen|como)\s+bajas?|bajas?\s+(?:confirmad\w+|segur\w+|por\s+(?:lesi|sanci|enferm|tarjet)\w*))\b",
                 re.I)
OTHERS_ABSENCE = re.compile(r"\bsi\s.*$|(?<=\w\s)(?:ante|por|tras|dada|debido a|pese a)\s+(?:las?|el|una)\s+"
                            r"(?:bajas?|ausencias?|sancionad|lesionad|suspendid)\w*.*$|"
                            r"(?<=\w\s)(?:sustitu|reempla|relev|en lugar de)\w*\s.*$", re.I)
# «Bajas:», «Ausencias confirmadas, en ambos once:», «Fuera:».
OUT_LABEL = re.compile(r"^\W*(?:\w+\s+){0,2}?(?:bajas?|ausen(?:tes?|cias?)|lesionad[oa]s?|sancionad[oa]s?|suspendid[oa]s?|"
                       r"descartad[oa]s?|fuera|no (?:est[aá]n?|juegan?))\b[^.;:]{0,60}:", re.I)
POSITION = re.compile(r"^\W*(?:porter|arquer|guardameta|defens|zaga|l[ií]nea|later|central|carriler|medi|centrocamp|pivot|doble|"
                      r"interior|volant|extrem|banda|delant|ataque|atac|punta|arriba|atr[aá]s)", re.I)
SENTENCE_END = re.compile(r"(?<=[^\W\d_]{3}[.])\s+|(?<=[)\d][.])\s+")
LABEL = re.compile(r"^(?P<label>[^.;:]{2,70}?)(?P<sep>:|\s[–—-])\s+(?P<rest>.+)$")
STARTERS = 11


class ReferredXI(list):
    """Once que el informe no escribe, solo remite a otro partido: sus avisos nunca son GRAVE."""


def _names(parts: Iterable[str], split: str = "") -> list[str]:
    names = []
    for part in parts:
        part = re.sub(r"\([^)]*\)", " ", re.sub(r"\bsin\s+[A-ZÀ-Þ][\w'’\-]+", " ", part))
        for piece in re.split(rf"[;,:.]\s|\s(?:y|o|e{split})\s|/", part + " "):
            if (m := NAME.search(piece)) and len(piece.split()) <= 6:
                names.append(m.group(0).strip())
    return list(dict.fromkeys(names))


def _is_out(text: str) -> bool:
    """Habla de alguien que no juega. «… o Gudmundsson si Zac no está al 100 %» es una condición y «Arrey, titular ante
    la baja de Niakaté» habla de Arrey."""
    return bool(OUT.search(OTHERS_ABSENCE.sub("", text)))


def _player_line(text: str) -> list[str] | None:
    """«Sano (MC): pivote…» -> [«Sano (MC)»]; vacío si esa línea lo da por ausente y None si no describe a un jugador."""
    m = LABEL.match(text)
    if (not m or not NAME.search(m["label"]) or POSITION.match(m["label"]) or len(_names([m["rest"]])) >= 4
            or not (m["rest"][0].islower() or m["sep"] == ":" and m["label"].rstrip().endswith(")"))):
        return None
    return [] if _is_out(re.split(r"[,;.]", m["rest"])[0]) else [m["label"]]


def _lineup_parts(lines: Iterable[str]) -> list[str]:
    """Los trozos que forman el once: hasta cubrir los once puestos y sin lo que habla de ausencias."""
    kept, filled = [], 0
    for line in lines:
        line = re.sub(r"\([^)]*\)", "()", line)
        if OUT_LABEL.match(line):
            continue
        whole = _player_line(line)
        for sentence in [line] if whole is not None else SENTENCE_END.split(line):
            if OUT_LABEL.match(sentence):
                continue
            parts = whole if whole is not None else _player_line(sentence)
            if parts is None:
                parts = [p for p in re.split(r";\s", sentence) if not _is_out(p) or len(_names([p])) >= 4]
            kept += parts
            if sentence.rstrip().endswith(":"):  # «Según la previa local, el once es:»
                continue
            # «A / B» y «A o B» son un solo puesto; «Defensa:» y «PROBABLE» no son ninguno.
            slots = [re.sub(r"[^;,.:]*:\s", " ", re.sub(r"(?:/|\s[ou]\s)[^;,.]*", " ", p) + " ") for p in parts]
            filled += sum(not n.isupper() for n in _names(slots))
            if filled >= STARTERS:
                return kept
    return kept


def _referred_xi(lines: list[str], i: int, chunk: str) -> list[str]:
    """La alineación del mismo apartado a la que remite el once probable, sin los jugadores que ese once pone en duda."""
    start = next((j for j in range(i, -1, -1) if lines[j].lstrip().startswith("#")), 0)
    found = []
    for line in lines[start:i]:
        for m in LINED_UP.finditer(line):
            names = _names([m.group(1)], "|con")
            if 9 <= len(names) <= 12:
                found.append((line[max(0, m.start() - 60):m.start()], names))
    if not found:
        return []
    rival = NAME.search(chunk)
    named = [names for before, names in found if rival and rival.group(0) in before]
    changed = NAME.findall(chunk)
    return [n for n in (named or [found[0][1]])[0] if not any(same_player(n, c) for c in changed)]


def probable_xi(text: str) -> list[list[str]]:
    """Nombres de cada bloque «XI probable» (sin alternativas ni paréntesis), en el orden del informe."""
    lines, blocks = _plain(text).splitlines(), []
    for i, line in enumerate(lines):
        if not XI_HEAD.match(line):
            continue
        chunk = [re.sub(r"^.*?probable(?:\s+con rol)?\s*(?:\([^)]*\))?\s*[.:]*", "", line, count=1, flags=re.I)]
        for nxt in lines[i + 1:]:
            s = nxt.strip()
            if s.startswith("#") or s == "---" or XI_HEAD.match(nxt) or re.match(r"^\d+\W+[A-ZÁÉÍÓÚ]", s):
                break
            chunk.append(s)
        table = [[c.strip() for c in s.strip("|").split("|")] for s in chunk if s.startswith("|")]
        if table:
            column = next((j for row in table for j, cell in enumerate(row) if "jugador" in cell.lower()), 1)
            source = [row[column] for row in table if len(row) > column and "jugador" not in row[column].lower()]
        else:
            source = _lineup_parts(re.split(r"alternativ", s, maxsplit=1, flags=re.I)[0] for s in chunk)
        names = _names(source)
        if len(names) < 9 and SAME_XI.match(chunk[0]) and (base := _referred_xi(lines, i, " ".join(chunk))):
            names = ReferredXI(base)
        blocks.append(names)
    return blocks


def _sides(blocks: list[list[str]], squads: dict[str, list[str]]) -> dict[str, list[str]]:
    """Asigna cada once al equipo cuya plantilla reconoce mejor; con empate no se asigna."""
    out: dict[str, list[str]] = {}
    for names in blocks:
        hits = {s: sum(any(same_player(n, p) for p in squads[s]) for n in names) for s in squads}
        best = max(hits, key=hits.get)
        if hits[best] >= 3 and list(hits.values()).count(hits[best]) == 1 and best not in out:
            out[best] = names
    return out


def _ban_is_certain(clause: str, sentence: str, missing: bool) -> bool:
    """El informe da la sanción por hecha para hoy; `missing`: está en su lista de datos que faltan."""
    doubt = BAN_IN_DOUBT.search(sentence[sentence.find(clause):])  # «la sanción de Navarro, sin confirmar»
    if doubt and doubt.start() < len(clause) or PAST_BAN.search(sentence):
        return False
    noun = re.search(r"(?:sanci[oó]n|suspensi[oó]n)\b", clause, re.I)
    return not noun or not (NOT_FOUND.search(sentence) or missing and re.search(r"confirmaci[oó]n|resoluci[oó]n", clause, re.I))


def _check_players(plain: str, blocks: list[list[str]], dossier: dict[str, Any], add: Callable) -> tuple[int, list[str]]:
    """Jugadores comprobados y equipos cuyo once no se pudo leer."""
    squads = {s: [p["name"] for p in (dossier["sides"][s].get("squad") or []) if p.get("name")]
              + [p["name"] for p in (dossier["sides"][s].get("regulars") or {}).values() if p.get("name")]
              for s in ("home", "away")}
    xi = _sides(blocks, squads)
    for side, names in xi.items():
        rival = "away" if side == "home" else "home"
        team = dossier.get(side) or side
        where = "la alineación que toma como once probable" if isinstance(names, ReferredXI) else "el once probable"
        out = [(a.get("player"), f"la API lo da de baja ({a.get('reason') or 'sin motivo'})")
               for a in (dossier.get("absences") or {}).get(side) or [] if a.get("certainty") != "DUDA"]
        for flag in dossier.get("context_flags") or []:
            if m := re.match(rf"{side.upper()}_POSIBLE_SANCION: (.+?) expulsado el (\S+)", flag):
                out.append((m.group(1), f"fue expulsado el {m.group(2)} y puede estar sancionado"))
        for name in names:
            for player, why in out:
                if player and same_player(name, player):
                    add(REVISAR, "BAJA_EN_EL_ONCE", f"Pone a {name} en {where} de {team}, pero {why}.")
            if (len([t for t in _tokens(name) if len(t) > 2]) >= 2 and any(same_player(name, p) for p in squads[rival])
                    and not any(same_player(name, p) for p in squads[side])):
                add(GRAVE, "JUGADOR_DEL_RIVAL", f"Pone a {name} en el once de {team}, pero en la ficha juega en "
                                                f"{dossier.get(rival) or rival}.")
    # Contradicción interna: el propio informe dice que está sancionado y aun así lo alinea. La frase debe unir
    # directamente al jugador con la sanción; solo se miran nombres que la ficha reconoce.
    known = [(n, REVISAR if isinstance(names, ReferredXI) else GRAVE) for names in xi.values() for n in names if any(same_player(n, p) for ps in squads.values() for p in ps)]
    missing = False
    for line in plain.splitlines():
        if line.startswith("#"):
            missing = bool(MISSING_HEAD.match(line))
        if not BANNED_WORD.search(line) or NOT_BANNED.search(line):
            continue
        for sentence, clause in ((s, c) for s in re.split(r"[;.]\s", line) for c in re.split(r",\s|\s[—–]\s|:\s", s)):
            hit = BANNED.search(clause)
            if hit and not _ban_is_certain(clause, sentence, missing):
                continue
            for name, severity in known if hit else ():
                said = hit.group("a") or hit.group("b")
                if same_player(name, said):
                    # «Cardona sancionado» era Edwin, del rival, y el titular Jorge (Nacional–Once Caldas): con otro del mismo
                    # apellido en la ficha no se sabe de cuál habla.
                    twin = len(_tokens(name)) > len(_tokens(said)) and any(
                        same_player(p, said) and not same_player(p, name) for ps in squads.values() for p in ps)
                    add(DUDOSO if twin else severity, "SANCIONADO_EN_EL_ONCE",
                        f"Pone a {name} en el once probable, pero el propio informe lo da por sancionado: "
                        f"«{clause.strip()[:120]}».")
    return sum(len(n) for n in xi.values()), [dossier.get(s) or s for s in ("home", "away") if s not in xi]


def _check_style(plain: str, dossier: dict[str, Any], add: Callable) -> int:
    """«Cede el balón» / «domina la posesión» frente a la posesión real con el entrenador actual."""
    names = {s: {t for t in _tokens(dossier.get(s)) if len(t) >= 3 and t not in GENERIC} for s in ("home", "away")}
    both = names["home"] & names["away"]
    names = {s: v - both for s, v in names.items()}
    samples = {}
    for s in names:
        side = dossier["sides"][s]
        coach = (side.get("coach_regime") or {}).get("current")
        samples[s] = [m for m in side.get("matches") or [] if m.get("possession") is not None
                      and m.get("comp_kind") != "AMISTOSO" and coach and same_coach(m.get("coach"), coach)][:10]
    section, seen, checked = None, set(), 0
    for line in plain.splitlines():
        words = _tokens(line)
        if line.lstrip().startswith("#"):
            here = [s for s in names if names[s] & set(words)]
            section = here[0] if len(here) == 1 else None
            continue
        for sentence in re.split(r"[.;|]\s|[.;|]$", line):
            for cedes, pattern in ((True, CEDES), (False, DOMINATES)):
                for hit in pattern.finditer(sentence):
                    # El sujeto es el último equipo nombrado antes del verbo; si no hay, el del apartado.
                    before = [s for t in _tokens(sentence[:hit.start()]) for s in names if t in names[s]]
                    team = before[-1] if before else section
                    sample = samples.get(team) or []
                    if (ONLY_SOMETIMES.search(sentence) or NEGATED.search(sentence[:hit.start()])
                            or re.search(r"\b(?:rival|oponente|adversario)\b[^,;]{0,25}$", sentence[:hit.start()], re.I)
                            or len(sample) < MIN_POSSESSION):
                        continue
                    checked += 1
                    against = [m for m in sample if (m["possession"] >= HIGH if cedes else m["possession"] <= LOW)]
                    if len(against) * 3 < len(sample) * 2 or (team, cedes) in seen:
                        continue
                    seen.add((team, cedes))
                    values = ", ".join(f"{m['possession']:.0f} % ante {m['opponent']}" for m in sample[:6])
                    add(REVISAR, "ESTILO_NO_COINCIDE",
                        f"Dice que {dossier[team]} {'cede el balón' if cedes else 'domina la posesión'} "
                        f"(«…{' '.join(sentence[max(0, hit.start() - 70):hit.end() + 50].split())}…»). En la ficha, con el entrenador actual, tuvo "
                        f"{f'{HIGH} % o más' if cedes else f'{LOW} % o menos'} en {len(against)} de {len(sample)} partidos con dato: {values}.")
    return checked


def _opponents(dossier: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Palabra distintiva del rival -> sus partidos en la ficha (de cualquiera de los dos equipos)."""
    today = {t for s in ("home", "away") for t in _tokens(dossier.get(s))}
    by_name: dict[str, list[dict[str, Any]]] = {}
    for s in ("home", "away"):
        for m in dossier["sides"][s].get("matches") or []:
            if m.get("opponent") and m.get("gf") is not None and m.get("ga") is not None:
                by_name.setdefault(m["opponent"], []).append(m)
    words: dict[str, set[str]] = {}
    for name in by_name:
        for t in _tokens(name):
            if len(t) >= 3 and t not in GENERIC and t not in today:
                words.setdefault(t, set()).add(name)
    return {w: by_name[next(iter(names))] for w, names in words.items() if len(names) == 1}


def _check_scores(plain: str, dossier: dict[str, Any], add: Callable) -> int:
    opponents, checked = _opponents(dossier), 0
    today = {t for s in ("home", "away") for t in _tokens(dossier.get(s))}
    for line in plain.splitlines():
        if re.match(r"^[a-z_]+:", line):
            continue
        for segment in re.split(r"[;|()]|\.\s", line):
            if OLD.search(segment):
                continue
            scores = list(SCORE.finditer(segment))
            mentions = [(m.start(), m.end(), w) for m in re.finditer(r"[^\W\d_]+", segment)
                        for w in ["".join(_tokens(m.group(0)))] if w in opponents]
            for i, sc in enumerate(scores):
                lo = scores[i - 1].end() if i else 0
                hi = scores[i + 1].start() if i + 1 < len(scores) else len(segment)
                before, after = segment[lo:sc.start()], segment[sc.end():hi]
                if ARTICLE.search(before) or re.match(r"\s*(?:vs|ante|al?|en)\b\.?\s*$", after):
                    continue
                if joined := AFTER.match(after):  # el marcador va con el nombre que le sigue
                    start = sc.end() + joined.end()
                    near = [(0, w) for b, _, w in mentions if start <= b <= start + 14 and "," not in segment[start:b]]
                    # «Tercero 1-1 Rival»: el otro equipo debe ser uno de los de hoy.
                    prev = re.search(r"([A-ZÀ-ÞĀ-Ž][^\W\d_]*)(?:\s+(?:gan[oó]|empat[oó]|venci[oó]|perdi[oó]|cay[oó]))?\s*$", before)
                    if prev and not RESULT_WORD.search(prev.group(1)):
                        if "".join(_tokens(prev.group(1))) not in today:
                            continue
                else:
                    near = [(sc.start() - e, w) for b, e, w in mentions if b >= lo and 0 <= sc.start() - e <= 14
                            and "," not in segment[e:sc.start()]]
                    # «0-0 con Oldham y 2-0 en Exeter»: tras la «y» empieza otro partido; vale el rival que va detrás.
                    if near and re.fullmatch(r"\s+[ye]\s+", segment[sc.start() - min(near)[0]:sc.start()]):
                        near = []
                        if place := re.match(r"(?:\s+a cero)?\s+(?:en|ante|contra|con|frente a|al?)\s+(?:el |la )?", after):
                            start = sc.end() + place.end()
                            near = [(0, w) for b, _, w in mentions if start <= b <= start + 14 and "," not in segment[start:b]]
                if not near or len({id(opponents[w]) for _, w in near}) != 1:
                    continue
                around = segment[max(lo, sc.start() - 45):min(hi, sc.end() + 45)]
                if NOT_FULL_TIME.search(around) or not (RESULT_WORD.search(around) or min(near)[0] <= 3):
                    continue
                dates = {f"-{month:02d}-{int(m.group(1)):02d}" for m in DATE.finditer(line[max(0, line.find(segment)):][:len(segment) + 40])
                         if (month := int(m.group(2) or 0) or MONTHS.get((m.group(3) or "").lower(), 0))
                         and not SCORE.fullmatch(m.group(0))}
                if dates and not any(str(m["date"])[4:] in dates for m in opponents[near[0][1]]):
                    continue  # habla de otro partido que no está en la ficha
                matches, said = opponents[near[0][1]], sorted((int(sc.group(1)), int(sc.group(2))))
                checked += 1
                if all(sorted((int(m["gf"]), int(m["ga"]))) != said for m in matches):
                    real = ", ".join(f"{m['gf']}-{m['ga']} el {m['date']}" for m in matches[:3])
                    add(REVISAR if dates else DUDOSO, "RESULTADO_NO_COINCIDE",
                        f"Dice {sc.group(1)}-{sc.group(2)} ante {matches[0]['opponent']}; la ficha tiene {real}. Texto: "
                        f"«{' '.join(around.split())}».")
    return checked


def check_report(text: str, dossier: dict[str, Any] | None) -> dict[str, Any]:
    """Avisos del informe frente a la ficha. Función pura: no usa red."""
    notices: list[dict[str, str]] = []

    def add(level: str, code: str, detail: str) -> None:
        hint = f"{MAYBE_FALSE} {GUIDANCE[code]}" if level == DUDOSO else GUIDANCE[code]
        row = {"nivel": level, "codigo": code, "detalle": detail, "aclaracion": hint}
        if row not in notices:
            notices.append(row)

    checked = {"resultados": 0, "jugadores": 0, "entrenadores": 0, "estilo": 0}
    no_lineup: list[str] = []
    if dossier and isinstance(dossier.get("sides"), dict):
        plain = _plain(text)
        checked["resultados"] = _check_scores(plain, dossier, add)
        checked["jugadores"], no_lineup = _check_players(plain, probable_xi(text), dossier, add)
        checked["estilo"] = _check_style(plain, dossier, add)
        words = set(_tokens(plain))
        for s in ("home", "away"):
            coach = (dossier["sides"][s].get("coach_regime") or {}).get("current")
            tokens = [t for t in _tokens(coach) if len(t) > 2]
            if not tokens:
                continue
            checked["entrenadores"] += 1
            if not any(_similar(t, w) for t in tokens for w in words):
                add(REVISAR, "ENTRENADOR_DISTINTO", f"No nombra al entrenador actual de {dossier.get(s)} según la ficha ({coach}).")
    return {"avisos": notices, "comprobado": checked, "con_ficha": bool(dossier), "sin_once": no_lineup}


def level(notices: Iterable[dict[str, str]], checked: dict[str, int]) -> str:
    levels = {n["nivel"] for n in notices}
    if GRAVE in levels:
        return "ROJO"
    if REVISAR in levels:
        return "AMARILLO"
    return "SIN_AVISOS" if any(checked.values()) else "SIN_COMPROBAR"


class _NoLocalRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _public(newurl):
            raise urllib.error.URLError("redirección a una dirección no pública")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _public(url: str) -> bool:
    """El informe es texto ajeno: solo se abren direcciones web públicas, nunca la red local."""
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return False
    infos = socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)
    return all(ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos)


def fetch_status(url: str, timeout: float = 6.0) -> str:
    """ABRE | NO_EXISTE (404, 410 o dominio inexistente) | SIN_COMPROBAR (bloquea robots, tarda, falla)."""
    try:
        p = urlsplit(url)
        safe = urlunsplit((p.scheme, p.netloc.encode("idna").decode(), quote(p.path, safe="/%:@!$&'()*+,;=~-._"),
                           quote(p.query, safe="=&%:@!$'()*+,;/?~-._"), ""))
        if not _public(safe):
            return "SIN_COMPROBAR"
        request = urllib.request.Request(safe, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.build_opener(_NoLocalRedirect).open(request, timeout=timeout) as response:
            return "ABRE" if response.status < 400 else "SIN_COMPROBAR"
    except urllib.error.HTTPError as exc:
        return "NO_EXISTE" if exc.code in (404, 410) else "SIN_COMPROBAR"
    except socket.gaierror as exc:
        return "NO_EXISTE" if exc.errno == socket.EAI_NONAME else "SIN_COMPROBAR"
    except Exception:  # noqa: BLE001 - red ajena: cualquier fallo es «no se pudo comprobar»
        return "SIN_COMPROBAR"


def check_links(text: str, fetch: Callable[[str], str] = fetch_status, limit: int = 40) -> dict[str, Any]:
    from bet_engine.context.research_parser import parse_research_identity_and_metadata

    urls = list(dict.fromkeys(parse_research_identity_and_metadata(text).get("citation_urls") or []))[:limit]
    with ThreadPoolExecutor(max_workers=12) as pool:
        status = dict(zip(urls, pool.map(fetch, urls)))
    return {"total": len(urls), "abren": sum(v == "ABRE" for v in status.values()),
            "no_existen": [u for u, v in status.items() if v == "NO_EXISTE"],
            "sin_comprobar": sum(v == "SIN_COMPROBAR" for v in status.values())}


def sidecar(report: Path) -> Path:
    return report.with_name(report.stem + ".revision.json")


def review(report: Path, *, with_links: bool = False, fetch: Callable[[str], str] = fetch_status) -> dict[str, Any]:
    """Revisa un informe guardado con la ficha de su paquete. Los enlaces solo se abren al importar; el cierre
    reutiliza ese resultado si el archivo no ha cambiado."""
    raw = report.read_bytes()
    digest, text = sha256(raw).hexdigest(), raw.decode("utf-8-sig")
    try:
        dossier = json.loads((report.parents[2] / "ficha_partido.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        dossier = None
    result = check_report(text, dossier)
    links = None
    if with_links:
        links = check_links(text, fetch)
    else:
        try:
            saved = json.loads(sidecar(report).read_text(encoding="utf-8"))
            links = saved.get("enlaces") if saved.get("sha256") == digest else None
        except (OSError, ValueError, AttributeError):
            pass
    if links and links["no_existen"]:
        result["avisos"].append({"nivel": REVISAR, "codigo": "ENLACES_QUE_NO_EXISTEN",
                                 "detalle": f"{len(links['no_existen'])} de {links['total']} enlaces no existen: "
                                            + ", ".join(links["no_existen"][:3]),
                                 "aclaracion": GUIDANCE["ENLACES_QUE_NO_EXISTEN"]})
    return {"informe": report.name, "sha256": digest, "semaforo": level(result["avisos"], result["comprobado"]),
            **result, "enlaces": links}


def _unchecked_lines(result: dict[str, Any]) -> list[str]:
    """Lo que el revisor no pudo comprobar: el analista final debe saberlo, porque sin aviso parecería correcto."""
    lines, links = [], result.get("enlaces")
    if teams := result.get("sin_once"):
        lines.append(f"No se pudo leer el once probable de {' ni el de '.join(teams)}: bajas, sancionados y jugadores de otro club "
                     "están sin comprobar. **Qué hacer:** contrasta con la ficha a los titulares en que te apoyes; al que no "
                     "puedas confirmar, trátalo como `NO_VERIFICADO`.")
    if links is None:
        lines.append("No se comprobó si los enlaces del informe existen. **Qué hacer:** no des un dato por confirmado solo porque "
                     "lleve enlace; apóyate en lo que coincida con la ficha o con otro informe.")
    elif not links["total"]:
        lines.append("El informe no trae enlaces. **Qué hacer:** trata como `NO_VERIFICADO` lo que no confirme la ficha u otro informe.")
    elif links["sin_comprobar"]:
        lines.append(f"{links['sin_comprobar']} de {links['total']} enlaces no se pudieron abrir para comprobarlos. **Qué hacer:** no "
                     "significa que sean falsos, pero no des por confirmado un dato clave solo por llevar enlace.")
    return ["  - **Sin comprobar por el revisor:**", *(f"    - {x}" for x in lines)] if lines else []


def brief_lines(result: dict[str, Any]) -> list[str]:
    """Líneas para el encargo de cierre: resultado, aclaración de cada aviso (también los dudosos) y lo no comprobado."""
    c, notices = result["comprobado"], result["avisos"]
    if not result["con_ficha"]:
        out = ["  - **Contraste automático:** no se pudo hacer (sin ficha). Comprueba tú los datos antes de usarlos."]
    else:
        # Solo hay dudosos: no cambian el semáforo, pero «SIN_AVISOS» encima de una lista confundiría.
        label = "SOLO DUDOSOS" if result["semaforo"] == "SIN_AVISOS" and notices else result["semaforo"]
        out = [f"  - **Contraste automático con la ficha: {label}** ({c['resultados']} resultados, {c['jugadores']} jugadores, "
               f"{c['entrenadores']} entrenadores y {c.get('estilo', 0)} frases sobre la posesión comprobados)."]
        out[0] += (" Cada aviso puede ser un error del informe o de lectura: resuélvelo con la ficha u otra fuente y di "
                   "en el documento qué concluyes. Mientras no lo resuelvas, trata ese dato y lo que se deduce de él como "
                   "`NO_VERIFICADO`: no suma en `context_factors` ni sostiene el respaldo." if notices else
                   " Sin avisos no significa que todo sea cierto: lo no comprobado sigue siendo del informe.")
    if notices:
        out += ["  - **Aclaración para el analista final (automática):**",
                *(f"    - [{n['nivel']}] {n['detalle']} **Qué hacer:** {n.get('aclaracion') or GUIDANCE[n['codigo']]}" for n in notices)]
    return out + _unchecked_lines(result)
