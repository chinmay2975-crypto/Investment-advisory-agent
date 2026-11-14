"""Turns the LLM's position-level suggestion into a checked, concrete plan.

The model only chooses target weights and gives a reason per instrument. This module does the
rest deterministically: validates tickers against what was offered, repairs weights, derives the
action for each position, and computes the trades (units and amounts at live prices) and how a
regular contribution would be split. No extra LLM calls.
"""

import math

from app.countries import get_country
from app.services import instrument_universe, price_data
from app.services.country_analysis import _major_currency
from app.services.goal_simulation import PERIODS_PER_YEAR, classify_asset

HOLD_BAND = 1.0  # percentage points: smaller weight changes are not worth trading
FUND_SECTORS = {"Diversified", "Bonds", "Gold", "Silver", "Cash", "Real Estate"}


class UnusableAdviceError(ValueError):
    """The model's positions can't be turned into a plan (e.g. nothing valid, or all weights zero)."""


# --------------------------------------------------------------------------- prompt inputs
def holding_diagnostics(analysis: dict | None, holding_ages: dict | None, country_code: str) -> list[dict]:
    """Per-holding facts for the prompt: weight, return over the lookback, gain vs cost, tax term."""
    if not analysis or not analysis.get("holdings"):
        return []
    short_term_months = get_country(country_code).capital_gains_tax.short_term_holding_months
    rows = []
    for h in analysis["holdings"]:
        closes = price_data.fetch_price_history(h["ticker"], analysis.get("lookback", "1y")).closes
        period_return = float(closes.iloc[-1] / closes.iloc[0] - 1) if len(closes) > 1 and closes.iloc[0] > 0 else None
        cost_total = (h.get("cost_basis") or 0) * (h.get("quantity") or 0)
        gain = h.get("unrealized_gain_local")
        months = (holding_ages or {}).get(h["ticker"])
        known = instrument_universe.lookup(h["ticker"])
        tax_term = None
        if months is not None and short_term_months:
            tax_term = "long-term" if months > short_term_months else "short-term"
        rows.append(
            {
                "ticker": h["ticker"],
                "name": (known or {}).get("name") or h.get("name"),
                # funds have no meaningful sector: say what kind of fund it is instead
                "sector": (known or {}).get("category") if (known or {}).get("sector") in FUND_SECTORS else h.get("sector"),
                "asset_class": _asset_class(h["ticker"], h),
                "weight": (h.get("weight") or 0) * 100,
                "period_return": period_return,
                "gain_pct": (gain / cost_total) if gain is not None and cost_total > 0 else None,
                "months_held": months,
                "tax_term": tax_term,
            }
        )
    return sorted(rows, key=lambda r: r["weight"], reverse=True)


# --------------------------------------------------------------------------- after the LLM call
def _asset_class(ticker: str, holding: dict | None) -> str:
    known = instrument_universe.lookup(ticker)
    if known:
        return known["asset_class"]
    return classify_asset((holding or {}).get("asset_class") or "equity")


def _price_in_base(ticker: str, base_currency: str) -> float | None:
    history = price_data.fetch_price_history(ticker, "1y")
    if history.closes.empty:
        return None
    major, divisor = _major_currency(history.currency)
    price = float(history.closes.iloc[-1]) / divisor
    if major and major != base_currency:
        rates = price_data.fetch_fx_history(major, base_currency, "5d")
        if rates.empty:
            return None
        price *= float(rates.iloc[-1])
    return price


def build_positions(raw_positions: list[dict], candidates: list[dict], analysis: dict | None, restrictions: dict | None):
    """Returns (positions, adjustments). Raises UnusableAdviceError when nothing usable remains."""
    held = {h["ticker"]: h for h in (analysis or {}).get("holdings", [])}
    offered = {c["ticker"]: c for c in candidates}
    excluded = {str(t).upper() for t in (restrictions or {}).get("excluded_tickers", [])}
    adjustments: list[str] = []

    chosen: dict[str, dict] = {}
    for raw in raw_positions:
        ticker = str(raw.get("ticker", "")).strip().upper()
        if ticker in chosen:
            continue
        if ticker not in held and ticker not in offered:
            adjustments.append(f"Removed {ticker or 'an unnamed instrument'}: it was not on the verified list.")
            continue
        weight = max(float(raw.get("target_weight") or 0), 0.0)
        if ticker in excluded and weight > 0:
            adjustments.append(f"Set {ticker} to 0%: it is on your exclusion list.")
            weight = 0.0
        chosen[ticker] = {"ticker": ticker, "target_weight": weight, "reason": str(raw.get("reason") or "").strip()}

    for ticker, holding in held.items():
        if ticker not in chosen:
            chosen[ticker] = {
                "ticker": ticker,
                "target_weight": (holding.get("weight") or 0) * 100,
                "reason": "Not addressed in the suggestion; kept at its current weight.",
            }
            adjustments.append(f"Kept {ticker} at its current weight: the suggestion did not mention it.")

    total = sum(p["target_weight"] for p in chosen.values())
    if total <= 0 or not any(p["target_weight"] > 0 for p in chosen.values()):
        raise UnusableAdviceError("The suggestion contained no usable positions.")
    if abs(total - 100) > 0.5:
        adjustments.append(f"Weights added up to {total:.0f}%, so they were rescaled to 100%.")
    scale = 100 / total

    positions = []
    for ticker, p in chosen.items():
        holding = held.get(ticker)
        info = offered.get(ticker) or instrument_universe.lookup(ticker) or {}
        current = (holding.get("weight") or 0) * 100 if holding else 0.0
        target = round(p["target_weight"] * scale, 1)
        if target == 0 and current == 0:
            continue
        positions.append(
            {
                "ticker": ticker,
                "name": info.get("name") or (holding or {}).get("name") or ticker,
                "asset_class": _asset_class(ticker, holding),
                "category": info.get("category"),
                "current_weight": round(current, 1),
                "target_weight": target,
                "action": _action(current, target),
                "reason": p["reason"],
            }
        )
    positions.sort(key=lambda p: p["target_weight"], reverse=True)
    return positions, adjustments


def _action(current: float, target: float) -> str:
    if target <= 0:
        return "sell"
    if current <= 0:
        return "buy"
    if target > current + HOLD_BAND:
        return "add"
    if target < current - HOLD_BAND:
        return "trim"
    return "hold"


def target_allocation(positions: list[dict]) -> dict[str, float]:
    totals: dict[str, float] = {}
    for p in positions:
        if p["target_weight"] > 0:
            totals[p["asset_class"]] = totals.get(p["asset_class"], 0) + p["target_weight"]
    return {k: round(v, 1) for k, v in sorted(totals.items(), key=lambda kv: kv[1], reverse=True)}


def build_trades(positions: list[dict], analysis: dict | None, holding_diag: list[dict]) -> dict | None:
    """Whole-unit trades that move the current portfolio to the target weights, in the base
    currency at the latest prices. None when there is no portfolio to rebalance."""
    if not analysis or not analysis.get("holdings") or not analysis.get("total_value_base"):
        return None
    total = analysis["total_value_base"]
    base = analysis["base_currency"]
    held = {h["ticker"]: h for h in analysis["holdings"]}
    diag = {d["ticker"]: d for d in holding_diag}

    trades, skipped = [], []
    for p in positions:
        if p["action"] == "hold":
            continue
        holding = held.get(p["ticker"])
        if holding and holding.get("value_base") and holding.get("quantity"):
            price = holding["value_base"] / holding["quantity"]
        else:
            price = _price_in_base(p["ticker"], base)
        if not price:
            skipped.append(p["ticker"])
            continue
        current_value = (holding or {}).get("value_base") or 0.0
        delta = p["target_weight"] / 100 * total - current_value
        if p["action"] == "sell":
            units = holding["quantity"]
        elif delta < 0:
            units = min(holding["quantity"], math.floor(-delta / price))
        else:
            units = math.floor(delta / price)
        if units <= 0:
            continue
        trade = {
            "ticker": p["ticker"],
            "name": p["name"],
            "side": "sell" if delta < 0 else "buy",
            "units": round(units, 4),
            "price": round(price, 2),
            "amount": round(units * price, 2),
        }
        d = diag.get(p["ticker"])
        if trade["side"] == "sell" and d:
            parts = []
            if d.get("months_held") is not None:
                parts.append(f"held about {d['months_held']} months ({d['tax_term']})" if d.get("tax_term") else f"held about {d['months_held']} months")
            if d.get("gain_pct") is not None:
                parts.append(f"currently {'up' if d['gain_pct'] >= 0 else 'down'} {abs(d['gain_pct']):.0%} on cost")
            if parts:
                trade["tax_note"] = "; ".join(parts)
        trades.append(trade)

    trades.sort(key=lambda t: (t["side"] != "sell", -t["amount"]))
    sells = sum(t["amount"] for t in trades if t["side"] == "sell")
    buys = sum(t["amount"] for t in trades if t["side"] == "buy")
    if buys > sells:  # whole-unit rounding can overshoot: shrink the smallest buys until it is funded
        for t in sorted((t for t in trades if t["side"] == "buy"), key=lambda t: t["amount"]):
            while buys > sells and t["units"] >= 1:
                t["units"] -= 1
                t["amount"] = round(t["units"] * t["price"], 2)
                buys -= t["price"]
        trades = [t for t in trades if t["units"] > 0]
        buys = sum(t["amount"] for t in trades if t["side"] == "buy")
    return {
        "currency": base,
        "portfolio_value": round(total, 2),
        "trades": trades,
        "total_sells": round(sells, 2),
        "total_buys": round(buys, 2),
        "cash_left": round(sells - buys, 2),
        "unpriced": skipped,
    }


def contribution_plan(positions: list[dict], goal: dict | None) -> dict | None:
    """How each regular contribution would be split across the target positions."""
    amount = (goal or {}).get("contribution_amount")
    cadence = ((goal or {}).get("contribution_cadence") or "").lower()
    if not amount or cadence not in PERIODS_PER_YEAR:
        return None
    live = [p for p in positions if p["target_weight"] > 0]
    total = sum(p["target_weight"] for p in live)
    return {
        "cadence": cadence,
        "amount": amount,
        "split": [
            {"ticker": p["ticker"], "name": p["name"], "amount": round(amount * p["target_weight"] / total, 2)} for p in live
        ],
    }


def finalize(output: dict, candidates: list[dict], analysis: dict | None, restrictions: dict | None,
             goal: dict | None, holding_diag: list[dict]) -> dict:
    """LLM output (AdviceOutput as a dict) -> the stored recommendation payload. Keeps the fields
    the rest of the app already uses (target_allocation, suggested_instruments)."""
    positions, adjustments = build_positions(output.get("positions") or [], candidates, analysis, restrictions)
    return {
        "what": output["what"],
        "target_allocation": target_allocation(positions),
        "suggested_instruments": [p["ticker"] for p in positions if p["target_weight"] > 0],
        "positions": positions,
        "rebalance": build_trades(positions, analysis, holding_diag),
        "contribution_plan": contribution_plan(positions, goal),
        "why": output["why"],
        "expected_behavior": output["expected_behavior"],
        "goal_probability": output["goal_probability"],
        "risks": output["risks"],
        "adjustments": adjustments,
    }
