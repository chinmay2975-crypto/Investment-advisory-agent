from datetime import datetime

from pydantic import BaseModel, ConfigDict


class RecommendationOutput(BaseModel):
    """Structured shape every LLM-generated recommendation must conform to.

    Keeps fact vs. assumption vs. prediction structurally separate rather
    than relying on prose, per the tech-stack doc's Recommendation Engine
    requirements.
    """

    what: str
    target_allocation: dict[str, float]
    suggested_instruments: list[str]
    why: str
    expected_behavior: str
    goal_probability: float
    risks: list[str]


class RecommendationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    investor_id: int
    goal_id: int | None
    status: str
    payload: dict
    llm_provider: str | None
    generated_at: datetime


class AdvicePosition(BaseModel):
    ticker: str
    target_weight: float  # percent of the whole portfolio, 0 = sell entirely
    reason: str


class AdviceOutput(BaseModel):
    """What the advice agent asks the LLM for: position-level weights and reasons. Everything
    derivable (asset-class totals, buy/sell actions, units and amounts) is computed in code
    afterwards, which keeps the response short and the numbers consistent."""

    what: str
    positions: list[AdvicePosition]
    why: str
    expected_behavior: str
    goal_probability: float
    risks: list[str]


class ScenarioOutput(BaseModel):
    """Three alternative portfolios from one LLM call (one prompt instead of three)."""

    conservative: AdviceOutput
    balanced: AdviceOutput
    aggressive: AdviceOutput
