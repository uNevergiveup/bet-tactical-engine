"""Método táctico de los encargos LLM (decisión del usuario, 2026-12-08).

El usuario quiere que el research y el cierre analicen cada partido como un analista táctico de
élite, no "por encima". Referencia de estilo: un análisis en vídeo del Real Madrid–Arsenal que
1. parte de una decisión reciente del entrenador (cambio del doble pivote) y la lee como preparación
   del rival;
2. distingue el dibujo inicial (4-2-3-1) de la estructura real con balón (3-2-5): salida desde el
   portero, centrales que conducen, pivote que baja, falso 9 que obliga al central a elegir, lateral
   que se mete por dentro, sobrecarga central que deja las bandas expuestas;
3. describe la fase sin balón (presión alta con banda trampa, repliegue 4-4-2) y sus grietas (cambio
   de orientación rápido, espalda del lateral que sube, transición tras pérdida);
4. revisa el balón parado en las dos áreas;
5. deriva las claves para ganar (bloque, bandas, zona 14, presión con disparador, contragolpe) y qué
   perfil de jugador las ejecuta, con partidos recientes donde se probó (y cómo salió);
6. propone el XI probable con roles con y sin balón, la alternativa y cuándo cambiaría el entrenador.

Este módulo lo convierte en instrucciones fijas para los dos encargos: scouting por equipo en el
research (Gemini Deep Research) y plan de partido en el cierre. El nivel de la competición cambia
las fuentes exigibles, no el método.
"""

from __future__ import annotations

from typing import Any

# Competiciones con análisis táctico publicado abundante (prensa especializada, datos avanzados,
# ruedas de prensa extensas). El resto se trata como liga media: menos fuentes, más peso de la ficha.
ELITE_COMPETITION_TOKENS = (
    "premier league", "la liga", "laliga", "serie a", "bundesliga", "ligue 1", "champions league",
    "europa league", "conference league", "eredivisie", "primeira liga", "liga portugal",
)
TIER_ELITE = "ELITE"
TIER_MEDIA = "MEDIA"


def competition_tier(competition: Any) -> str:
    name = str(competition or "").lower()
    # API-Football llama "Serie A" también a la brasileña: queda como élite, y tiene cobertura táctica
    # suficiente. Ligas como "Primera División" (Argentina, Perú...) quedan como media.
    if any(tok in name for tok in ELITE_COMPETITION_TOKENS) and "women" not in name and "u19" not in name:
        return TIER_ELITE
    return TIER_MEDIA


def _tier_sources(tier: str) -> str:
    if tier == TIER_ELITE:
        return ("Competición con análisis táctico publicado abundante: exige al menos un análisis táctico "
                "especializado o de datos por equipo (medios de análisis, columnistas tácticos, The Athletic, "
                "prensa deportiva nacional de referencia, mapas de calor o redes de pases publicadas) además de las "
                "ruedas de prensa. Contrasta dos fuentes distintas para cada rasgo estructural; un rasgo con una sola "
                "fuente va como PROBABLE.")
    return ("Liga con poco análisis táctico publicado: apóyate en prensa local y regional, declaraciones del "
            "entrenador y de jugadores, crónicas de los últimos partidos, resúmenes en vídeo descritos por medios "
            "y la ficha del partido adjunta (sistemas, minutos de goles, guiones, posesión, tiros). Cuando un rasgo "
            "salga de tu lectura de esos datos y no de una fuente, márcalo INFERIDO y di de qué datos sale. Es "
            "mejor un rasgo INFERIDO bien razonado que un hueco, pero nunca lo presentes como confirmado.")


def research_scouting_lines(home: str, away: str, competition: Any) -> list[str]:
    """Sección de scouting táctico por equipo para el encargo de research."""
    tier = competition_tier(competition)
    return [
        "## Scouting táctico por equipo (obligatorio, aparte del tope de hallazgos)", "",
        f"Analiza **{home}** y **{away}** como lo haría el analista de un cuerpo técnico preparando este partido, "
        "no como un resumen de noticias. Para cada equipo, con el entrenador actual y sus últimos 3–5 partidos:",
        "1. **Dibujo y estructura real.** El sistema de inicio y en qué se transforma con balón (p. ej. 4-2-3-1 → "
        "3-2-5: quién queda atrás, quién forma la base, quiénes son los cinco de arriba) y sin balón (bloque, "
        "altura, 4-4-2/5-4-1...).",
        "2. **Salida de balón.** ¿Participa el portero? ¿Los centrales conducen o la entregan? ¿Baja un pivote "
        "entre centrales? ¿Quién recibe entre líneas? ¿Juegan largo cuando les presionan?",
        "3. **Ataque organizado.** Por dónde progresan, qué sobrecargas buscan (por dentro, por fuera), roles "
        "especiales (falso 9, lateral que se mete por dentro, extremo a pierna cambiada, mediapunta que llega) y "
        "qué dilema plantean a la defensa rival.",
        "4. **Sin balón.** Altura y disparadores de la presión, si dejan una banda trampa, cómo repliegan, distancia "
        "entre líneas, quién sale a presionar y quién cubre.",
        "5. **Transiciones.** Tras pérdida: contrapresión o repliegue. Tras robo: quién conduce, quién corre, hacia "
        "qué espalda. Qué espacio dejan cuando atacan con mucha gente.",
        "6. **Balón parado.** Goles marcados y encajados a balón parado recientes, lanzadores, rematadores y si "
        "defienden en zona o al hombre.",
        "7. **Grietas explotables.** Las 2–3 debilidades concretas que un rival bien preparado atacaría (p. ej. "
        "\"cambio de orientación rápido tras su presión cargada a un lado\", \"espalda del lateral derecho cuando sube\").",
        "8. **Decisiones recientes del entrenador.** Cambios de once, de sistema o de pareja de medios en los "
        "últimos partidos, cómo salieron y si parecen preparar este partido. Declaraciones de la previa sobre el plan.",
        "9. **XI probable con rol**, no solo nombres: quién hace qué con y sin balón, la alternativa más probable y "
        "qué cambiaría si entra.",
        "",
        "Después, **el cruce**: dónde choca la fortaleza de uno con la grieta del otro, qué duelos individuales "
        "deciden (lateral contra extremo, central contra delantero que baja, zona 14) y qué guion es más probable "
        "(quién tendrá la pelota, quién correrá, qué pasa si hay gol temprano).",
        "",
        "## Factor humano y magnitud del partido (obligatorio)", "",
        "Un analista profesional no se queda en la pizarra. Para este partido reúne, con fuente y fecha:",
        "a) **Estado anímico y motivación:** racha y cómo llegan (confianza, crisis, presión de la afición o la "
        "prensa), la magnitud del partido (final, eliminatoria, derbi, clásico, partido decisivo por el título, la "
        "permanencia o la clasificación), revancha o cuentas pendientes (una final o eliminatoria perdida contra "
        "ese rival o esa selección, un traspaso polémico, declaraciones cruzadas), lesiones o sanciones "
        "recientes que cambian el ánimo. Distingue el hecho documentado de tu lectura: lo segundo va INFERIDO.",
        "b) **Choques previos entre estos equipos y estos jugadores:** últimos 3–5 duelos directos (marcador, "
        "tarjetas, faltas, expulsiones, incidentes, quién dominó y por qué), con el árbitro y los protagonistas "
        "si se repiten. Si el último cruce fue tenso, dilo y cita el partido.",
        "c) **Perfil individual de los jugadores clave:** estilo de juego y de contacto (quién va fuerte al "
        "duelo, quién recupera con falta, quién provoca faltas, quién se calienta o protesta), historial "
        "disciplinario (tarjetas recientes, ciclo de amonestaciones, suspensión en el aire), y cómo el estilo "
        "del rival lo expone (p. ej. un rival que juega el balón en espacios reducidos y obliga al interior que "
        "presiona a cometer faltas; un lateral que defiende en inferioridad contra un extremo que desborda).",
        "d) **Árbitro y ambiente:** quién pita, su tendencia con las faltas y las tarjetas en partidos de esta "
        "magnitud, estadio y público, clima.",
        "e) **Duelos de banda:** para cada lateral titular probable, el extremo que le atacará (también un 9 que "
        "cae a banda), si el lateral es titular habitual o un heredero/reconvertido, y lo que dicen las previas de "
        "ese duelo (regateador que provoca faltas, lateral que llega con amarilla o sufre en el uno contra uno).",
        "Esto va en su propio apartado del informe, aparte del scouting táctico; no lo mezcles con los números.",
        _tier_sources(tier),
        "Cada rasgo con su etiqueta (CONFIRMADO_OFICIAL, PUBLICADO_PREPARTIDO, PROBABLE, INFERIDO, NO_VERIFICADO) y su "
        "fuente enlazada con fecha. No inventes estadísticas: si das un número, di de dónde sale.",
        "",
    ]


def closing_method_lines(home: str, away: str, competition: Any) -> list[str]:
    """Método táctico obligatorio del cierre (sección 3 del resultado)."""
    tier = competition_tier(competition)
    depth = ("Competición de élite: hay material de sobra; el análisis debe llegar al nivel de roles, "
             "emparejamientos y disparadores, contrastando el scouting del research con la ficha."
             if tier == TIER_ELITE else
             "Liga media: el research tendrá menos análisis publicado. Construye la estructura de cada equipo "
             "con la ficha (sistema por partido, posesión, tiros, minutos de goles, guiones, rivales parecidos) y "
             "márcalo como inferido cuando no venga de una fuente. La profundidad exigida es la misma.")
    return [
        "**Método táctico (obligatorio, decisión del usuario 2026-12-08).** Antes de mirar ningún número, escribe "
        f"el plan de partido de {home} – {away} como el analista de un cuerpo técnico. En la sección 3 del resultado:",
        "1. **Qué ha cambiado y por qué:** la decisión reciente de cada entrenador (once, sistema, pareja de medios, "
        "rotación) y si parece preparar este partido. Cita los partidos de la ficha donde se probó y cómo salió.",
        "2. **Estructura real de cada equipo:** dibujo de inicio, forma con balón (quién queda atrás, la base, los "
        "de arriba) y sin balón (bloque, presión, repliegue). No te quedes en el 4-2-3-1 nominal.",
        "3. **El cruce zona por zona:** salida de uno contra presión del otro, sobrecargas contra bandas, zona 14, "
        "espaldas de los laterales que suben, balón parado en las dos áreas. Nombra los duelos que deciden "
        "(jugador contra jugador, con titulares probables reales).",
        "   - **Duelos de banda (obligatorio, 2026-12-09):** para cada lateral, quién le ataca hoy de verdad y con "
        "qué perfil (regates intentados y faltas recibidas por 90' del atacante; faltas cometidas, veces regateado "
        "y minutos en el puesto del defensor). Usa la tabla «Duelos de banda» del encargo cuando haya XI. No te "
        "fíes del `grid`: un extremo de oficio puesto de 9 sin un 9 natural suele caer a banda (Diao contra "
        "Ruibal, Betis–Como 2026-12-09), y un heredero o un extremo reconvertido en lateral sufre en el uno contra "
        "uno. Un duelo así apoya las faltas o la tarjeta del defensor y puede ser tu `pick_secundario`.",
        "4. **Claves de cada entrenador:** 3–5 claves concretas que cada uno necesita para ganar y si tiene los "
        "perfiles para ejecutarlas (p. ej. medios que corren y cierran frente a medios de control).",
        "5. **Guiones:** quién tendrá la pelota y quién correrá; qué pasa con 0-0 al descanso, con gol temprano de "
        "cada lado y con los cambios del 60' (quién entra, qué cambia). Local o visitante, necesidad y cansancio "
        "dentro del guion, no aparte.",
        "6. **De la lectura al mercado:** qué mercados apoya o desmonta ese plan (goles, por mitades, córners, "
        "tarjetas, resultado, props) y por qué. De aquí salen el candidato, los pivotes y el pick de respaldo; si "
        "tu lectura contradice al candidato, dilo.",
        "   - **De la idea al mercado (decisión del usuario, 2026-12-10; Getafe–Escaldes: tarjeta de Pochettino "
        "elegida con un árbitro que pita mucho y amonesta poco).** Por cada idea que salga del plan (un duelo, el "
        "árbitro, un guion), enumera **todos** los mercados del catálogo que la expresan y elige el que mejor "
        "encaje con el resto de la lectura. Una idea de contacto (lateral contra un 9 físico, equipo en bloque bajo "
        "que defiende en asedio) tiene varias salidas: faltas cometidas del jugador, faltas del equipo, tarjeta del "
        "jugador, tarjetas del equipo, «Más tarjetas», total de tarjetas, y también el lado contrario. Pásalas por "
        "el árbitro: si pita mucho y amonesta poco, la idea va a **faltas** o a **Menos** en tarjetas, no a la "
        "tarjeta del jugador; si amonesta mucho, al revés. Si el mercado ideal no se ofrece (Yo Sports no abre "
        "faltas en muchas competiciones medianas), dilo («faltas de X: no se ofrecen») y baja al siguiente que "
        "exprese la misma idea (tarjetas de su equipo, total de tarjetas, «Más tarjetas»). Un factor que tú mismo "
        "marcas «en contra» de un pick debe hacerte cambiar de mercado o explicar por qué la idea lo supera; no lo "
        "dejes como una nota.",
        "   - **Inferencia, no solo datos:** lo que los datos no dicen (estilo del jugador, tipo de duelo, cómo "
        "pita el árbitro este tipo de partido, a qué juega un equipo que solo necesita empatar) se razona y se "
        "escribe marcado INFERIDO. Cada inferencia termina en el mercado que la expresa o en un veto, nunca en el "
        "aire.",
        "7. **Factor humano y magnitud del partido:** no te guíes solo por los números. Valora el estado anímico "
        "(racha, presión, importancia del partido: final, eliminatoria, derbi), la revancha o las cuentas "
        "pendientes, los choques previos entre estos equipos y jugadores (tarjetas, faltas, tensión), el perfil de "
        "contacto de cada jugador clave frente al estilo del rival y el árbitro. Un estilo que choca con el del "
        "rival (el que va fuerte al duelo contra el equipo que juega en espacios reducidos) puede apoyar un prop "
        "de faltas o tarjetas que el motor no ve.",
        "   - Un factor documentado (choque previo, sanción, ciclo de tarjetas, declaración) cuenta como cualquier "
        "otro `context_factor`, con `en_precio` honesto.",
        "   - Una lectura anímica sin fuente (\"tiene una deuda\", \"llega con ganas de revancha\") **sí se "
        "razona y se escribe**, marcada INFERIDO: pesa poco (hasta ±2 pp), nunca es la única base de un `PICK_LLM` "
        "y puede inclinar un veto, un `pick_secundario` o el pick de respaldo. Decir que no hay factor humano "
        "relevante también es una conclusión; razónala en una línea.",
        depth,
        "Cada afirmación con su apoyo: fila de la ficha, rasgo del scouting del research con su etiqueta o dato del "
        "brief. Un rasgo sin apoyo no cuenta como argumento.",
    ]
