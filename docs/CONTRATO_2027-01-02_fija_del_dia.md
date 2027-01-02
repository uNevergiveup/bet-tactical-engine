# Contrato: fija del día y fija del lote

Estado: **APROBADO por Antonio el 2027-01-02. Empieza el domingo 3 de enero de 2027** (`desde: "2027-01-03"`). Motor,
consola y web están listos. Ese mismo día Antonio pidió que la web enseñe todos los picks principales abiertos (sección 8).
Toca tres piezas: motor (`bet-tactical-engine`), consola (`bet-console`) y web pública (`bet-public`).

## 1. Qué cambia

- Hoy cada pick principal suma o resta 1 unidad. Desde la fecha de inicio solo lo hace **uno al día: la fija**.
- Los demás picks principales se siguen analizando, guardando y liquidando, pero **en papel**.
- En cada lote se marca también su fija, **en papel**, para comparar las dos formas de elegir.
- No cambian: cómo se analiza un partido, las reglas del pick principal, la liquidación ni los picks ya guardados.

## 2. Reglas

1. **Jornada.** Va de las 12:00 a las 04:00 de Madrid. Un partido a la 01:00 pertenece a la jornada anterior.
2. **Quién compite.** El pick principal jugable de cada partido con análisis final guardado. Quedan fuera los de cuota
   menor de 1,30, los de papel (candidato extra de un lote grande o a la espera del once), los descartados y los
   retirados por la casa.
3. **Quién gana.** La mayor probabilidad: la del motor más el contexto del analista (`p_llm`). Si empatan, el partido
   que empieza antes. Es el criterio usado en la comparación del historial.
4. **Cuándo se cierra.** 10 minutos antes del primer partido de la jornada que ya tenga un pick que compita. Los
   partidos sin análisis final no cuentan. Hasta entonces es `PROVISIONAL` y cambia con cada análisis guardado.
5. **Después del cierre nada la cambia.** Quedan fijos el pick, la cuota y la lista de rivales. Un pick guardado más
   tarde va a papel aunque sea más probable. Uno guardado a menos de 10 minutos de su propio partido no compite nunca.
6. **Si un análisis posterior la descarta**, sigue contando: ya se habría apostado. Se enseña el aviso.
7. **Si la casa la retira o es nula**, el día queda en 0 u. No se busca sustituta una vez cerrada.
8. **Sin ningún pick a tiempo** no hay fija y el día no suma ni resta.
9. **Fija del lote.** Mismas reglas dentro de cada lote, con cierre 10 minutos antes de su primer partido con pick.
   Nunca lleva unidades. Sustituye en pantalla a «Mayor puntuación»; esa medición sigue guardándose en el motor.
10. **Sin retroactividad.** Los días anteriores a la fecha de inicio no se recalculan.

## 3. Freno

- La fija empieza su propia cuenta en 0, con el mismo límite de 6 u de caída y la misma regla: si se pausa, solo la
  reactiva Antonio.
- La cuenta actual se cierra como v1 con su saldo y su estado final. **Empezar la fija equivale a arrancar con el freno
  a cero**, aunque la cuenta v1 acabe en pausa.

## 4. Datos que comparten las tres piezas

Configuración del motor, `config/fija_dia.json`: `{"desde": null, "margen_minutos": 10}`. Con `desde: null` todo funciona
como hoy. Al poner una fecha empieza la v2.

Tabla nueva del ledger, `daily_picks` (una fila por día y por lote; se bloquea al llegar `cierre_utc`):
`ambito` (`DIA` o `LOTE`), `clave` (fecha o paquete), `fixture_id`, `selection_id`, `cuota`, `probabilidad`,
`cierre_utc`, `guardado_utc`, `candidatos_json`.

`picks-list --json`:

```json
"fija_dia": {
  "activa_desde": "AAAA-MM-DD",
  "jornada": "AAAA-MM-DD",
  "estado": "PROVISIONAL | CERRADA | SIN_FIJA | INACTIVA",
  "cierre_utc": "…",
  "fixture_id": 0, "partido": "…", "mercado": "…", "seleccion": "…",
  "cuota": 1.40, "probabilidad": 0.70, "candidatos": 3,
  "resultado": "GANADA | PERDIDA | NULA | RETIRADA | null",
  "descartada_despues": false
},
"fijas_dia": ["un elemento igual por jornada, para el historial"],
"balance": {
  "v1": {"hasta": "…", "liquidados": 0, "aciertos": 0, "unidades": 0.0},
  "v2": {"desde": "…", "liquidados": 0, "aciertos": 0, "unidades": 0.0, "carril": {}},
  "total": {"unidades": 0.0}
}
```

- `lotes[].fija_lote`: mismos campos, siempre en papel.
- `matches[].pick_jugable.unidades`: `1.0` solo en la fija; `0.0` en los demás.
- `matches[].pick_jugable.papel_motivo`: `FUERA_DE_FIJA | GUARDADO_TARDE | null`.

`historial.json` de la web, versión `1.3`:

- `partidos[].picks[]`: `serie` (`v1` o `v2`) y `fija_dia` (`true` o `false`). Con `serie = v2` y `fija_dia = false`,
  `unidades` es `null`.
- `resumen_principal` pasa a ser el total; se añaden `resumen_v1`, `resumen_v2` y `resumen_papel` (solo aciertos).
- `abiertos` enseña solo la fija del día ya cerrada. La provisional y los picks en papel pendientes no se publican.

## 5. Qué verás

- **Consola:** arriba, la fija de hoy, si es provisional o cerrada y a qué hora se cierra. En cada lote, su fija con la
  etiqueta «en papel». En los demás partidos, el pick con «en papel, no suma».
- **Web:** balance v1, balance v2 y total. La fija lleva su etiqueta; los demás picks liquidados salen como «en papel»,
  con su acierto pero sin unidades.

**Detalles añadidos al programarlo (motor, 2027-01-02)**

- `fija_dia` y cada elemento de `fijas_dia` llevan además `selection_id`, `inicio_utc`, `unidades` y, solo `fija_dia`,
  `margen_minutos`. `lotes[].fija_lote` lleva `en_papel: true` y `unidades: null`; es `null` si el lote no tiene fija.
- `matches[].pick_jugable`: `serie` (`v1` o `v2`), `fija` (`PROVISIONAL`, `CERRADA` o `null`) y el `carril` de su serie.
  Mientras `fija` sea `PROVISIONAL`, la consola debe avisar de que aún puede cambiar.
- `balance.*` añade `liquidados` y `aciertos` también en `total`. `respaldo.carril` es siempre el freno que manda hoy.
- `historial.json`: los picks en papel salen con `grupo: "papel"`, para que una web sin actualizar no los cuente.
  `fija_desde`, `resumen_v1`, `resumen_v2` y `resumen_papel` solo aparecen cuando hay fecha de inicio.
- `tools/ledger_cli.py fija-report` compara la fija del día, la del lote y elegir al azar.

## 6. Prueba con el historial (22 jornadas, 8-dic a 1-ene)

Cuota mínima 1,30. «Al azar» es elegir uno cualquiera entre los mismos picks que competían.

| Cierre antes del primer partido | Aciertos | Saldo | Al azar |
|---|---|---|---|
| 0 min | 18 de 22 | +2,90 u | 16,6 |
| 10 min | 13 de 21 | −3,21 u | 13,8 |
| 15 min | 13 de 21 | −3,17 u | 14,3 |
| 30 min | 11 de 20 | −4,78 u | 13,4 |

Tabla corregida el mismo día: la primera versión (15 de 21 y −0,38 u a 10 minutos) dejaba competir picks guardados cuando
ya no daba tiempo a apostarlos.

- El resultado cambia mucho con unos minutos de diferencia y queda cerca del azar. **No hay ventaja demostrada.**
- En 16 o 17 de las jornadas la fija era el primer partido del día o empezaba a la vez, porque pocos análisis estaban
  listos antes.
- El margen de 10 minutos se elige para que dé tiempo a apostar, no por el resultado.
- Lo que sí reduce la fija es el número de apuestas: una al día como máximo.
- Revisión: con 30 fijas del día y 30 del lote liquidadas. Antes no se cambia el criterio.

## 7. Orden de trabajo

1. **Motor** (este contrato, tests e informe). Tarea delicada: cuentas y freno.
2. **Consola**, cuando el motor ya dé los datos.
3. **Web** y exportación.
4. Antonio elige la fecha de inicio. Hasta ese momento `desde` sigue en `null` y nada cambia.

Sin commit, publicación ni cambios en picks ya guardados salvo que Antonio lo pida.

## 8. Picks abiertos en la web (2027-01-02, exportación 1.4)

El freno y la fija no esconden ningún pick. El estado del freno es interno, solo de la consola (decisión de Antonio, el
mismo día): no sale en `historial.json` ni en la web. `historial.json` → `abiertos[]` lleva todos los picks
principales vigentes sin resultado. Cada `abiertos[].pick` añade:

| Campo | Valor |
|---|---|
| `etiqueta` | `FIJA_DIA`, `FIJA_POR_DECIDIR` o `EN_PAPEL`; `null` antes del 3 de enero |
| `etiqueta_texto` | La frase que se enseña, ya escrita; `null` sin etiqueta |
| `fija_cierre_utc` | Hora a la que se decide la fija; solo con `FIJA_POR_DECIDIR`, si no `null` |

Siguen sin publicarse los que no son un pick vigente: retirados por la casa, descartados por un cierre posterior, guardados
tarde, bajo la cuota mínima, en papel por prensa contradictoria y los candidatos extra de lotes grandes.
