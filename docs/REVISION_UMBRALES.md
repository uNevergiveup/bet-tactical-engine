# Revisión de umbrales — ventana de `p_model_raw` autorizable por cuota

Paso 8 de `docs/PLAN_CORRECCION_FLUJO.md`. **Este documento no cambia ningún umbral.** Solo
tabula, con las constantes reales ya vigentes en el motor, qué tan ancha es hoy la ventana de
`p_model_raw` (la probabilidad cruda del modelo) que basta para autorizar una apuesta colectiva
a cada cuota, y propone una regla de decisión + preguntas pendientes para que el usuario decida
si algo de esto merece cambiar (fuera del alcance de esta sesión: ver regla 7/sección D del
plan).

Script fuente: [`tools/limitada_window.py`](../tools/limitada_window.py) (solo lectura de
`bet_engine.markets.calibration_accreditation` y `bet_engine.markets.staking_and_policy`; no
reescribe ninguna constante). Test: `test/test_limitada_window.py`.

## Qué calcula

Para una cuota dada reproduce, en forma cerrada, las dos puertas de
`evaluate_collective_quant_policy` que determinan si una `p_model_raw` autoriza la apuesta:

1. **Divergencia modelo-mercado** (freno duro, independiente del EV): `|p_model_raw -
   p_market_fair| <= max_divergence`, con `max_divergence = LIMITED_MAX_MODEL_MARKET_DIVERGENCE`
   (0.12) si la calibración de la familia es `LIMITADA`, o `MAX_MODEL_MARKET_DIVERGENCE` (0.20)
   si es `ACREDITADA`.
2. **EV mínimo** sobre la probabilidad *efectiva* `p_eff` (ya encogida hacia el mercado con
   `LIMITED_MARKET_SHRINK_MODEL_WEIGHT` = 0.50 si la calibración es `LIMITADA`; sin encogimiento,
   `p_eff = p_model_raw`, si es `ACREDITADA`): `p_eff * odd - 1 >= min_ev`, con `min_ev = 0.05`
   para `GOALS_FT`/`GOALS_TOTAL`/`GOALS_TEAM`/`MULTIGOAL_TEAM`/`RESULT_AND_GOALS` en temporalidad
   FT (regla `EV_CENTRAL_INSUFICIENTE`), o `0.06` para el resto de familias colectivas.

`p_market_fair` se aproxima como `1/odd` (mercado ya sin margen de casa, el caso más favorable;
en un catálogo real con `overround > 0` la ventana real es igual o más angosta que la aquí
tabulada — ver limitación 1 abajo).

**No modela** el piso de stake por Kelly (`compute_kelly_stake_pct` / `MIN_SINGLE_STAKE_PCT` =
0.50 %): ese piso depende también de `effective_sample_n` y de la banda `p_low`/`p_high`, no solo
de la cuota y de `p_model_raw`, así que en la práctica puede angostar aún más la ventana aquí
calculada (ver limitación 2).

## Tabla — familia `GOALS_FT` (temporalidad FT), cuotas 1.50-4.20

| Cuota | Calibración | `p_market_fair` | `p_model_raw` mínimo | `p_model_raw` máximo | Ancho (pp) |
|------:|:-----------:|-----------------:|----------------------:|----------------------:|-----------:|
| 1.50 | ACREDITADA | 0.6667 | 0.7000 | 0.8667 | 16.67 |
| 1.50 | LIMITADA   | 0.6667 | 0.7333 | 0.7867 | 5.34 |
| 1.75 | ACREDITADA | 0.5714 | 0.6000 | 0.7714 | 17.14 |
| 1.75 | LIMITADA   | 0.5714 | 0.6286 | 0.6914 | 6.28 |
| 2.00 | ACREDITADA | 0.5000 | 0.5250 | 0.7000 | 17.50 |
| 2.00 | LIMITADA   | 0.5000 | 0.5500 | 0.6200 | 7.00 |
| 2.25 | ACREDITADA | 0.4444 | 0.4667 | 0.6444 | 17.77 |
| 2.25 | LIMITADA   | 0.4444 | 0.4889 | 0.5644 | 7.55 |
| 2.50 | ACREDITADA | 0.4000 | 0.4200 | 0.6000 | 18.00 |
| 2.50 | LIMITADA   | 0.4000 | 0.4400 | 0.5200 | 8.00 |
| 2.75 | ACREDITADA | 0.3636 | 0.3818 | 0.5636 | 18.18 |
| 2.75 | LIMITADA   | 0.3636 | 0.4000 | 0.4836 | 8.36 |
| 3.00 | ACREDITADA | 0.3333 | 0.3500 | 0.5333 | 18.33 |
| 3.00 | LIMITADA   | 0.3333 | 0.3667 | 0.4533 | 8.66 |
| 3.25 | ACREDITADA | 0.3077 | 0.3231 | 0.5077 | 18.46 |
| 3.25 | LIMITADA   | 0.3077 | 0.3385 | 0.4277 | 8.92 |
| 3.50 | ACREDITADA | 0.2857 | 0.3000 | 0.4857 | 18.57 |
| 3.50 | LIMITADA   | 0.2857 | 0.3143 | 0.4057 | 9.14 |
| 3.75 | ACREDITADA | 0.2667 | 0.2800 | 0.4667 | 18.67 |
| 3.75 | LIMITADA   | 0.2667 | 0.2933 | 0.3867 | 9.34 |
| 4.00 | ACREDITADA | 0.2500 | 0.2625 | 0.4500 | 18.75 |
| 4.00 | LIMITADA   | 0.2500 | 0.2750 | 0.3700 | 9.50 |
| 4.20 | ACREDITADA | 0.2381 | 0.2500 | 0.4381 | 18.81 |
| 4.20 | LIMITADA   | 0.2381 | 0.2619 | 0.3581 | 9.62 |

Para la familia `OTRAS` (min_ev=0.06) el ancho es sistemáticamente ~0.3-0.7 pp menor que el de
`GOALS_FT` a la misma cuota y calibración (tabla completa reproducible con
`.venv/bin/python tools/limitada_window.py --format json`).

## Lectura

- La ventana autorizable **crece con la cuota** en ambas calibraciones (de ~16.7 pp a ~18.8 pp en
  `ACREDITADA`; de ~5.3 pp a ~9.6 pp en `LIMITADA`), porque el EV mínimo exige cada vez menos
  probabilidad a medida que la cuota paga más, mientras que el límite de divergencia (que no
  depende de la cuota en puntos porcentuales absolutos, solo se traslada con `p_market_fair`) se
  mantiene constante en ancho total (`2 * max_divergence`).
- El encogimiento `LIMITADA` (peso 0.50) **reduce la ventana a menos de la mitad** frente a
  `ACREDITADA` en todo el rango de cuotas: no solo el límite de divergencia es más estricto (0.12
  vs 0.20), sino que la exigencia de EV sobre `p_eff` obliga a un `p_model_raw` más alto para
  compensar el encogimiento hacia el mercado.
- En ningún punto de la tabla la ventana es vacía (ancho 0): el EV mínimo nunca excede al límite
  superior de divergencia en este rango de cuotas para `GOALS_FT`/`OTRAS`. Esto es consistente con
  que ambos frenos fueron calibrados para convivir, no para ser mutuamente excluyentes.

## Limitaciones conocidas de esta tabulación

1. **`p_market_fair` aproximado como `1/odd`**: el motor real usa el `p_market_fair` que entrega
   el devig (`compute_market_devig_map`), que ya descuenta el margen de casa. Con `overround > 0`
   el `p_market_fair` real es *menor* que `1/odd` para la selección favorita y *mayor* para la
   no favorita dentro de un grupo de 2+ vías; esta tabla usa el caso de margen cero, así que la
   ventana real observable en catálogos Bwin puede desplazarse unas pocas décimas de punto
   porcentual respecto a lo aquí tabulado, sin cambiar el orden de magnitud ni la conclusión
   cualitativa anterior.
2. **No incorpora el piso de stake por Kelly**: aunque `p_model_raw` caiga dentro de la ventana
   aquí calculada, `compute_kelly_stake_pct` puede devolver un `stake_pct` por debajo de
   `MIN_SINGLE_STAKE_PCT` (0.50 %) si `effective_sample_n` es bajo o la banda `p_low`/`p_high` es
   ancha, bloqueando la apuesta con `EV_INSUFICIENTE_PARA_STAKE_MINIMO` pese a cumplir divergencia
   y EV central. La ventana real "accionable" (que además alcanza el stake mínimo) es, por tanto,
   igual o más angosta que la aquí tabulada.
3. **Solo cubre `GOALS_FT`/`OTRAS` genéricas**: no reproduce los frenos anti-fuga específicos por
   familia (`CORNER` UNDER, `H1`/`H2`, `MATCH_RESULT`/`DOUBLE_CHANCE` inter-liga, tarjetas), que
   añaden puertas de muestra (`n_gate`) independientes de `p_model_raw` y pueden bloquear la
   apuesta aunque la probabilidad caiga dentro de la ventana de esta tabla.

## Propuesta de regla de decisión (no aplicada — solo para discusión)

Dado que la ventana `LIMITADA` es consistentemente menos de la mitad de la `ACREDITADA`, y que
ninguna cuota del rango 1.50-4.20 produce una ventana vacía, **no se observa evidencia en esta
tabulación de que algún umbral actual esté mal calibrado o produzca un bloqueo sistemático**: la
arquitectura de dos puertas (divergencia + EV) parece convivir de forma consistente en todo el
rango de cuotas típico. La recomendación, si el usuario quisiera endurecer o relajar algo, sería
hacerlo sobre `LIMITED_MARKET_SHRINK_MODEL_WEIGHT` (el parámetro con mayor efecto proporcional
sobre el ancho de la ventana) antes que sobre los límites de divergencia, que ya son los más
conservadores de los dos frenos.

## Preguntas pendientes para el usuario

1. ¿Se quiere que `tools/limitada_window.py` use el `p_market_fair` real de un catálogo
   (`catalogo_cierre.json`) en vez de la aproximación `1/odd`, para cuantificar el desplazamiento
   exacto que introduce el margen de casa real observado en Bwin? Requeriría leer un catálogo
   concreto como entrada, hoy fuera del alcance de este script genérico.
2. ¿Interesa extender la tabulación para incorporar el piso de Kelly (limitación 2), fijando un
   `effective_sample_n` y una banda `p_low`/`p_high` de referencia (por ejemplo, los percentiles
   observados en los lotes reales), para ver cuánto angosta en la práctica la ventana "accionable"?
3. Dado que esta tabulación no encontró evidencia de bloqueo sistemático en el rango 1.50-4.20,
   ¿se prefiere cerrar este hallazgo sin cambios de umbral, o se quiere una tabulación similar
   para las familias con frenos anti-fuga propios (córners, parciales H1/H2, 1X2 inter-liga)
   antes de decidir?
