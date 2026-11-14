from typing import TypedDict


class ScenarioState(TypedDict, total=False):
    initial: dict  # app.agents.common.initial_state(...)
    context: dict  # prepared suggestion context shared by all three variants
    conservative: dict  # finished plans (recommendation payloads)
    balanced: dict
    aggressive: dict
    llm_provider: str
