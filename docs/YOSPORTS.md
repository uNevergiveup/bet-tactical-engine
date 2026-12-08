# YoSports (Kambi) — discovery y scraper

YoSports.es usa el sportsbook de **Kambi** (operador `yosportses`). La web pública carga desde Kambi
unos JSON con los partidos y sus mercados; los módulos de YoSports abren la web con Playwright y leen
esos JSON en vez del DOM. No hay login, no se toca el cupón y no se usan cuentas.

| Módulo | Qué hace |
|---|---|
| `yosports_kambi.py` | Lectura pura de los JSON de Kambi (sin red): catálogo de partidos, filas de cuotas, URLs. |
| `yosports_discovery.py` | Equivalente a `bwin_discovery.py`: carga el listado de fútbol, filtra por día y cruza con los fixtures de API-Football. |
| `scraper_yosports.py` | Equivalente a `scraper_bwin.py`: captura todos los mercados de un evento y escribe TXT + JSON. |

## Uso

```bash
# 1) Discovery del día (mismo input que bwin_discovery.py)
.venv/bin/python yosports_discovery.py --input outputs/discovery/<ventana>/fixtures.json \
    --date 2026-12-09 --top 0 --headless --output-dir outputs/yosports_discovery/2026-12-09

# Competiciones concretas además del listado general
.venv/bin/python yosports_discovery.py --input ... --route '#/filter/football/spain/la_liga'

# 2) Cuotas de un partido
.venv/bin/python -u scraper_yosports.py --url "https://www.yosports.es/#/event/1028943172"
```

## Identidad con API-Football

- Nombres de equipos (local y visitante por separado), orden local/visitante, categoría (femenino/juvenil)
  y competición, con las mismas funciones que Bwin (`team_similarity`, `category_compatibility`,
  `competition_similarity`).
- Kambi publica el **inicio absoluto en UTC** de cada evento. Si nombres, categoría y competición cuadran y la
  diferencia con API-Football es ≤ 15 min, el estado es `IDENTITY_VERIFIED_AUTOMATICALLY`
  (`NAME_AND_ABSOLUTE_TIME_MATCH`). Si no, `EVENT_REQUIRES_REVIEW`.
- Eventos en directo (`state != NOT_STARTED`) no se emparejan ni se capturan.

## Salidas

- `outputs/yosports_discovery/<día>/yosports_discovery.{json,csv,md}` y `catalog_observed.json`.
- `outputs/yosports/matches/<id>/inputs/cuotas_yosports_<id>.txt`: mismo formato que el TXT de Bwin
  (`MERCADO: …` / `selección : cuota`).
- `outputs/yosports/matches/<id>/inputs/cuotas_yosports_<id>.json`: filas con `mercado`, `mercado_en`
  (etiqueta inglesa de Kambi), `seleccion`, `participante`, `linea`, `cuota_decimal`, IDs de mercado y
  selección. Pensado para comparar cuotas entre casas.

Las carpetas de YoSports van aparte de `outputs/matches/<bwin_id>/` para no mezclar Event IDs de casas
distintas; la integración con el flujo diario (elegir casa) es el siguiente paso.
