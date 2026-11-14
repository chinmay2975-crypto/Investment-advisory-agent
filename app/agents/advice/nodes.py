from app.agents.advice.state import AdviceState
from app.countries import get_country, resolve_country
from app.llm.factory import get_router
from app.schemas.analysis import PortfolioAnalyzeRequest
from app.schemas.recommendation import AdviceOutput
from app.services import advice_plan, instrument_universe, price_data
from app.services.chroma_client import query_context
from app.services.country_analysis import analyze_portfolio
from app.services.recommendation_engine import build_advice_prompt


def analyze_portfolio_node(state: AdviceState) -> dict:
    request = PortfolioAnalyzeRequest(**state["analysis_request"])
    if not request.holdings:
        # No portfolio: the caller must have supplied a country (resolve_country enforces it).
        return {"portfolio_analysis": None, "country_code": resolve_country([], request.country).effective_country}
    analysis = analyze_portfolio(request)
    return {
        "portfolio_analysis": analysis.model_dump(mode="json"),
        "country_code": analysis.country.effective_country,
    }


def load_country_context_node(state: AdviceState) -> dict:
    country = get_country(state["country_code"])
    risk_free = price_data.fetch_risk_free_rate(country)
    return {
        "country_context": {
            "code": country.code,
            "name": country.name,
            "currency": country.currency,
            "benchmark_name": country.benchmark_name,
            "benchmark_ticker": country.benchmark_ticker,
            "risk_free_label": country.risk_free_rate.label,
            "risk_free_rate": risk_free.rate,
            "risk_free_source": risk_free.source,
            "tax_as_of": country.capital_gains_tax.as_of,
            "tax_summary": list(country.capital_gains_tax.summary),
            "tax_notice": country.capital_gains_tax.notice,
            "tax_advantaged_accounts": [a.name for a in country.tax_advantaged_accounts],
            "regulatory_disclaimer": country.regulatory_disclaimer,
        }
    }


def retrieve_market_context_node(state: AdviceState) -> dict:
    goal = state.get("goal") or {}
    topic = goal.get("category") or "long-term investing"
    query = (
        f"{topic} outlook for a {state['profile'].get('risk_cadence')} investor in "
        f"{state['country_context']['name']}"
    )
    return {"context_docs": query_context(query, n_results=10, country=state["country_code"])}


def screen_instruments_node(state: AdviceState) -> dict:
    """Pick the instruments the model may suggest, and gather per-holding facts. Pure code and
    cached market data: no LLM tokens."""
    analysis = state.get("portfolio_analysis")
    held = {h["ticker"] for h in (analysis or {}).get("holdings", [])}
    profile = state["profile"]
    return {
        "candidates": instrument_universe.shortlist(
            state["country_code"], profile.get("risk_cadence"), profile.get("restrictions"), held
        ),
        "holding_diagnostics": advice_plan.holding_diagnostics(analysis, state.get("holding_ages"), state["country_code"]),
    }


def generate_advice_node(state: AdviceState) -> dict:
    prompt = build_advice_prompt(
        profile=state["profile"],
        goal=state.get("goal"),
        goal_analysis=state.get("goal_analysis"),
        context_docs=state.get("context_docs") or [],
        default_allocation=state["default_allocation"],
        country_context=state["country_context"],
        portfolio_analysis=state.get("portfolio_analysis"),
        holding_diagnostics=state.get("holding_diagnostics") or [],
        candidates=state.get("candidates") or [],
    )
    output, provider_name = get_router().generate(prompt, AdviceOutput)
    return {"advice_output": output.model_dump(), "advice_prompt": prompt, "llm_provider": provider_name}


RETRY_NOTE = (
    "\n\nYour previous answer could not be used: {problem} Answer again. Use ONLY tickers from CURRENT HOLDINGS "
    "or CANDIDATES, with target weights that sum to 100."
)


def build_plan_node(state: AdviceState) -> dict:
    """Validate the model's positions and compute actions, trades and the contribution split in
    code. The model is asked again only if nothing usable came back (at most once)."""

    def plan(output: dict) -> dict:
        return advice_plan.finalize(
            output,
            state.get("candidates") or [],
            state.get("portfolio_analysis"),
            state["profile"].get("restrictions"),
            state.get("goal"),
            state.get("holding_diagnostics") or [],
        )

    try:
        return {"recommendation": plan(state["advice_output"])}
    except advice_plan.UnusableAdviceError as exc:
        output, provider_name = get_router().generate(state["advice_prompt"] + RETRY_NOTE.format(problem=exc), AdviceOutput)
        return {"recommendation": plan(output.model_dump()), "llm_provider": provider_name}
