# Prompt para la consola (`bet-console`) · botones de clasificación de competiciones (2026-12-11)

Copia desde aquí hacia abajo y pégalo en la sesión de `bet-console`.

---

El motor (`bet-tactical-engine`) acepta ya cinco niveles en `registry-add`. Hoy la pantalla de competiciones en REVIEW solo ofrece tres (1ª, 2ª, copa). Añade dos botones y un paso de confirmación. No cambies nada más.

## 1. Botones por competición en REVIEW
En la tarjeta de cada competición pendiente (la lista viene en `review_competitions` del aviso `REVIEW_COMPETITIONS_PENDING:filter`) muestra cinco botones:

| Botón (texto) | `--tier` que se envía | Qué hace |
|---|---|---|
| 1ª división | `1` | Liga nacional de nivel 1 (ya existe) |
| 2ª división | `2` | Liga nacional de nivel 2 (ya existe) |
| Copa | `cup` | Copa nacional absoluta (ya existe) |
| **Amistoso** | `amistoso` | **Nuevo.** Amistoso de clubes: se admite y se ve aparte en la ficha |
| **Descartar** | `descartar` | **Nuevo.** No es una competición que se quiera: se excluye en esta temporada y en todas las futuras |

Cada botón ejecuta:

```bash
python3 prematch_steps.py registry-add --league-id <league_id> --tier <tier> --evidence "<texto>"
```

- `<league_id>`, país y nombre salen de la tarjeta; no los escribas a mano.
- `--evidence` es obligatorio. Usa un texto por defecto que puedas editar, por ejemplo `Clasificada desde consola: <país> · <liga>` (o `Descartada desde consola: …` para descartar).
- Tras un botón de clasificación, la tarjeta desaparece si el comando sale bien. Si sale con error, muestra su salida tal cual (`ALREADY_IN_REGISTRY:<id>`, `LEAGUE_ID_NOT_IN_REVIEW:<id>`, etc.).
- Cuando no queden competiciones en REVIEW, muestra el botón «Reanudar la corrida» (`phase1-run --eval-dir <corrida> --resume --confirm-external`), como ya hace el flujo.

## 2. Confirmación para «Descartar»
- Antes de ejecutar, abre un diálogo: «Se excluirá **<liga>** (<país>) en todas las temporadas, también las futuras. Deja de aparecer en REVIEW y no se busca en Bwin. ¿Descartar?».
- Dos botones: «Descartar» (ejecuta `--tier descartar`) y «Cancelar».
- Es irreversible desde la consola: para revertir hay que editar `config/competition_registry.json` a mano. Dilo en el diálogo.

## 3. Texto de ayuda
- Añade una línea bajo los botones: «Amistoso = se admite, aparte. Descartar = no se quiere nunca más».

## 4. Lo que no debes hacer
- No cambies el orden de los niveles existentes ni el formato de `--evidence`.
- No llames a `registry-add` en bucle ni lo ejecutes sin el clic del usuario.
- No edites `config/competition_registry.json` directamente: lo escribe `registry-add`.

## 5. Verificación
- Clasifica una competición de prueba con `Descartar` (o una que ya sepas) y comprueba que:
  1. aparece una línea nueva en `config/competition_registry.json` con `"type": "DISCARDED"` y `"season": null`;
  2. en la siguiente corrida de `phase1-run` esa competición no sale en REVIEW.
- Si la consola no tiene todavía el botón, deja el texto de ayuda visible y avisa; no uses otro comando.
