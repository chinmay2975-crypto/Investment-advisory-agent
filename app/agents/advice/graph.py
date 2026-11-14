from langgraph.graph import END, START, StateGraph

from app.agents.advice.nodes import (
    analyze_portfolio_node,
    build_plan_node,
    generate_advice_node,
    load_country_context_node,
    retrieve_market_context_node,
    screen_instruments_node,
)
from app.agents.advice.state import AdviceState

# Ordered (node name, human-readable label) -- also drives the SSE stage events.
ADVICE_STAGES = [
    ("analyze_portfolio", "Analysing your portfolio"),
    ("load_country_context", "Loading country conventions"),
    ("retrieve_market_context", "Retrieving market context"),
    ("screen_instruments", "Screening instruments on live data"),
    ("generate_advice", "Generating suggestion"),
    ("build_plan", "Checking tickers and computing trades"),
]

_NODE_FUNCS = {
    "analyze_portfolio": analyze_portfolio_node,
    "load_country_context": load_country_context_node,
    "retrieve_market_context": retrieve_market_context_node,
    "screen_instruments": screen_instruments_node,
    "generate_advice": generate_advice_node,
    "build_plan": build_plan_node,
}


def build_advice_graph():
    graph = StateGraph(AdviceState)
    names = [name for name, _ in ADVICE_STAGES]
    for name in names:
        graph.add_node(name, _NODE_FUNCS[name])
    graph.add_edge(START, names[0])
    for current, following in zip(names, names[1:]):
        graph.add_edge(current, following)
    graph.add_edge(names[-1], END)
    return graph.compile()


advice_graph = build_advice_graph()
