from app.agents import common
from app.agents.scenario.state import ScenarioState
from app.schemas.recommendation import ScenarioOutput
from app.services import advice_plan
from app.services.allocation import get_default_allocation
from app.services.recommendation_engine import build_scenario_prompt

VARIANTS = ["conservative", "balanced", "aggressive"]
VARIANT_RISK_CADENCE = {
    "conservative": "Conservative",
    "balanced": "Balanced",
    "aggressive": "Aggressive",
}
# The widest candidate list, so all three variants choose from the same verified instruments.
SCREEN_RISK = "Aggressive"


def prepare_node(state: ScenarioState) -> dict:
    """Portfolio analysis, country conventions, market context and verified candidates (no LLM)."""
    return {"context": common.prepare_context(state["initial"], screen_risk=SCREEN_RISK)}


def generate_node(state: ScenarioState) -> dict:
    """One LLM call returns all three variants; each is then validated and turned into a plan in code."""
    ctx = state["context"]
    allocations = {cadence: get_default_allocation(cadence) for cadence in VARIANT_RISK_CADENCE.values()}
    prompt = build_scenario_prompt(ctx, allocations)

    def to_plans(output: ScenarioOutput) -> dict:
        plans = {}
        for variant in VARIANTS:
            try:
                plans[variant] = common.build_plan(ctx, getattr(output, variant).model_dump())
            except advice_plan.UnusableAdviceError as exc:
                raise advice_plan.UnusableAdviceError(f"The {variant} portfolio had no usable positions. {exc}") from exc
        return plans

    plans, provider = common.generate_plan(prompt, ScenarioOutput, to_plans)
    return {**plans, "llm_provider": provider}
