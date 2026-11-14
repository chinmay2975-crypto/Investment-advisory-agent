from typing import TypedDict


class RefinementState(TypedDict, total=False):
    initial: dict  # app.agents.common.initial_state(...)
    context: dict  # prepared suggestion context (analysis, candidates, country, market context)
    prior_recommendation: dict
    active_constraints: dict  # {"exclusions": [...], "tilts": [...], "other": [...]}
    user_message: str
    turn_number: int
    new_recommendation: dict
    llm_provider: str
