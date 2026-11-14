import json
from pathlib import Path

import pytest

from app.agents.advice import nodes
from app.llm.base import LLMClient
from app.llm.router import LLMRouter
from app.schemas.recommendation import AdviceOutput, AdvicePosition
from app.services import advice_plan, instrument_universe
from tests import market_fakes

ANALYSIS = {
    "base_currency": "INR",
    "lookback": "1y",
    "total_value_base": 100_000.0,
    "holdings": [
        {"ticker": "RELIANCE.NS", "name": "Reliance", "sector": "Energy", "asset_class": "stocks", "currency": "INR",
         "quantity": 20, "price": 2500.0, "value_base": 50_000.0, "weight": 0.5, "cost_basis": 2000.0,
         "unrealized_gain_local": 10_000.0},
        {"ticker": "TCS.NS", "name": "TCS", "sector": "Technology", "asset_class": "stocks", "currency": "INR",
         "quantity": 12.5, "price": 4000.0, "value_base": 50_000.0, "weight": 0.5, "cost_basis": 5000.0,
         "unrealized_gain_local": -12_500.0},
    ],
}
CANDIDATES = [
    {"ticker": "NIFTYBEES.NS", "name": "Nippon India Nifty 50 ETF", "asset_class": "equity", "category": "broad index ETF"},
    {"ticker": "GILT5YBEES.NS", "name": "Nippon India 5-Year Gilt ETF", "asset_class": "bonds", "category": "government bond ETF"},
    {"ticker": "GOLDBEES.NS", "name": "Nippon India Gold ETF", "asset_class": "gold", "category": "gold ETF"},
]


def pos(ticker, weight, reason="because"):
    return {"ticker": ticker, "target_weight": weight, "reason": reason}


# --------------------------------------------------------------------------- universe
def test_universe_file_is_well_formed():
    data = json.loads((Path(instrument_universe.__file__).parent.parent / "data" / "instrument_universe.json").read_text("utf-8"))
    assert set(data) == {"IN", "US", "GB"}
    for country, items in data.items():
        tickers = [i["ticker"] for i in items]
        assert len(tickers) == len(set(tickers)) and len(tickers) >= 30
        assert {i["asset_class"] for i in items} >= {"equity", "bonds", "gold", "cash"}
        assert {i["asset_class"] for i in items if i["core"]} >= {"equity", "bonds", "gold"}, country
        assert all(set(i) == {"ticker", "name", "asset_class", "category", "sector", "core"} for i in items)


def test_shortlist_offers_core_funds_and_skips_held_excluded_and_unpriced(monkeypatch):
    market_fakes.install(monkeypatch)
    picks = instrument_universe.shortlist("IN", "Balanced", {"excluded_tickers": ["GOLDBEES.NS"]}, held={"RELIANCE.NS"})
    tickers = [p["ticker"] for p in picks]
    assert "NIFTYBEES.NS" in tickers and "GILT5YBEES.NS" in tickers  # core building blocks with prices
    assert "GOLDBEES.NS" not in tickers  # excluded by the investor
    assert "RELIANCE.NS" not in tickers  # already held: shown as a holding instead
    assert "HDFCBANK.NS" not in tickers  # no price data in this test: never offered
    assert all({"return_1y", "volatility"} <= set(p) for p in picks)


def test_shortlist_limits_extras_per_sector(monkeypatch):
    import pandas as pd

    universe = instrument_universe.load_universe("IN")
    prices = {i["ticker"]: (market_fakes.series(100, drift=0.001, seed=n), "INR") for n, i in enumerate(universe)}
    market_fakes.install(monkeypatch, prices=prices)
    picks = instrument_universe.shortlist("IN", "Aggressive", None, held=set())
    extras = [p for p in picks if not p["core"]]
    assert len(extras) == instrument_universe.EXTRA_PICKS["Aggressive"]
    assert max(pd.Series([p["sector"] for p in extras]).value_counts()) <= instrument_universe.MAX_PER_SECTOR
    conservative = [p for p in instrument_universe.shortlist("IN", "Conservative", None, set()) if not p["core"]]
    assert len(conservative) == instrument_universe.EXTRA_PICKS["Conservative"]


# --------------------------------------------------------------------------- positions
def test_positions_drop_unknown_tickers_and_rescale():
    positions, notes = advice_plan.build_positions(
        [pos("reliance.ns ", 30), pos("TCS.NS", 0), pos("NIFTYBEES.NS", 30), pos("FAKE.NS", 40)], CANDIDATES, ANALYSIS, None
    )
    by = {p["ticker"]: p for p in positions}
    assert "FAKE.NS" not in by
    assert by["RELIANCE.NS"]["target_weight"] == 50.0 and by["NIFTYBEES.NS"]["target_weight"] == 50.0
    assert (by["RELIANCE.NS"]["action"], by["TCS.NS"]["action"], by["NIFTYBEES.NS"]["action"]) == ("hold", "sell", "buy")
    assert by["NIFTYBEES.NS"]["name"] == "Nippon India Nifty 50 ETF"
    assert any("FAKE.NS" in n for n in notes) and any("rescaled" in n for n in notes)


def test_unmentioned_holding_is_kept_and_exclusions_are_enforced():
    positions, notes = advice_plan.build_positions(
        [pos("RELIANCE.NS", 25), pos("GOLDBEES.NS", 25)], CANDIDATES, ANALYSIS, {"excluded_tickers": ["goldbees.ns"]}
    )
    by = {p["ticker"]: p for p in positions}
    assert by["TCS.NS"]["action"] in ("hold", "add")  # not silently sold
    assert "GOLDBEES.NS" not in by  # excluded and not held: gone
    assert sum(p["target_weight"] for p in positions) == pytest.approx(100, abs=0.2)
    assert any("TCS.NS" in n for n in notes) and any("exclusion" in n for n in notes)


def test_nothing_usable_raises():
    with pytest.raises(advice_plan.UnusableAdviceError):
        advice_plan.build_positions([pos("FAKE.NS", 100)], CANDIDATES, None, None)
    with pytest.raises(advice_plan.UnusableAdviceError):
        advice_plan.build_positions([pos("RELIANCE.NS", 0), pos("TCS.NS", 0)], CANDIDATES, ANALYSIS, None)


def test_asset_mix_uses_the_universe_not_the_generic_classifier():
    positions, _ = advice_plan.build_positions(
        [pos("RELIANCE.NS", 40), pos("TCS.NS", 0), pos("GILT5YBEES.NS", 40), pos("GOLDBEES.NS", 20)], CANDIDATES, ANALYSIS, None
    )
    assert advice_plan.target_allocation(positions) == {"equity": 40.0, "bonds": 40.0, "gold": 20.0}


# --------------------------------------------------------------------------- trades
def test_trades_are_funded_whole_units_with_tax_notes(monkeypatch):
    market_fakes.install(monkeypatch)
    positions, _ = advice_plan.build_positions(
        [pos("RELIANCE.NS", 30), pos("TCS.NS", 0), pos("NIFTYBEES.NS", 40), pos("GILT5YBEES.NS", 30)], CANDIDATES, ANALYSIS, None
    )
    diag = [
        {"ticker": "RELIANCE.NS", "months_held": 30, "tax_term": "long-term", "gain_pct": 0.25},
        {"ticker": "TCS.NS", "months_held": 5, "tax_term": "short-term", "gain_pct": -0.2},
    ]
    plan = advice_plan.build_trades(positions, ANALYSIS, diag)
    trades = {t["ticker"]: t for t in plan["trades"]}

    assert trades["TCS.NS"]["side"] == "sell" and trades["TCS.NS"]["units"] == 12.5  # full exit keeps the fraction
    assert trades["RELIANCE.NS"] == {**trades["RELIANCE.NS"], "side": "sell", "units": 8, "price": 2500.0, "amount": 20_000.0}
    assert "short-term" in trades["TCS.NS"]["tax_note"] and "down 20%" in trades["TCS.NS"]["tax_note"]
    assert "long-term" in trades["RELIANCE.NS"]["tax_note"] and "up 25%" in trades["RELIANCE.NS"]["tax_note"]
    for ticker in ("NIFTYBEES.NS", "GILT5YBEES.NS"):
        assert trades[ticker]["side"] == "buy" and float(trades[ticker]["units"]).is_integer()
    assert [t["side"] for t in plan["trades"]][:2] == ["sell", "sell"]  # sells listed first
    assert plan["total_sells"] == 70_000.0
    assert 0 <= plan["cash_left"] < 1000  # buys never exceed what the sells raise
    assert plan["total_buys"] + plan["cash_left"] == pytest.approx(plan["total_sells"], abs=0.05)


def test_no_trades_without_a_portfolio():
    positions, _ = advice_plan.build_positions([pos("NIFTYBEES.NS", 60), pos("GILT5YBEES.NS", 40)], CANDIDATES, None, None)
    assert advice_plan.build_trades(positions, None, []) is None
    assert [p["action"] for p in positions] == ["buy", "buy"]


def test_new_instrument_in_another_currency_is_priced_in_base(monkeypatch):
    market_fakes.install(monkeypatch)
    assert advice_plan._price_in_base("VOD.L", "INR") == pytest.approx(100.0)  # 100p = GBP 1 = INR 100
    assert advice_plan._price_in_base("NOPE.L", "INR") is None


def test_contribution_split_follows_target_weights():
    positions, _ = advice_plan.build_positions(
        [pos("RELIANCE.NS", 50), pos("TCS.NS", 0), pos("GILT5YBEES.NS", 50)], CANDIDATES, ANALYSIS, None
    )
    plan = advice_plan.contribution_plan(positions, {"contribution_amount": 10_000, "contribution_cadence": "Monthly"})
    assert plan["cadence"] == "monthly"
    assert {s["ticker"]: s["amount"] for s in plan["split"]} == {"RELIANCE.NS": 5000.0, "GILT5YBEES.NS": 5000.0}
    assert advice_plan.contribution_plan(positions, None) is None
    assert advice_plan.contribution_plan(positions, {"contribution_amount": 0, "contribution_cadence": "monthly"}) is None


def test_holding_diagnostics_report_gain_and_tax_term(monkeypatch):
    market_fakes.install(monkeypatch)
    rows = advice_plan.holding_diagnostics(ANALYSIS, {"RELIANCE.NS": 30, "TCS.NS": 5}, "IN")
    by = {r["ticker"]: r for r in rows}
    assert by["RELIANCE.NS"]["gain_pct"] == pytest.approx(0.25) and by["RELIANCE.NS"]["tax_term"] == "long-term"
    assert by["TCS.NS"]["gain_pct"] == pytest.approx(-0.2) and by["TCS.NS"]["tax_term"] == "short-term"
    assert by["RELIANCE.NS"]["period_return"] is not None
    assert advice_plan.holding_diagnostics(None, None, "IN") == []


# --------------------------------------------------------------------------- one LLM call
class Scripted(LLMClient):
    name = "fake"

    def __init__(self, *outputs):
        self.outputs, self.prompts = list(outputs), []

    def generate(self, prompt, schema):
        assert schema is AdviceOutput
        self.prompts.append(prompt)
        return self.outputs.pop(0)


def _output(*positions):
    return AdviceOutput(what="w", positions=[AdvicePosition(**pos(*p)) for p in positions], why="y",
                        expected_behavior="e", goal_probability=0.5, risks=["r"])


def _state(output):
    return {"advice_output": output.model_dump(), "advice_prompt": "PROMPT", "candidates": CANDIDATES,
            "portfolio_analysis": None, "profile": {"restrictions": {}}, "goal": None, "holding_diagnostics": []}


def test_usable_answer_needs_no_second_llm_call(monkeypatch):
    client = Scripted()
    monkeypatch.setattr(nodes, "get_router", lambda: LLMRouter([client]))
    result = nodes.build_plan_node(_state(_output(("NIFTYBEES.NS", 70), ("GILT5YBEES.NS", 30))))
    assert client.prompts == []
    assert result["recommendation"]["suggested_instruments"] == ["NIFTYBEES.NS", "GILT5YBEES.NS"]


def test_unusable_answer_is_retried_exactly_once(monkeypatch):
    client = Scripted(_output(("NIFTYBEES.NS", 100)))
    monkeypatch.setattr(nodes, "get_router", lambda: LLMRouter([client]))
    result = nodes.build_plan_node(_state(_output(("INVENTED.NS", 100))))
    assert len(client.prompts) == 1 and client.prompts[0].startswith("PROMPT") and "could not be used" in client.prompts[0]
    assert result["recommendation"]["suggested_instruments"] == ["NIFTYBEES.NS"]

    still_bad = Scripted(_output(("INVENTED.NS", 100)))
    monkeypatch.setattr(nodes, "get_router", lambda: LLMRouter([still_bad]))
    with pytest.raises(advice_plan.UnusableAdviceError):
        nodes.build_plan_node(_state(_output(("INVENTED.NS", 100))))
    assert len(still_bad.prompts) == 1
