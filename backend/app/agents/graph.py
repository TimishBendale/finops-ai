"""The LangGraph workflow.

START -> validate_request -> classify_intent -> supervisor -> (specialist <-> tool_execution)*
      -> supervisor -> [human_approval] -> response_generation -> END
Any unrecoverable problem is routed to error_handler.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from functools import lru_cache
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from backend.app.agents import supervisor as sup
from backend.app.agents.state import AgentRuntime, AgentState


def timed(node: Callable[..., dict]) -> Callable[..., dict]:
    """Add the elapsed time to the trace entries of a node."""

    def run(state: AgentState, config: RunnableConfig) -> dict:
        started = time.perf_counter()
        update = node(state, config)
        elapsed = round((time.perf_counter() - started) * 1000)
        for entry in update.get("trace", []):
            entry.setdefault("ms", elapsed)
        return update

    return run


def _after_validation(state: AgentState) -> str:
    return "error_handler" if state.get("errors") else "classify_intent"


def _after_supervisor(state: AgentState) -> str:
    if state.get("active_agent"):
        return state["active_agent"]
    if state.get("errors") and not state.get("findings"):
        return "error_handler"
    return "human_approval" if sup.proposals_in(state) else "response_generation"


def _after_agent(state: AgentState) -> str:
    return "tool_execution" if state.get("tool_calls") else "supervisor"


@lru_cache
def build_graph() -> Any:
    """Compile the graph once; it is stateless and shared between requests."""
    graph = StateGraph(AgentState)
    graph.add_node("validate_request", timed(sup.validate_request))
    graph.add_node("classify_intent", timed(sup.classify_intent))
    graph.add_node("supervisor", timed(sup.supervise))
    graph.add_node("tool_execution", timed(sup.execute_tools))
    graph.add_node("human_approval", timed(sup.request_approval))
    graph.add_node("response_generation", timed(sup.generate_response))
    graph.add_node("error_handler", timed(sup.handle_error))

    graph.add_edge(START, "validate_request")
    graph.add_conditional_edges("validate_request", _after_validation, ["classify_intent", "error_handler"])
    graph.add_edge("classify_intent", "supervisor")
    graph.add_conditional_edges(
        "supervisor",
        _after_supervisor,
        [*sup.AGENTS, "human_approval", "response_generation", "error_handler"],
    )
    for name, agent in sup.AGENTS.items():
        graph.add_node(name, timed(agent.__call__))
        graph.add_conditional_edges(name, _after_agent, ["tool_execution", "supervisor"])
    graph.add_conditional_edges("tool_execution", lambda state: state["active_agent"], list(sup.AGENTS))
    graph.add_edge("human_approval", "response_generation")
    graph.add_edge("response_generation", END)
    graph.add_edge("error_handler", END)
    return graph.compile()


def run_graph(message: str, history: list[dict[str, Any]], runtime: AgentRuntime) -> AgentState:
    """Execute the workflow for one user message."""
    user = runtime.ctx.user
    initial: AgentState = {
        "user_message": message,
        "user_context": {"user_id": user.id, "role": user.role},
        "organization_id": runtime.ctx.org_id,
        "conversation_history": history,
        "mode": "llm" if runtime.llm is not None else "demo",
        "pending_approvals": [],
    }
    # The supervisor stops at max_steps; the recursion limit is only a backstop.
    config = {"configurable": {"runtime": runtime}, "recursion_limit": runtime.max_steps * 3 + 20}
    return build_graph().invoke(initial, config)
