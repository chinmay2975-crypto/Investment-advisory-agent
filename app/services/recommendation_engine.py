from app.llm.router import LLMRouter
from app.schemas.recommendation import RecommendationOutput

PROMPT_TEMPLATE = """You are an investment advisory assistant generating a structured recommendation.

INVESTOR PROFILE
- Risk cadence: {risk_cadence}
- Horizon: {horizon_years} years
- Preferences: {preferences}
- Restrictions: {restrictions}
- Default allocation template for this risk cadence: {default_allocation}

GOAL
- Category: {goal_category}
- Target amount: {target_amount}
- Current amount: {current_amount}
- Target date: {target_date}
{goal_analysis_section}
MARKET CONTEXT (retrieved, cite what you use and its source/date; do not treat as guaranteed future fact)
{context_section}

INSTRUCTIONS
Respond with a structured recommendation. Keep these strictly separate:
- `what`: the concrete recommended action — a short summary plus target_allocation (percentages by asset class) and suggested_instruments (specific funds/ETFs/tickers).
- `why`: the rationale, grounded in the investor profile, goal, and the market context above.
- `expected_behavior`: how this recommendation is expected to behave (an estimate/projection, not a guarantee).
- `goal_probability`: your estimated probability (0.0-1.0) that this recommendation meets the goal by the target date.
- `risks`: a list of specific risks or caveats, including anything from the market context that could invalidate the assumptions above.
Do not blend rationale, prediction, or fact into `what` — keep it purely the recommended action.
"""


def _grounding_sections(
    profile: dict,
    goal: dict,
    goal_analysis: dict | None,
    context_docs: list[dict],
) -> tuple[str, str]:
    if goal_analysis:
        goal_analysis_section = (
            f"- Contribution: {goal['contribution_amount']} per {goal.get('contribution_cadence')}\n"
            f"- Required annual return to meet goal: {goal_analysis['required_annual_return']:.4f}\n"
            f"- Projected value at {goal_analysis['assumed_annual_return']:.4f} assumed return: "
            f"{goal_analysis['projected_value']:.2f}\n"
            f"- Contributions currently sufficient: {goal_analysis['is_sufficient']}\n"
        )
    else:
        goal_analysis_section = "- No contribution plan set; goal sufficiency not computed.\n"

    if context_docs:
        context_section = "\n".join(
            f"- [{doc['metadata'].get('category', 'unknown')} | {doc['metadata'].get('source', 'unknown')} "
            f"| as of {doc['metadata'].get('as_of', 'unknown')}] {doc['text']}"
            for doc in context_docs
        )
    else:
        context_section = "- No market context retrieved."

    return goal_analysis_section, context_section


def build_prompt(
    profile: dict,
    goal: dict,
    goal_analysis: dict | None,
    context_docs: list[dict],
    default_allocation: dict,
) -> str:
    goal_analysis_section, context_section = _grounding_sections(profile, goal, goal_analysis, context_docs)

    return PROMPT_TEMPLATE.format(
        risk_cadence=profile.get("risk_cadence"),
        horizon_years=profile.get("horizon_years"),
        preferences=profile.get("preferences") or {},
        restrictions=profile.get("restrictions") or {},
        default_allocation=default_allocation,
        goal_category=goal.get("category"),
        target_amount=goal.get("target_amount"),
        current_amount=goal.get("current_amount"),
        target_date=goal.get("target_date"),
        goal_analysis_section=goal_analysis_section,
        context_section=context_section,
    )


REFINEMENT_TEMPLATE = """You are an investment advisory assistant refining a previous structured recommendation
based on the investor's follow-up request.

INVESTOR PROFILE
- Risk cadence: {risk_cadence}
- Horizon: {horizon_years} years
- Preferences: {preferences}
- Restrictions: {restrictions}
- Default allocation template for this risk cadence: {default_allocation}

GOAL
- Category: {goal_category}
- Target amount: {target_amount}
- Current amount: {current_amount}
- Target date: {target_date}
{goal_analysis_section}
MARKET CONTEXT (retrieved, cite what you use and its source/date; do not treat as guaranteed future fact)
{context_section}

PRIOR RECOMMENDATION (turn {prior_turn_number})
- What: {prior_what}
- Target allocation: {prior_allocation}
- Instruments: {prior_instruments}

ACTIVE CONSTRAINTS FROM THIS CONVERSATION (must all still be honored, not just the newest one)
- Exclusions: {exclusions}
- Tilts: {tilts}
- Other: {other}

USER'S NEW REFINEMENT REQUEST
"{user_message}"

INSTRUCTIONS
Produce an updated structured recommendation that satisfies ALL active constraints above plus the
new request, while staying grounded in the same investor profile, goal, and market context. Keep
these strictly separate:
- `what`: the concrete recommended action — a short summary plus target_allocation (percentages by
  asset class) and suggested_instruments (specific funds/ETFs/tickers).
- `why`: the rationale, grounded in the investor profile, goal, market context, and how this
  addresses the refinement request without dropping earlier constraints.
- `expected_behavior`: how this recommendation is expected to behave (an estimate/projection, not a
  guarantee).
- `goal_probability`: your estimated probability (0.0-1.0) that this recommendation meets the goal
  by the target date.
- `risks`: a list of specific risks or caveats.
Do not blend rationale, prediction, or fact into `what` — keep it purely the recommended action.
"""


def build_refinement_prompt(
    profile: dict,
    goal: dict,
    goal_analysis: dict | None,
    context_docs: list[dict],
    default_allocation: dict,
    prior_recommendation: dict,
    active_constraints: dict,
    user_message: str,
    turn_number: int,
) -> str:
    goal_analysis_section, context_section = _grounding_sections(profile, goal, goal_analysis, context_docs)

    return REFINEMENT_TEMPLATE.format(
        risk_cadence=profile.get("risk_cadence"),
        horizon_years=profile.get("horizon_years"),
        preferences=profile.get("preferences") or {},
        restrictions=profile.get("restrictions") or {},
        default_allocation=default_allocation,
        goal_category=goal.get("category"),
        target_amount=goal.get("target_amount"),
        current_amount=goal.get("current_amount"),
        target_date=goal.get("target_date"),
        goal_analysis_section=goal_analysis_section,
        context_section=context_section,
        prior_turn_number=turn_number - 1 if turn_number > 1 else 1,
        prior_what=prior_recommendation.get("what"),
        prior_allocation=prior_recommendation.get("target_allocation"),
        prior_instruments=prior_recommendation.get("suggested_instruments"),
        exclusions=active_constraints.get("exclusions") or [],
        tilts=active_constraints.get("tilts") or [],
        other=active_constraints.get("other") or [],
        user_message=user_message,
    )


def generate_recommendation(prompt: str, router: LLMRouter) -> tuple[RecommendationOutput, str]:
    return router.generate(prompt, RecommendationOutput)


ADVICE_TEMPLATE = """You are an investment information assistant. Produce a specific, position-level portfolio
suggestion for this investor. It is general information, not licensed advice. Amounts are in {currency}.

MARKET: {country_name}; benchmark {benchmark_name}; risk-free rate {risk_free_rate:.2%}
Tax rules ({tax_as_of}): {tax_summary}
Tax-advantaged accounts: {accounts}

INVESTOR: {risk_cadence} risk, {horizon_years}-year horizon. Guideline mix for this risk level: {default_allocation}.
Preferences: {preferences}. Restrictions: {restrictions}.

GOAL
{goal_section}
PORTFOLIO
{portfolio_section}
CURRENT HOLDINGS (ticker | name | sector | weight | {lookback} return | gain on cost | tax term)
{holdings_section}

CANDIDATES YOU MAY ADD (ticker | name | type | 1y return | volatility) -- verified against live prices,
screened from a curated list by 1-year return per unit of risk
{candidates_section}

RECENT MARKET CONTEXT (not guaranteed fact)
{context_section}

INSTRUCTIONS
- positions: one entry for EVERY current holding (target_weight 0 means sell it all) plus any
  candidates you add. Use only tickers listed above, written exactly. target_weight is a percent of the
  whole portfolio and all weights must sum to 100. Aim for {min_positions}-10 positions above 0, no
  single stock above {stock_cap}%, and an asset mix close to the guideline unless the goal justifies otherwise.
- reason: ONE sentence, at most 25 words, specific to that instrument and citing a number shown above.
  Do not sell a holding only because of one weak year; say what replaces it.
- what: 1-2 sentences naming the main moves by ticker.
- why: at most 90 words, tied to the profile, goal and portfolio figures above.
- expected_behavior: at most 50 words; an estimate, not a guarantee.
- goal_probability: 0.0-1.0 estimate of meeting the goal (0.5 if no goal).
- risks: 3-4 short, specific items (include currency risk for any non-{currency} exposure).
"""

STOCK_CAP = {"Conservative": 10, "Balanced": 15, "Aggressive": 20}
MAX_CONTEXT_DOCS = 5
MAX_CONTEXT_CHARS = 280


def _goal_section(goal: dict | None, goal_analysis: dict | None) -> str:
    if not goal:
        return "- No specific goal selected; plan for long-term growth suited to this profile.\n"
    lines = (
        f"- {goal.get('category')}: reach {goal.get('target_amount')} by {str(goal.get('target_date'))[:10]}, "
        f"{goal.get('current_amount')} saved so far\n"
    )
    goal_analysis_section, _ = _grounding_sections({}, goal, goal_analysis, [])
    return lines + goal_analysis_section


def _pct(value, signed: bool = False) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.0%}" if signed else f"{value:.0%}"


def _portfolio_section(analysis: dict | None, diagnostics: list[dict]) -> str:
    if not analysis or not analysis.get("holdings"):
        return "- No current holdings: build a new portfolio from the candidates.\n"
    by_class: dict[str, float] = {}
    for d in diagnostics:  # asset classes from the curated universe (a gold ETF is gold, not "stocks")
        by_class[d["asset_class"]] = by_class.get(d["asset_class"], 0) + d["weight"] / 100
    lines = [
        f"- Total value {analysis['total_value_base']:,.0f} {analysis['base_currency']}; "
        f"by asset class {_rounded(by_class or analysis['allocation_by_asset_class'])}"
    ]
    metrics = analysis.get("combined_metrics")
    if metrics:
        lines.append(
            f"- {analysis['lookback']} return {_pct(metrics['total_return'], True)} vs {metrics['benchmark_name']} "
            f"{_pct(metrics['benchmark_total_return'], True)}; volatility {_pct(metrics['annualized_volatility'])}; "
            f"Sharpe {_num(metrics['sharpe_ratio'])}; max drawdown {_pct(metrics['max_drawdown'])}"
        )
    concentration = analysis.get("concentration")
    if concentration:
        lines.append(
            f"- Largest position {concentration['largest_position_ticker']} at "
            f"{_pct(concentration['largest_position_weight'])}; about {concentration['effective_holdings']:.1f} effective holdings"
        )
    return "\n".join(lines) + "\n"


def _num(value) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def _rounded(weights: dict) -> str:
    return ", ".join(f"{k} {v:.0%}" for k, v in sorted(weights.items(), key=lambda kv: kv[1], reverse=True))


def _distinct_docs(docs: list[dict]) -> list[dict]:
    """Daily index closes for the same index are near-duplicates: keep the most recent of each,
    so the context budget goes to different facts."""
    latest: dict[tuple, dict] = {}
    for doc in docs:
        meta = doc.get("metadata") or {}
        subject = doc["text"].split(" closed at")[0] if " closed at" in doc["text"] else doc["text"]
        key = (meta.get("category"), subject)
        if key not in latest or str(meta.get("as_of", "")) > str((latest[key].get("metadata") or {}).get("as_of", "")):
            latest[key] = doc
    return list(latest.values())[:MAX_CONTEXT_DOCS]


def _holdings_section(diagnostics: list[dict]) -> str:
    if not diagnostics:
        return "- none"
    return "\n".join(
        f"{d['ticker']} | {(d.get('name') or '')[:28]} | {d.get('sector') or 'n/a'} | {d['weight']:.1f}% | "
        f"{_pct(d.get('period_return'), True)} | {_pct(d.get('gain_pct'), True)} | {d.get('tax_term') or 'n/a'}"
        for d in diagnostics
    )


def _candidates_section(candidates: list[dict]) -> str:
    if not candidates:
        return "- none available today; work with the current holdings only"
    return "\n".join(
        f"{c['ticker']} | {c['name'][:34]} | {c['category']} | "
        # cash-like funds pay their income out, so a price return near zero would mislead
        f"{'pays about the risk-free rate' if c['asset_class'] == 'cash' else _pct(c['return_1y'], True)} | {_pct(c['volatility'])}"
        for c in candidates
    )


def build_advice_prompt(
    profile: dict,
    goal: dict | None,
    goal_analysis: dict | None,
    context_docs: list[dict],
    default_allocation: dict,
    country_context: dict,
    portfolio_analysis: dict | None,
    holding_diagnostics: list[dict] | None = None,
    candidates: list[dict] | None = None,
) -> str:
    docs = [{**doc, "text": doc["text"][:MAX_CONTEXT_CHARS]} for doc in _distinct_docs(context_docs or [])]
    _, context_section = _grounding_sections(profile, goal or {}, None, docs)
    has_holdings = bool(portfolio_analysis and portfolio_analysis.get("holdings"))
    return ADVICE_TEMPLATE.format(
        country_name=country_context["name"],
        currency=country_context["currency"],
        benchmark_name=country_context["benchmark_name"],
        risk_free_rate=country_context["risk_free_rate"],
        tax_as_of=country_context["tax_as_of"],
        tax_summary=" ".join(country_context["tax_summary"]),
        accounts=", ".join(country_context["tax_advantaged_accounts"]),
        risk_cadence=profile.get("risk_cadence"),
        horizon_years=profile.get("horizon_years"),
        preferences=profile.get("preferences") or "none",
        restrictions=profile.get("restrictions") or "none",
        default_allocation=", ".join(f"{k} {v}%" for k, v in default_allocation.items()),
        goal_section=_goal_section(goal, goal_analysis),
        portfolio_section=_portfolio_section(portfolio_analysis, holding_diagnostics or []),
        lookback=(portfolio_analysis or {}).get("lookback", "1y"),
        holdings_section=_holdings_section(holding_diagnostics or []),
        candidates_section=_candidates_section(candidates or []),
        context_section=context_section,
        min_positions=4 if has_holdings else 5,
        stock_cap=STOCK_CAP.get(profile.get("risk_cadence") or "", 15),
    )
