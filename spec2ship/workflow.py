from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from .nodes import (
    approval_decision,
    generate_design,
    has_errors,
    human_approve_design,
    implementation_plan,
    parse_requirement,
    prepare_environment,
)
from .state import Spec2ShipState


def build_graph():
    graph = StateGraph(Spec2ShipState)

    graph.add_node("parse_requirement", parse_requirement)
    graph.add_node("generate_design", generate_design)
    graph.add_node("human_approve_design", human_approve_design)
    graph.add_node("prepare_environment", prepare_environment)
    graph.add_node("implementation_plan", implementation_plan)

    graph.add_edge(START, "parse_requirement")
    graph.add_conditional_edges(
        "parse_requirement",
        lambda state: "error" if has_errors(state) else "ok",
        {"error": END, "ok": "generate_design"},
    )
    graph.add_conditional_edges(
        "generate_design",
        approval_decision,
        {"approved": "human_approve_design", "draft": END},
    )
    graph.add_conditional_edges(
        "human_approve_design",
        approval_decision,
        {"approved": "prepare_environment", "draft": END},
    )
    graph.add_edge("prepare_environment", "implementation_plan")
    graph.add_edge("implementation_plan", END)

    return graph.compile()
