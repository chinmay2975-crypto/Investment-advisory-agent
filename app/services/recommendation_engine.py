"""Prompts for every suggestion the system makes: advice, goal-based recommendations, refinement
and scenarios. All of them share one context block (market, investor, goal, portfolio, current
holdings, verified candidates) and differ only in the final instructions, so every pipeline is
position-level and picks from the same verified instruments.

Prompts are kept compact on purpose: one-line rows, capped context, word limits on the answer.
"""

CONTEXT_TEMPLATE = """You are an investment information assistant. Produce a specific, position-level portfolio
suggestion for this investor. It is general information, not licensed advice. Amounts are in {currency}.

MARKET: {country_name}; benchmark {benchmark_name}; risk-free rate {risk_free_rate:.2%}
Tax rules ({tax_as_of}): {tax_summary}
Tax-advantaged accounts: {accounts}

INVESTOR: {investor_line}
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
"""

POSITION_RULES = """- positions: one entry for EVERY current holding (target_weight 0 means sell it all) plus any
  candidates you add. Use only tickers listed above, written exactly. target_weight is a percent of the
  whole portfolio and all weights must sum to 100. Aim for {min_positions}-10 positions above 0. Fill the
  guideline's bond share with bond funds; use a cash-like fund only for a small liquidity reserve."""

ADVICE_INSTRUCTIONS = """
INSTRUCTIONS
{position_rules} Keep any
  single stock at or below {stock_cap}% and the asset mix close to the guideline unless the goal justifies otherwise.
- reason: ONE sentence, at most 25 words, specific to that instrument and citing a number shown above.
  Do not sell a holding only because of one weak year; say what replaces it.
- what: 1-2 sentences naming the main moves by ticker.
- why: at most 90 words, tied to the profile, goal and portfolio figures above.
- expected_behavior: at most 50 words; an estimate, not a guarantee.
- goal_probability: 0.0-1.0 estimate of meeting the goal (0.5 if no goal).
- risks: 3-4 short, specific items (include currency risk for any non-{currency} exposure).
"""

REFINEMENT_INSTRUCTIONS = """
PREVIOUS SUGGESTION (turn {prior_turn}) -- start from this and change only what the request requires
- Summary: {prior_what}
- Positions (ticker target%): {prior_positions}

CONSTRAINTS FROM THIS CONVERSATION (all must still hold, not just the newest)
- Exclusions: {exclusions}
- Tilts: {tilts}
- Other: {other}

THE INVESTOR NOW ASKS: "{user_message}"

INSTRUCTIONS
{position_rules} Keep any
  single stock at or below {stock_cap}% unless the investor explicitly asks otherwise.
- Apply the request and every constraint. An excluded instrument gets target_weight 0. If the investor
  asks for something that is not in CURRENT HOLDINGS or CANDIDATES, do not invent a ticker: use the
  closest listed alternative and say so in `why`.
- reason: ONE sentence, at most 25 words; for changed positions say how the request changed them.
- what: 1-2 sentences naming what changed versus the previous suggestion, by ticker.
- why: at most 90 words. expected_behavior: at most 50 words; an estimate, not a guarantee.
- goal_probability: 0.0-1.0 estimate. risks: 3-4 short, specific items.
"""

SCENARIO_INSTRUCTIONS = """
INSTRUCTIONS
Produce THREE alternative portfolios for the same investor and goal, so they can be compared:
- conservative: asset mix near {conservative_mix}; no single stock above {conservative_cap}%.
- balanced: asset mix near {balanced_mix}; no single stock above {balanced_cap}%.
- aggressive: asset mix near {aggressive_mix}; no single stock above {aggressive_cap}%.
The three must differ meaningfully in bond/cash share and in how much single-stock risk they take.
For EACH of the three:
{position_rules}
- reason: ONE sentence, at most 15 words, specific to that instrument.
- what: one sentence naming the main moves by ticker.
- why: at most 45 words. expected_behavior: at most 30 words; an estimate, not a guarantee.
- goal_probability: 0.0-1.0 estimate. risks: 2-3 short items.
"""

STOCK_CAP = {"Conservative": 10, "Balanced": 15, "Aggressive": 20}
MAX_CONTEXT_DOCS = 5
MAX_CONTEXT_CHARS = 280


# --------------------------------------------------------------------------- sections
def _goal_section(goal: dict | None, goal_analysis: dict | None) -> str:
    if not goal:
        return "- No specific goal selected; plan for long-term growth suited to this profile.\n"
    lines = (
        f"- {goal.get('category')}: reach {goal.get('target_amount')} by {str(goal.get('target_date'))[:10]}, "
        f"{goal.get('current_amount')} saved so far\n"
    )
    if goal_analysis:
        lines += (
            f"- Contribution: {goal.get('contribution_amount')} per {goal.get('contribution_cadence')}\n"
            f"- Required annual return to meet goal: {goal_analysis['required_annual_return']:.4f}\n"
            f"- Projected value at {goal_analysis['assumed_annual_return']:.4f} assumed return: "
            f"{goal_analysis['projected_value']:.2f}\n"
            f"- Contributions currently sufficient: {goal_analysis['is_sufficient']}\n"
        )
    else:
        lines += "- No contribution plan set; goal sufficiency not computed.\n"
    return lines


def _pct(value, signed: bool = False) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.0%}" if signed else f"{value:.0%}"


def _num(value) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def _rounded(weights: dict) -> str:
    return ", ".join(f"{k} {v:.0%}" for k, v in sorted(weights.items(), key=lambda kv: kv[1], reverse=True))


def _mix(allocation: dict) -> str:
    return ", ".join(f"{k} {v}%" for k, v in allocation.items())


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


def _context_section(context_docs: list[dict]) -> str:
    docs = _distinct_docs(context_docs or [])
    if not docs:
        return "- No market context retrieved."
    return "\n".join(
        f"- [{doc['metadata'].get('category', 'unknown')} | {doc['metadata'].get('source', 'unknown')} "
        f"| as of {doc['metadata'].get('as_of', 'unknown')}] {doc['text'][:MAX_CONTEXT_CHARS]}"
        for doc in docs
    )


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


# --------------------------------------------------------------------------- shared context
def _context(ctx: dict, investor_line: str) -> str:
    """`ctx` is the prepared suggestion context (see app.services.suggestion_context): profile, goal,
    goal_analysis, country_context, portfolio_analysis, holding_diagnostics, candidates, context_docs."""
    profile, country = ctx["profile"], ctx["country_context"]
    analysis = ctx.get("portfolio_analysis")
    diagnostics = ctx.get("holding_diagnostics") or []
    return CONTEXT_TEMPLATE.format(
        country_name=country["name"],
        currency=country["currency"],
        benchmark_name=country["benchmark_name"],
        risk_free_rate=country["risk_free_rate"],
        tax_as_of=country["tax_as_of"],
        tax_summary=" ".join(country["tax_summary"]),
        accounts=", ".join(country["tax_advantaged_accounts"]),
        investor_line=investor_line,
        preferences=profile.get("preferences") or "none",
        restrictions=profile.get("restrictions") or "none",
        goal_section=_goal_section(ctx.get("goal"), ctx.get("goal_analysis")),
        portfolio_section=_portfolio_section(analysis, diagnostics),
        lookback=(analysis or {}).get("lookback", "1y"),
        holdings_section=_holdings_section(diagnostics),
        candidates_section=_candidates_section(ctx.get("candidates") or []),
        context_section=_context_section(ctx.get("context_docs") or []),
    )


def _position_rules(ctx: dict) -> str:
    has_holdings = bool((ctx.get("portfolio_analysis") or {}).get("holdings"))
    return POSITION_RULES.format(min_positions=4 if has_holdings else 5)


def _investor_line(profile: dict, default_allocation: dict) -> str:
    return (
        f"{profile.get('risk_cadence')} risk, {profile.get('horizon_years')}-year horizon. "
        f"Guideline mix for this risk level: {_mix(default_allocation)}."
    )


# --------------------------------------------------------------------------- prompts
def build_advice_prompt(ctx: dict) -> str:
    profile = ctx["profile"]
    return _context(ctx, _investor_line(profile, ctx["default_allocation"])) + ADVICE_INSTRUCTIONS.format(
        position_rules=_position_rules(ctx),
        stock_cap=STOCK_CAP.get(profile.get("risk_cadence") or "", 15),
        currency=ctx["country_context"]["currency"],
    )


def _prior_positions(prior: dict) -> str:
    positions = [p for p in prior.get("positions") or [] if (p.get("target_weight") or 0) > 0]
    if positions:
        return ", ".join(f"{p['ticker']} {p['target_weight']:g}" for p in positions)
    # suggestions made before positions existed only carry an asset mix and instrument names
    return f"not position-level; mix {prior.get('target_allocation')}, instruments {prior.get('suggested_instruments')}"


def build_refinement_prompt(ctx: dict, prior_recommendation: dict, active_constraints: dict, user_message: str, turn_number: int) -> str:
    profile = ctx["profile"]
    return _context(ctx, _investor_line(profile, ctx["default_allocation"])) + REFINEMENT_INSTRUCTIONS.format(
        prior_turn=turn_number - 1 if turn_number > 1 else 1,
        prior_what=prior_recommendation.get("what"),
        prior_positions=_prior_positions(prior_recommendation),
        exclusions=active_constraints.get("exclusions") or "none",
        tilts=active_constraints.get("tilts") or "none",
        other=active_constraints.get("other") or "none",
        user_message=user_message.replace('"', "'"),
        position_rules=_position_rules(ctx),
        stock_cap=STOCK_CAP.get(profile.get("risk_cadence") or "", 15),
    )


def build_scenario_prompt(ctx: dict, allocations: dict[str, dict]) -> str:
    """`allocations` maps Conservative/Balanced/Aggressive to their guideline mixes."""
    profile = ctx["profile"]
    investor_line = (
        f"{profile.get('horizon_years')}-year horizon; usual risk level {profile.get('risk_cadence')} "
        "(three risk levels are requested below)."
    )
    return _context(ctx, investor_line) + SCENARIO_INSTRUCTIONS.format(
        conservative_mix=_mix(allocations["Conservative"]),
        balanced_mix=_mix(allocations["Balanced"]),
        aggressive_mix=_mix(allocations["Aggressive"]),
        conservative_cap=STOCK_CAP["Conservative"],
        balanced_cap=STOCK_CAP["Balanced"],
        aggressive_cap=STOCK_CAP["Aggressive"],
        position_rules=_position_rules(ctx),
    )
