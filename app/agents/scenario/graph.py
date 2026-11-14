from langgraph.graph import END, START, StateGraph

from app.agents.scenario.nodes import generate_node, prepare_node
from app.agents.scenario.state import ScenarioState


def build_scenario_graph():
    graph = StateGraph(ScenarioState)
    graph.add_node("prepare", prepare_node)
    graph.add_node("generate", generate_node)
    graph.add_edge(START, "prepare")
    graph.add_edge("prepare", "generate")
    graph.add_edge("generate", END)
    return graph.compile()


scenario_graph = build_scenario_graph()
