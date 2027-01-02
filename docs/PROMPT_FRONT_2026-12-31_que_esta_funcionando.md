# Consola: qué está funcionando (2026-12-31)

Contrato pedido por el usuario el 2026-12-31. Solo lectura. El motor ya da todos los datos: no hay que tocarlo. La
consola no calcula aciertos, saldos ni veredictos.

Va en la pestaña **Carril y estadísticas** (`web/src/Carril.tsx`), debajo de lo que ya hay, salvo el punto 1.
Esa pestaña ya muestra acierto, saldo, CLV, casa y nivel: **no se repiten**.

## 1. Ampliar «Mayor puntuación de cada lote» (`web/src/MayorPuntuacion.tsx`)

Los datos ya llegan en `picks-list` → `primeros_de_lote.reglas_en_papel` (puede faltar en motores antiguos: no se pinta).
Desplegable cerrado por defecto, título **«Reglas en prueba (no cambian ningún pick)»**, con tres comparaciones:

| Clave | Título | Grupo A | Grupo B |
|---|---|---|---|
| `cuota` | Cuotas muy bajas | `hasta_1.35`: 1,35 o menos | `mas_de_1.35`: más de 1,35 |
| `contexto` | Contexto a favor | `a_favor`: el analista sumó puntos | `sin_contexto_a_favor`: no sumó |
| `orden` | Otra forma de ordenar | `actual`: orden actual | `ev_prudente`: orden prudente |

Cada grupo: `{"liquidados": 0, "aciertos": 0, "acierto": null, "exige_la_cuota": null, "unidades": 0}`.

- `estado = SIN_DATOS_SUFICIENTES`: «En prueba: {liquidados} y {liquidados} de {minimo_por_grupo} por grupo».
- `estado = LISTO_PARA_REVISAR`: «Ya se puede revisar». Nunca «funciona» ni «gana».
- Solo cuenta lotes desde `desde_utc` (1 de enero de 2027): hasta entonces todo sale a 0 y es correcto. Con los dos
  grupos a 0: «Empieza a contar el 1 de enero».

## 2. Endpoint nuevo en `server`

`GET /stats/informes` lanza en paralelo, con el `run` de `bets.ts` (`execFile`, sin shell):

- `tools/ledger_cli.py pivots-report --format json`
- `tools/ledger_cli.py analysts-report --format json`

Cada uno tarda menos de 1 s. Devuelve **solo** estos campos:

```json
{
  "pick_principal": {
    "by_family": {"GOALS_FT": {"n": 26, "wins": 19, "profit": 0.93}},
    "veto_relation": {},
    "pinnacle": {"por_estado": {"SIN_VALOR": {"registered": 0, "settled": 0, "hit_rate": null,
                 "implied_by_odds": null, "profit_units_flat": 0, "gate": "ACUMULANDO (0/30 liquidados)"}}}
  },
  "analistas": {
    "nombres": {"claude_code": "Claude Code"},
    "pick_principal": {"claude_code": {"n": 54, "liquidados": 54, "acierto": 0.7963, "exigido": 0.7093,
                       "saldo_u": 7.14, "muestra_suficiente": true}}
  }
}
```

- `pick_principal` sale de `RESPALDO` en `pivots-report`; `analistas.nombres` de `analistas` y
  `analistas.pick_principal` de `picks[<analista>].RESPALDO` en `analysts-report` (sin `RESPALDO`, se omite).
- **No reenviar el JSON entero:** `lagunas` lleva rutas locales. Tampoco se envía ni se pinta `lider_respaldo`: nombra
  un líder solo por tamaño de muestra, comparando fechas distintas.
- Si un comando falla, su bloque va a `null` y el otro se muestra igual.

## 3. Bloque «Por tipo de mercado»

`by_family`, de más a menos `n`. Solo filas con `n` >= 10; las demás se resumen en una línea:
«Otros {x} tipos de mercado con menos de 10 picks: todavía no dicen nada».
Cada fila: nombre, `wins`/`n` y saldo en unidades. Sin verde ni rojo: aquí el motor no da lo que exige la cuota.
Nombres en español; sin traducción conocida, la clave tal cual.

## 4. Bloque «Pruebas en marcha»

`veto_relation` y `pinnacle.por_estado`, con acierto (`hit_rate`), exigido (`implied_by_odds`) y «{settled} de 30».

| Clave | Texto |
|---|---|
| `MISMO_SENTIDO` | El pick depende de lo mismo que el analista descartó |
| `SENTIDO_CONTRARIO` | El pick va al revés de lo que descartó |
| `SIN_RELACION` | El pick no tiene que ver con lo descartado |
| `SIN_VETO` | El analista no descartó nada |

- `veto_relation` vacío: «Empieza a contar con los próximos cierres». Hoy está vacío y es correcto.
- Pinnacle usa los textos de `PROMPT_FRONT_2026-12-29_marca_pinnacle.md`, sin el porcentaje.

## 5. Bloque «Quién analiza mejor»

Una fila por analista: nombre, aciertos sobre liquidados, acierto, exigido y saldo. `no_declarado` va al final como
«Sin firmar». Frase fija arriba:

> Cada analista ha trabajado en fechas y partidos distintos. Sirve para seguirlo, no para elegir ganador.

- `muestra_suficiente = false`: fila en gris con «{liquidados} de 30: todavía no dice nada».
- No se ordena por acierto ni se destaca a nadie: orden por `liquidados`.

## Reglas para todo

- Verde y rojo solo si el grupo tiene 30 o más liquidados **y** el motor da lo exigido; en «Quién analiza mejor», nunca.
- Porcentajes sin decimales, unidades con dos y coma decimal, con los ayudantes de `Carril.tsx`.
- Sin dependencias nuevas, sin botones que escriban, y nada de esto va a la web pública.

## Fuera de este contrato

Liquidar a mano (`pivots-pending`, `settle-pivot`): escribe en el ledger y va en un contrato aparte.

## Cómo comprobarlo

1. `npm test`, `npm run typecheck` y `npm run build` en `bet-console`. Test del endpoint: no salen `lagunas`,
   `lider_respaldo` ni rutas, y un comando que falla no tumba el otro.
2. En «Carril y estadísticas» los números coinciden con los de los dos comandos en la terminal.
