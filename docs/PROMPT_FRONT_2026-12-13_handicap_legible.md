# Prompt para la consola (`bet-console`) · Hándicaps legibles («Estrela +3», no «Estrela 3»)

Copia desde aquí hacia abajo y pégalo en la sesión de `bet-console`.

---

La casa escribe los hándicaps de forma confusa y la pantalla los copia tal cual. Ejemplo (Porto–Estrela): mercado «Hándicap 1X2 (-3)», selección «CF Estrela 3». El `-3` del **título** es el hándicap del **local**; el «3» de la selección visitante es **+3 sin signo**. Quien lee «-3 … Estrela 3» cree que apuesta a que el Estrela gana por 3. No es un error de datos: el catálogo ya guarda `direction` (`home`/`away`) y `line` con signo (`+3`, `+3.5`, `-2`…) y claves como `eh_m3_away` o `ah_away_p3_5`. Falta mostrarlo bien.

## Qué significa cada mercado (para redactar los textos)
- **Hándicap 1-2 (-3,5)** (familia `HANDICAP_1_2`, dos opciones): «Madrid −3,5» gana si gana por 4 o más; «Osasuna +3,5» gana en todo lo demás.
- **Hándicap 1X2 (-3)** (familia `EUROPEAN_HANDICAP_1X2`, tres opciones): «Porto −3» gana si gana por 4 o más; **«Empate de hándicap»** si gana por exactamente 3; «Estrela +3» gana en todo lo demás (Porto gana por 2 o menos, empate o gana el Estrela). Misma lógica en 1.ª parte (`EUROPEAN_HANDICAP_1X2_H1`) y en córners (`CORNERS_HANDICAP_3W`, `hs_c_eh_*`).

## Backend (una función, sin tocar el motor)
Añade en el JSON de `picks-list --json` (y donde la consola lea el catálogo) un campo **`seleccion_legible`** por selección de familias de hándicap, construido con `direction`, `line` y `target_entity`:
- `HANDICAP_1_2` y `EUROPEAN_HANDICAP_1X2*` con `direction` y `line`: «`<equipo> <línea con signo>`», por ejemplo «CF Estrela +3», «Osasuna +3,5», «FC Porto −3».
- Añade **`regla_legible`** con una frase corta: «Gana si el Porto gana por 2 o menos, empata o pierde» / «Gana si el Madrid gana por 4 o más» / «Empate de hándicap: el Porto gana por exactamente 3».
- Si falta `direction` o `line` (ej. `eh_m4` con `canonical_key = null`, hándicap de córners `-5`), **no inventes**: deja `seleccion_legible = null` y que la pantalla muestre el literal de la casa. Por ahora el `-4` y los de córners sin clave salen así.
- Pon tests con: Estrela (3) en 1X2 −3, Osasuna (3,5) en 1-2 −3,5, selección del local, y una selección sin clave.

## Pantalla
1. En cada pick/pivote/respaldo/secundario de familia hándicap, muestra **`seleccion_legible`** como título de la selección y `regla_legible` en gris debajo. El literal original de la casa queda en el tooltip («como lo escribe YoSports: …»).
2. En el mercado completo (lista de opciones), agrupa las tres patas del 1X2 de hándicap bajo un título como «Porto −3 / Empate / Estrela +3».
3. Si `seleccion_legible` es `null`, muestra el literal tal cual con una insignia gris «hándicap sin traducir». No lo calcules en el front.

## Criterio de hecho
- Porto–Estrela: el pivote se lee «CF Estrela +3» con «Gana si el Porto gana por 2 o menos, empata o pierde», no «CF Estrela 3».
- Real Madrid–Osasuna: «Osasuna +3,5» con «Gana si el Madrid gana por 3 o menos, empata o pierde».
- Ningún cálculo de líneas ni de signos en el front: solo pinta `seleccion_legible` y `regla_legible`.
