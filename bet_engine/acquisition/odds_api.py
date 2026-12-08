"""Cliente mínimo de The Odds API (v4) para leer cuotas de casas de referencia (Pinnacle, Betfair).

Solo lee precios: no apuesta en ninguna casa. Pensado para el plan gratuito (500 créditos/mes):
- `/sports` es gratis; `/sports/{key}/odds` cuesta nº de mercados × regiones (con `bookmakers`,
  cada grupo de 10 casas cuenta como 1 región) y solo cobra si devuelve partidos.
- Antes de cada llamada se comprueba el presupuesto (mensual y diario) con lo ya gastado en el
  ledger; la cifra que manda es la que devuelve la API en `x-requests-used/remaining`.
- La clave se lee de `ODDS_API_KEY` (entorno o `config/.env`); nunca se imprime ni se guarda.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = _ROOT / "config" / "odds_api.json"
ENV_VAR = "ODDS_API_KEY"


class OddsApiError(RuntimeError):
    pass


class BudgetExceeded(OddsApiError):
    pass


def load_config(path: Path | str | None = None) -> dict[str, Any]:
    return json.loads(Path(path or CONFIG_PATH).read_text(encoding="utf-8"))


def load_api_key() -> str:
    key = os.environ.get(ENV_VAR, "").strip()
    if key:
        return key
    try:
        from dotenv import dotenv_values
    except ImportError:  # pragma: no cover - dotenv está en requirements
        return ""
    return str(dotenv_values(_ROOT / "config" / ".env").get(ENV_VAR) or "").strip()


def credit_cost(markets: list[str], bookmakers: list[str]) -> int:
    """Coste de una llamada a `/odds` con `bookmakers` (sin `regions`)."""
    return len(markets) * max(1, math.ceil(len(bookmakers) / 10))


@dataclass
class Response:
    data: Any
    used: int | None = None
    remaining: int | None = None
    last_cost: int | None = None


# fetcher(url, params) -> (status_code, json, headers). Inyectable para tests (sin red).
Fetcher = Callable[[str, dict[str, Any]], tuple[int, Any, dict[str, str]]]


def _requests_fetcher(url: str, params: dict[str, Any]) -> tuple[int, Any, dict[str, str]]:
    import requests

    resp = requests.get(url, params=params, timeout=25)
    try:
        payload = resp.json()
    except ValueError:
        payload = {"message": resp.text[:200]}
    return resp.status_code, payload, {k.lower(): v for k, v in resp.headers.items()}


def _int_header(headers: dict[str, str], name: str) -> int | None:
    raw = headers.get(name)
    try:
        return int(float(raw)) if raw is not None else None
    except ValueError:
        return None


@dataclass
class OddsApiClient:
    api_key: str
    base_url: str = "https://api.the-odds-api.com/v4"
    fetcher: Fetcher = field(default=_requests_fetcher)

    def _get(self, path: str, params: dict[str, Any]) -> Response:
        if not self.api_key:
            raise OddsApiError(f"{ENV_VAR} no configurada (añádela a config/.env)")
        status, payload, headers = self.fetcher(f"{self.base_url}{path}", {**params, "apiKey": self.api_key})
        if status != 200:
            message = payload.get("message") if isinstance(payload, dict) else str(payload)[:200]
            raise OddsApiError(f"The Odds API {path} → HTTP {status}: {message}")
        return Response(
            data=payload,
            used=_int_header(headers, "x-requests-used"),
            remaining=_int_header(headers, "x-requests-remaining"),
            last_cost=_int_header(headers, "x-requests-last"),
        )

    def sports(self, *, include_inactive: bool = True) -> Response:
        """Lista de competiciones. Gratis (no consume créditos)."""
        return self._get("/sports", {"all": "true"} if include_inactive else {})

    def odds(
        self,
        sport_key: str,
        *,
        markets: list[str],
        bookmakers: list[str],
        commence_from: str | None = None,
        commence_to: str | None = None,
    ) -> Response:
        params: dict[str, Any] = {
            "markets": ",".join(markets),
            "bookmakers": ",".join(bookmakers),
            "oddsFormat": "decimal",
            "dateFormat": "iso",
        }
        if commence_from:
            params["commenceTimeFrom"] = commence_from
        if commence_to:
            params["commenceTimeTo"] = commence_to
        return self._get(f"/sports/{sport_key}/odds", params)
