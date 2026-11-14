"""A curated, verified list of instruments per country, and the screen that picks which of them
the advice agent may suggest.

The LLM never invents tickers: it chooses from this shortlist (plus what the investor already
holds). Screening happens here in code, from one cached batch price request per day, so it costs
no LLM tokens and keeps the prompt small.
"""

import json
import math
from functools import lru_cache
from pathlib import Path

from app.services import price_data

_UNIVERSE_PATH = Path(__file__).resolve().parent.parent / "data" / "instrument_universe.json"

# How many non-core picks (single stocks, sector/thematic funds) to offer, by risk level.
EXTRA_PICKS = {"Conservative": 4, "Balanced": 7, "Aggressive": 10}
MAX_PER_SECTOR = 2
MIN_OBSERVATIONS = 120


@lru_cache
def _universe() -> dict[str, list[dict]]:
    with open(_UNIVERSE_PATH, encoding="utf-8") as f:
        return json.load(f)


def load_universe(country: str) -> list[dict]:
    return _universe().get(country, [])


@lru_cache
def _by_ticker() -> dict[str, dict]:
    return {item["ticker"]: item for items in _universe().values() for item in items}


def lookup(ticker: str) -> dict | None:
    """Universe entry for a ticker from any country (e.g. to know GOLDBEES.NS is gold, not equity)."""
    return _by_ticker().get(ticker.strip().upper())


def compute_metrics(closes) -> dict[str, dict]:
    """ticker -> {return_1y, volatility, max_drawdown} from a closes DataFrame."""
    metrics = {}
    for ticker in closes.columns:
        series = closes[ticker].dropna()
        if len(series) < MIN_OBSERVATIONS or series.iloc[0] <= 0:
            continue
        returns = series.pct_change().dropna()
        metrics[ticker] = {
            "return_1y": float(series.iloc[-1] / series.iloc[0] - 1),
            "volatility": float(returns.std() * math.sqrt(252)),
            "max_drawdown": float((series / series.cummax() - 1).min()),
        }
    return metrics


def _excluded(item: dict, restrictions: dict) -> bool:
    tickers = {str(t).upper() for t in (restrictions or {}).get("excluded_tickers", [])}
    sectors = {str(s).lower() for s in (restrictions or {}).get("excluded_sectors", [])}
    return item["ticker"].upper() in tickers or item["sector"].lower() in sectors


def shortlist(country: str, risk_cadence: str | None, restrictions: dict | None, held: set[str]) -> list[dict]:
    """Candidates the model may add: every core building block (index, bond, gold, cash funds),
    plus the best non-core instruments by 1-year return per unit of volatility, at most
    MAX_PER_SECTOR per sector. Instruments already held are left out (they appear as holdings).
    Each candidate carries its metrics. Instruments with no price data today are dropped."""
    items = [i for i in load_universe(country) if not _excluded(i, restrictions or {}) and i["ticker"] not in held]
    if not items:
        return []
    metrics = compute_metrics(price_data.fetch_batch_closes([i["ticker"] for i in items], "1y"))
    scored = [{**item, **metrics[item["ticker"]]} for item in items if item["ticker"] in metrics]

    core = [i for i in scored if i["core"]]
    extras = sorted(
        (i for i in scored if not i["core"] and i["volatility"] > 0),
        key=lambda i: i["return_1y"] / i["volatility"],
        reverse=True,
    )
    picked, per_sector = [], {}
    for item in extras:
        if len(picked) >= EXTRA_PICKS.get(risk_cadence or "", EXTRA_PICKS["Balanced"]):
            break
        if per_sector.get(item["sector"], 0) >= MAX_PER_SECTOR:
            continue
        per_sector[item["sector"]] = per_sector.get(item["sector"], 0) + 1
        picked.append(item)
    return core + picked
