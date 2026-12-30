# Consola: marca de Pinnacle en el pick principal (2026-12-29)

Aprobado por el usuario el 2026-12-29. Solo se pinta lo que manda el motor: la consola no calcula nada.

`picks-list --json` añade `pinnacle` en `matches[].pick_jugable` y en los picks `RESPALDO` / `RESPALDO_PAPEL` de
`matches[].picks` (`null` en el resto de tipos y en los picks anteriores):

```json
"pinnacle": {"estado": "SIN_VALOR", "marca": false, "ventaja_pct": -2.59, "cuota_justa": 1.46,
             "p_justa": 0.686, "capturada_utc": "2026-12-29T14:00:00+00:00"}
```

| `estado` | Texto | Aspecto |
|---|---|---|
| `CON_VALOR` | Pinnacle también lo ve con valor (+2,4 %) | marca destacada |
| `SIN_VALOR` | Sin valor según Pinnacle (−2,6 %) | texto discreto |
| `SIN_CAPTURA` | Sin datos de Pinnacle | gris |
| `MERCADO_NO_COMPARABLE` | Pinnacle no se puede comparar en este mercado | gris |
| `null` | nada | — |

- Los dos estados en gris no son una opinión en contra; en ellos los números son `null`.
- Usa `estado`, no `ventaja_pct`, para decidir el texto: `ventaja_pct` va con dos decimales y redondear 1,96 a 2,0
  no la convierte en valor.
- No cambia el pick, las unidades ni el orden de la lista.
