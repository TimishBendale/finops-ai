"""Common behaviour of the specialist agents.

An agent node is visited repeatedly: first it requests tools, then the
``tool_execution`` node runs them, then the agent turns results into findings.
Demo mode plans with rules; LLM mode lets the model choose tools. Tables, charts
and the reference text are rendered from tool results in both modes.
"""

from __future__ import annotations

import json
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date
from typing import Any, ClassVar

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig

from backend.app.agents.demo_mode import agents_for
from backend.app.agents.llm import LlmUnavailable, message_text
from backend.app.agents.prompts import GUARDRAILS, wrap_untrusted
from backend.app.agents.state import AgentRuntime, AgentState, ToolCall, ToolResult, runtime_of, trace

MAX_LLM_TOOL_ROUNDS = 4
_PRIVATE_KEYS = {"email", "phone", "billing_address", "contact_email", "postal_code"}


@dataclass
class Rendered:
    """Presentation of one tool result."""

    text: str
    tables: list[dict[str, Any]] = field(default_factory=list)
    charts: list[dict[str, Any]] = field(default_factory=list)
    downloads: list[dict[str, Any]] = field(default_factory=list)


def call(name: str, **args: Any) -> ToolCall:
    """Create a tool call."""
    return {"id": uuid.uuid4().hex[:12], "name": name, "args": args}


def table(title: str, rows: list[dict], columns: dict[str, str], money: list[str] | None = None) -> dict:
    """Table specification rendered by the frontend."""
    return {
        "title": title,
        "columns": columns,
        "money": money or [],
        "rows": [{key: row.get(key) for key in columns} for row in rows],
    }


def chart(kind: str, title: str, rows: list[dict], x: str, series: dict[str, str]) -> dict:
    """Chart specification rendered by the frontend."""
    keys = [x, *series]
    return {
        "kind": kind,
        "title": title,
        "x": x,
        "series": series,
        "rows": [{key: row.get(key) for key in keys} for row in rows],
    }


def day(value: str | date) -> str:
    """Format an ISO date for prose."""
    return f"{date.fromisoformat(str(value)):%d %b %Y}"


def span(data: dict) -> str:
    """Format ``start``/``end`` of a tool result."""
    return f"{day(data['start'])} to {day(data['end'])}"


def minimise(value: Any, max_rows: int = 15) -> Any:
    """Reduce what leaves the machine: drop contact details and truncate lists."""
    if isinstance(value, dict):
        return {k: minimise(v, max_rows) for k, v in value.items() if k not in _PRIVATE_KEYS | {"series"}}
    if isinstance(value, list):
        return [minimise(v, max_rows) for v in value[:max_rows]]
    return value


class SpecialistAgent(ABC):
    """Base class for the five specialists."""

    name: ClassVar[str]
    title: ClassVar[str]
    description: ClassVar[str]
    prompt: ClassVar[str]
    tools: ClassVar[tuple[str, ...]]

    @abstractmethod
    def plan(self, intents: list[str], params: dict[str, Any]) -> list[ToolCall]:
        """Deterministic tool selection for Demo Mode."""

    @abstractmethod
    def render(self, tool: str, data: dict[str, Any], money) -> Rendered:
        """Describe a tool result; ``money`` formats amounts in the org currency."""

    # -- graph node ----------------------------------------------------------
    def __call__(self, state: AgentState, config: RunnableConfig) -> dict:
        """LangGraph node entry point."""
        runtime = runtime_of(config)
        steps = {"steps": state.get("steps", 0) + 1}
        results = [r for r in state.get("tool_results", []) if r["agent"] == self.name]
        if state["mode"] == "llm" and runtime.llm is not None:
            try:
                return steps | self._run_llm(state, runtime, results)
            except LlmUnavailable as exc:
                # Degrade openly: keep results so far and continue with rules.
                # The rules may route differently from the LLM, so add their agents.
                planned = [*state["selected_agents"], *agents_for(state["detected_intents"])]
                return steps | {
                    "mode": "demo",
                    "selected_agents": list(dict.fromkeys(planned)),
                    "warnings": [f"{exc} This answer was produced by the rule-based engine instead."],
                    **(self._finish(results, runtime) if results else self._request(self._plan(state))),
                }
        if not results:
            calls = self._plan(state)
            if calls:
                return steps | self._request(calls)
        return steps | self._finish(results, runtime)

    def _plan(self, state: AgentState) -> list[ToolCall]:
        return self.plan(state["detected_intents"], state["parameters"])

    def _request(self, calls: list[ToolCall]) -> dict:
        names = ", ".join(c["name"] for c in calls)
        return {"tool_calls": calls, "trace": trace(self.name, f"Requested {names}")}

    def _finish(self, results: list[ToolResult], runtime: AgentRuntime, text: str | None = None) -> dict:
        """Turn tool results into findings and mark this agent as done."""
        rendered = [self.render(r["name"], r["data"], runtime.ctx.format_money) for r in results if r["error"] is None]
        errors = list(dict.fromkeys(r["error"] for r in results if r["error"]))
        reference = "\n\n".join(r.text for r in rendered if r.text)
        findings = []
        if text or reference:
            findings = [{"agent": self.name, "title": self.title, "text": text or reference, "reference": reference}]
        return {
            "tool_calls": [],
            "completed_agents": [self.name],
            "findings": findings,
            "tables": [t for r in rendered for t in r.tables if t["rows"]],
            "charts": [c for r in rendered for c in r.charts if c["rows"]],
            "downloads": [d for r in rendered for d in r.downloads],
            "errors": errors,
            "trace": trace(self.name, "Completed analysis" if not errors else "Finished with errors"),
        }

    # -- LLM mode --------------------------------------------------------------
    def _run_llm(self, state: AgentState, runtime: AgentRuntime, results: list[ToolResult]) -> dict:
        all_messages = dict(state.get("agent_messages") or {})
        messages = list(all_messages.get(self.name, []))
        if not messages:
            history = "\n".join(
                f"{m['sender']}: {m['content'][:500]}" for m in state.get("conversation_history", [])[-4:]
            )
            request = state["user_message"]
            if history:
                request = f"Earlier conversation:\n{wrap_untrusted(history)}\n\nCurrent request: {request}"
            messages = [
                SystemMessage(f"{self.prompt}\n\nToday is {date.today():%Y-%m-%d}.\n\n{GUARDRAILS}"),
                HumanMessage(request),
            ]
        else:
            by_id = {r["id"]: r for r in results}
            for requested in getattr(messages[-1], "tool_calls", []):
                outcome = by_id.get(requested["id"])
                if outcome is None:
                    content = "Error: the tool was not executed."
                elif outcome["error"]:
                    content = f"Error: {outcome['error']}"
                else:
                    content = wrap_untrusted(json.dumps(minimise(outcome["data"]), ensure_ascii=False))
                messages.append(ToolMessage(content=content, tool_call_id=requested["id"]))
        rounds = sum(1 for m in messages if getattr(m, "tool_calls", None))
        tools = [runtime.tools[name] for name in self.tools] if rounds < MAX_LLM_TOOL_ROUNDS else None
        answer = runtime.llm.chat(messages, tools)
        messages.append(answer)
        all_messages[self.name] = messages
        if getattr(answer, "tool_calls", None):
            calls: list[ToolCall] = [{"id": c["id"], "name": c["name"], "args": c["args"]} for c in answer.tool_calls]
            return {"agent_messages": all_messages, **self._request(calls)}
        return {"agent_messages": all_messages, **self._finish(results, runtime, message_text(answer))}
