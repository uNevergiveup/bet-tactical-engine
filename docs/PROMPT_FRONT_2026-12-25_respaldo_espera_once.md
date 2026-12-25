# Contrato para la consola: respaldo que espera el once (2026-12-25)

El motor ya devuelve todo lo que sigue. Los campos son nuevos y ninguno cambia de nombre: la consola actual sigue funcionando, pero hoy mostraría «Sin pick jugable.» sin explicar el motivo.

## La regla

Si dos medios se contradicen sobre un jugador clave para el respaldo, el pick va **en papel**. Pasa a jugable solo si un análisis nuevo lo mantiene con las dos alineaciones oficiales, como tarde 5 minutos antes del inicio. Que salga el once no basta: hay que volver a pasar por la IA. El resto de respaldos no cambia y se puede jugar sin alineaciones.

## 1. `picks-list --json` → cada partido

`sin_pick_jugable_motivo`, valores nuevos:

| Valor | Cuándo | Texto propuesto |
|---|---|---|
| `RESPALDO_ESPERA_ONCE` | Aún hay tiempo | «En papel: la prensa se contradice sobre {jugadores}. Trae las alineaciones y vuelve a analizarlo antes de las {hora}.» |
| `RESPALDO_PAPEL_SIN_ONCE` | Ya pasó el límite | «Se quedó en papel: no se revisó con las alineaciones oficiales. No cuenta en el historial jugado.» |

## 2. `picks-list --json` → cada pick

| Campo | Valor |
|---|---|
| `tipo` | `RESPALDO_PAPEL` mientras espera. `tipo_label`: «Respaldo en papel (espera el once)» |
| `espera_once` | `true` si está en papel por esta regla. Distingue este caso del respaldo en papel de lote grande |
| `once_limite_utc` | Hora límite para revisarlo. `null` si el pick nunca tuvo que esperar |
| `once_confirmado_utc` | Cuándo se mantuvo sin repetir el pick, con `respaldo_ratificado`. `null` en el resto |
| `once` | Lo que declaró el análisis, o `null` en los picks anteriores a la regla |

`once` contiene `prensa_contradictoria` (lista de `{jugador, fuentes, efecto}`), `senales` (`VETO_POR_XI`, `COPA_ROTACION`, `AUSENCIA_SUPUESTA`, `CAMBIO_DE_DIBUJO`) y, a veces, `sin_declarar: true` (la IA no rellenó el dato) o `heredada: true` (la contradicción viene de un análisis anterior).

Con `sin_declarar: true` el pick **sí es jugable**. Mostrar un aviso: «El análisis no dice si la prensa se contradice sobre algún jugador».

Las `senales` no frenan nada. Mostrarlas, si acaso, en el detalle.

## 3. Pantalla

En la tarjeta del pick jugable, con `RESPALDO_ESPERA_ONCE`: jugadores en disputa con sus fuentes, hora límite y el botón que ya lanza el refresh del partido. Después, el paso normal de pegar la respuesta de la IA. No hace falta ningún endpoint nuevo.

El refresh usa la llamada de alineaciones que ya existe. API-Football casi nunca las tiene más de 30 minutos antes del inicio.

## 4. Mensajes de `llm-import` / `check-cierre-decision`

- `RESPALDO EN PAPEL, ESPERA EL ONCE: …`
- `RESPALDO REVISADO CON EL ONCE: …`
- `AVISO el respaldo no declara `once`: …`
- `AVISO factores apoyados en un rumor o en un jugador en disputa …`

## 5. Web pública

Sin cambios. Un respaldo en papel no se publica.
