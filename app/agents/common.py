"""What every suggestion pipeline shares: advice, goal-based recommendations, refinement, scenarios.

    initial_state(...)   what we know from the database (profile, goal, saved holdings)
    prepare_context(...) portfolio analysis, country conventions, market context, verified candidates
    <one LLM call with a prompt from recommendation_engine>
    plan_with_retry(...) validate the answer and compute actions, trades and contribution split in code

The advice agent streams the same steps as graph nodes; the other pipelines call them here.
"""

from datetime import datetime, timezone
from typing import Callable, TypeVar

from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.agents.advice import nodes as advice_nodes
from app.countries import normalize_country_code
from app.db.models import Goal, Holding, InvestorProfile
from app.llm.factory import get_router
from app.schemas.analysis import PortfolioHoldingIn
from app.services import advice_plan
from app.services.allocation import get_default_allocation
from app.services.goal_analysis import GoalAnalysisError, analyze_goal

SchemaT = TypeVar("SchemaT", bound=BaseModel)

GOAL_FIELDS = ("category", "target_amount", "current_amount", "target_date", "contribution_cadence", "contribution_amount")
PROFILE_FIELDS = ("risk_cadence", "horizon_years", "preferences", "restrictions")

RETRY_NOTE = (
    "\n\nYour previous answer could not be used: {problem} Answer again. Use ONLY tickers from CURRENT HOLDINGS "
    "or CANDIDATES, with target weights that sum to 100."
)


class SuggestionContextError(ValueError):
    """The request can't be turned into a suggestion (shown to the user as a 400)."""


def load_saved_holdings(db: Session, investor_id: int) -> tuple[list[PortfolioHoldingIn], dict[str, int]]:
    """The investor's saved holdings, and for each ticker the whole months since its earliest
    purchase (for long/short-term tax notes)."""
    saved = db.query(Holding).filter(Holding.investor_id == investor_id).all()
    holdings = [PortfolioHoldingIn(ticker=h.ticker, quantity=h.quantity, cost_basis=h.cost_basis) for h in saved]
    now = datetime.now(timezone.utc).replace(tzinfo=None)  # acquired_at is stored as naive UTC
    ages: dict[str, int] = {}
    for h in saved:
        if h.acquired_at:
            key = h.ticker.strip().upper()
            ages[key] = max(int((now - h.acquired_at).days / 30.4375), ages.get(key, 0))
    return holdings, ages


def goal_to_dict(goal: Goal | None) -> dict | None:
    return {field: getattr(goal, field) for field in GOAL_FIELDS} if goal is not None else None


def initial_state(
    db: Session,
    investor_id: int,
    profile: InvestorProfile,
    goal: Goal | None,
    *,
    holdings: list[PortfolioHoldingIn] | None = None,
    country: str | None = None,
    base_currency: str | None = None,
    lookback: str = "1y",
) -> dict:
    """Raises SuggestionContextError / ValueError for an unknown country or risk level, or when
    there are neither holdings nor a country to work with."""
    goal_analysis = None
    if goal is not None:
        try:
            goal_analysis = analyze_goal(goal)
        except GoalAnalysisError:
            goal_analysis = None

    holding_ages: dict[str, int] = {}
    if holdings is None:
        holdings, holding_ages = load_saved_holdings(db, investor_id)

    country = country or profile.country
    country = normalize_country_code(country) if country else None
    if not holdings and not country:
        raise SuggestionContextError(
            "No holdings found; choose a country (on the Profile page or in the request) to get country-specific guidance"
        )
    return {
        "profile": {field: getattr(profile, field) for field in PROFILE_FIELDS},
        "goal": goal_to_dict(goal),
        "goal_analysis": goal_analysis,
        "holding_ages": holding_ages,
        "default_allocation": get_default_allocation(profile.risk_cadence),
        "analysis_request": {
            "holdings": [h.model_dump() for h in holdings],
            "country": country,
            "base_currency": base_currency or profile.base_currency,
            "lookback": lookback,
        },
    }


def prepare_context(state: dict, *, screen_risk: str | None = None, mention_text: str | None = None) -> dict:
    """Runs the non-LLM steps of the advice agent and returns the full context for a prompt.
    `screen_risk` overrides the risk level used to size the candidate list; `mention_text` adds any
    curated instrument the investor named in it."""
    ctx = {**state, "screen_risk": screen_risk, "mention_text": mention_text}
    for step in (
        advice_nodes.analyze_portfolio_node,
        advice_nodes.load_country_context_node,
        advice_nodes.retrieve_market_context_node,
        advice_nodes.screen_instruments_node,
    ):
        ctx.update(step(ctx))
    return ctx


def build_plan(ctx: dict, output: dict) -> dict:
    return advice_plan.finalize(
        output,
        ctx.get("candidates") or [],
        ctx.get("portfolio_analysis"),
        ctx["profile"].get("restrictions"),
        ctx.get("goal"),
        ctx.get("holding_diagnostics") or [],
    )


def generate_plan(prompt: str, schema: type[SchemaT], to_plan: Callable[[SchemaT], dict]) -> tuple[dict, str]:
    """One LLM call, then `to_plan` (code). The model is asked again only if its answer has no
    usable positions, and at most once. Returns (plan, provider name)."""
    output, provider = get_router().generate(prompt, schema)
    try:
        return to_plan(output), provider
    except advice_plan.UnusableAdviceError as exc:
        output, provider = get_router().generate(prompt + RETRY_NOTE.format(problem=exc), schema)
        return to_plan(output), provider
