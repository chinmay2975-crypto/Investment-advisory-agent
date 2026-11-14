from typing import TypedDict


class AdviceState(TypedDict, total=False):
    profile: dict
    goal: dict | None
    goal_analysis: dict | None
    default_allocation: dict
    analysis_request: dict  # PortfolioAnalyzeRequest as a dict
    portfolio_analysis: dict | None  # PortfolioAnalyzeResponse as a dict
    country_code: str
    country_context: dict  # rendered generically into the prompt; never branched on
    context_docs: list[dict]
    holding_ages: dict  # ticker -> whole months held, when the purchase date is known
    screen_risk: str | None  # overrides the profile's risk level when sizing the candidate list
    mention_text: str | None  # free text whose named instruments are added to the candidates
    candidates: list[dict]  # screened instruments the model may add
    holding_diagnostics: list[dict]
    advice_output: dict  # raw AdviceOutput from the model
    advice_prompt: str
    recommendation: dict
    llm_provider: str
