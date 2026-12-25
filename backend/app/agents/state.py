"""Shared LangGraph state and per-request runtime."""

from __future__ import annotations

from dataclasses import dataclass
from operator import add
from typing import TYPE_CHECKING, Annotated, Any, TypedDict

if TYPE_CHECKING:
    from langchain_core.tools import StructuredTool

    from backend.app.agents.llm import LlmClient
    from backend.app.services.context import RequestContext


class ToolCall(TypedDict):
    """A tool invocation requested by an agent."""

    id: str
    name: str
    args: dict[str, Any]


class ToolResult(TypedDict):
    """Outcome of a tool call. Exactly one of ``data`` and ``error`` is set."""

    id: str
    agent: str
    name: str
    args: dict[str, Any]
    data: Any
    error: str | None


class AgentState(TypedDict, total=False):
    """State passed between nodes. ``Annotated[..., add]`` fields accumulate."""

    # Request
    user_message: str
    user_context: dict[str, Any]
    organization_id: int
    conversation_history: list[dict[str, Any]]
    mode: str  # "demo" or "llm"; an LLM outage downgrades the request to "demo"

    # Routing
    detected_intents: list[str]
    parameters: dict[str, Any]
    selected_agents: list[str]
    completed_agents: Annotated[list[str], add]
    active_agent: str | None
    steps: int

    # Work
    tool_calls: list[ToolCall]
    tool_results: Annotated[list[ToolResult], add]
    agent_messages: dict[str, list[Any]]
    findings: Annotated[list[dict[str, str]], add]
    tables: Annotated[list[dict[str, Any]], add]
    charts: Annotated[list[dict[str, Any]], add]
    downloads: Annotated[list[dict[str, Any]], add]
    pending_approvals: list[dict[str, Any]]

    # Outcome
    errors: Annotated[list[str], add]
    warnings: Annotated[list[str], add]
    trace: Annotated[list[dict[str, Any]], add]
    final_response: str


@dataclass
class AgentRuntime:
    """Request-scoped dependencies. Kept out of the state: they are not data."""

    ctx: RequestContext
    tools: dict[str, StructuredTool]
    llm: LlmClient | None
    max_steps: int


def runtime_of(config: dict) -> AgentRuntime:
    """Extract the runtime from a LangGraph config."""
    return config["configurable"]["runtime"]


def trace(node: str, detail: str, **facts: Any) -> list[dict[str, Any]]:
    """One entry for the execution trace shown in the UI.

    ``facts`` may hold ``agent``, ``tool``, ``records``, ``status`` and ``ms``. Prompts, model
    reasoning and credentials never belong here.
    """
    return [{"node": node, "detail": detail, **facts}]
