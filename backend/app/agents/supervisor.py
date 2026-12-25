"""Agent 1: the supervisor. Validates, routes, coordinates and answers."""

from __future__ import annotations

import logging
import re
import time
from datetime import timedelta
from typing import Any, Literal

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, Field

from backend.app.agents import demo_mode
from backend.app.agents.anomaly_detection import AnomalyAgent
from backend.app.agents.base import SpecialistAgent
from backend.app.agents.cash_flow import CashFlowAgent
from backend.app.agents.evidence import record_count
from backend.app.agents.llm import LlmUnavailable, message_text
from backend.app.agents.overdue import OverdueAgent
from backend.app.agents.prompts import GUARDRAILS, RESPONSE_PROMPT, SUPERVISOR_PROMPT, wrap_untrusted
from backend.app.agents.reconciliation import ReconciliationAgent
from backend.app.agents.reporting import ReportingAgent
from backend.app.agents.state import AgentState, runtime_of, trace
from backend.app.core.errors import AppError
from backend.app.core.permissions import Permission
from backend.app.models import PendingApproval
from backend.app.models.enums import ApprovalAction, ApprovalStatus, ReconciliationStatus
from backend.app.repositories import CustomerRepository
from backend.app.repositories.finance import ApprovalRepository
from backend.app.utils.dates import utcnow
from backend.app.utils.text import clean_text

logger = logging.getLogger("finops.agents")

AGENTS: dict[str, SpecialistAgent] = {
    agent.name: agent
    for agent in (ReportingAgent(), OverdueAgent(), CashFlowAgent(), AnomalyAgent(), ReconciliationAgent())
}
AgentName = Literal["reporting_agent", "overdue_agent", "cash_flow_agent", "anomaly_agent", "reconciliation_agent"]
APPROVAL_LIFETIME = timedelta(days=7)

HELP = """I can answer questions about your organization's finances, for example:

- What is my total outstanding balance?
- Which invoices are overdue by more than 30 days?
- Which customer owes the most, and can you draft a reminder?
- Which invoices should I collect first, and which customers usually pay late?
- Predict my cash flow for the next 30 days. What if expenses increase by 20%?
- Find duplicate payments, or reconcile my bank transactions.
- Give me a complete financial summary."""
UNSUPPORTED = (
    "I can only help with this organization's financial data, and I did not recognise that request.\n\n" + HELP
)
READ_ONLY = (
    "I cannot create, change, send or approve anything from chat. Please use the matching page in the sidebar. "
    "I can analyse records and prepare reconciliation proposals for approval."
)


class RoutePlan(BaseModel):
    """Structured routing decision requested from the LLM."""

    agents: list[AgentName] = Field(max_length=5, description="Specialists to run, in order")


# ------------------------------------------------------------------- nodes ---
def validate_request(state: AgentState, config: RunnableConfig) -> dict:
    """Reject empty messages and users without AI access before doing any work."""
    runtime = runtime_of(config)
    message = clean_text(state.get("user_message"), 2000)
    errors = []
    if not message:
        errors.append("Please enter a question.")
    if not runtime.ctx.can(Permission.AI_USE):
        errors.append("Your role does not allow using the AI assistant.")
    return {
        "user_message": message,
        "steps": 0,
        "errors": errors,
        "trace": trace("validate_request", "Checked request"),
    }


def classify_intent(state: AgentState, config: RunnableConfig) -> dict:
    """Pick specialists: with the LLM when available, with rules otherwise."""
    runtime = runtime_of(config)
    ctx, message = runtime.ctx, state["user_message"]
    names = CustomerRepository(ctx.db, ctx.org_id).names()
    intents, agents, params = demo_mode.classify(message, names, state["conversation_history"])
    update: dict[str, Any] = {"detected_intents": intents, "parameters": params, "selected_agents": agents}
    how = "rules"
    if state["mode"] == "llm" and runtime.llm is not None and intents[0] != "write_request":
        roster = "\n".join(f"- {a.name}: {a.description}" for a in AGENTS.values())
        earlier = "\n".join(m["content"][:300] for m in state["conversation_history"][-2:])
        prompt = [
            SystemMessage(SUPERVISOR_PROMPT.format(agents=roster) + "\n\n" + GUARDRAILS),
            HumanMessage(f"Earlier conversation:\n{wrap_untrusted(earlier)}\n\nRequest: {message}"),
        ]
        try:
            plan = runtime.llm.structured(prompt, RoutePlan)
            update["selected_agents"] = list(dict.fromkeys(plan.agents))
            if plan.agents and intents[0] in ("unsupported", "help"):
                update["detected_intents"] = ["llm_routed"]
            elif not plan.agents and intents[0] != "help":
                update["detected_intents"] = ["unsupported"]
            how = "LLM"
        except LlmUnavailable as exc:
            update |= {
                "mode": "demo",
                "warnings": [f"{exc} This answer was produced by the rule-based engine instead."],
            }
    chosen = ", ".join(update["selected_agents"]) or "none"
    update["trace"] = trace(
        "classify_intent", f"Intent {', '.join(update['detected_intents'])} by {how}; agents: {chosen}"
    )
    return update


def supervise(state: AgentState, config: RunnableConfig) -> dict:
    """Choose the next specialist, or finish when all have reported."""
    steps = state["steps"] + 1
    if steps > runtime_of(config).max_steps:
        return {
            "steps": steps,
            "active_agent": None,
            "warnings": ["The request needed too many steps, so the answer may be incomplete."],
            "trace": trace("supervisor", "Stopped at the step limit"),
        }
    done = set(state.get("completed_agents", []))
    upcoming = next((name for name in state["selected_agents"] if name not in done), None)
    detail = f"Delegated to {upcoming}" if upcoming else "All specialists have reported"
    return {"steps": steps, "active_agent": upcoming, "trace": trace("supervisor", detail)}


def execute_tools(state: AgentState, config: RunnableConfig) -> dict:
    """Run requested tools. Agents may only use tools on their own allow-list."""
    runtime = runtime_of(config)
    agent = AGENTS[state["active_agent"]]
    results, log = [], []
    for request in state["tool_calls"]:
        name, data, error = request["name"], None, None
        started = time.perf_counter()
        if name not in agent.tools:
            error = f"Tool '{name}' is not available to this agent."
        else:
            try:
                data = runtime.tools[name].invoke(request["args"])
            except AppError as exc:
                runtime.ctx.db.rollback()
                error = exc.message
            except ValueError:  # includes pydantic.ValidationError
                error = f"Invalid arguments for {name}."
            except Exception:
                logger.exception("Tool %s failed", name)
                runtime.ctx.db.rollback()
                error = "Part of this answer could not be calculated. The problem was logged."
        results.append(
            {
                "id": request["id"],
                "agent": agent.name,
                "name": name,
                "args": request["args"],
                "data": data,
                "error": error,
            }
        )
        log += trace(
            "tool_execution",
            error or "ok",
            agent=agent.name,
            tool=name,
            records=record_count(data),
            status="Failed" if error else "Completed",
            ms=round((time.perf_counter() - started) * 1000),
        )
    return {"tool_calls": [], "tool_results": results, "steps": state["steps"] + 1, "trace": log}


def proposals_in(state: AgentState) -> list[int]:
    """Reconciliation records that agents would like to have approved."""
    return [
        p["record_id"]
        for r in state.get("tool_results", [])
        if r["name"] == "reconcile_transactions" and r["error"] is None
        for p in r["data"]["proposals"]
        if p["status"] == ReconciliationStatus.SUGGESTED
    ]


def request_approval(state: AgentState, config: RunnableConfig) -> dict:
    """Human-in-the-loop checkpoint.

    The proposal is persisted and the graph ends. Applying it happens later in
    ``ApprovalService`` after an authorized person confirms, so approvals survive
    restarts and can be given by someone other than the requester.
    """
    ctx = runtime_of(config).ctx
    if not ctx.can(Permission.AI_PROPOSE):
        return {"trace": trace("human_approval", "Skipped: the user may not propose changes")}
    ids = sorted(proposals_in(state))
    with ctx.transaction():
        repo = ApprovalRepository(ctx.db, ctx.org_id)
        pending = ctx.db.scalars(repo.query().where(PendingApproval.status == ApprovalStatus.PENDING.value))
        approval = next((a for a in pending if a.payload.get("record_ids") == ids and a.expires_at > utcnow()), None)
        if approval is None:
            approval = repo.add(
                PendingApproval(
                    action_type=ApprovalAction.APPROVE_RECONCILIATION.value,
                    summary=f"Apply {len(ids)} suggested bank reconciliation match(es)",
                    payload={"record_ids": ids},
                    requested_by_id=ctx.user.id,
                    expires_at=utcnow() + APPROVAL_LIFETIME,
                )
            )
            ctx.audit("approval.requested", "approval", approval.id, records=ids)
            ctx.notify("approval", "Approval needed", approval.summary)
    return {
        "pending_approvals": [{"id": approval.id, "summary": approval.summary, "record_ids": ids}],
        "trace": trace("human_approval", f"Waiting for a decision on {len(ids)} match(es)"),
    }


def generate_response(state: AgentState, config: RunnableConfig) -> dict:
    """Combine findings into one answer."""
    findings = state.get("findings", [])
    if not findings:
        intent = state["detected_intents"][0]
        text = {"help": HELP, "write_request": READ_ONLY}.get(intent, UNSUPPORTED)
        return {"final_response": text, "trace": trace("response_generation", "Explained capabilities")}

    def combine(key: str) -> str:
        if len(findings) == 1:
            return findings[0][key]
        return "\n\n".join(f"### {f['title']}\n\n{f[key]}" for f in findings if f[key])

    update: dict[str, Any] = {"trace": trace("response_generation", "Combined the findings")}
    text = combine("text")
    runtime = runtime_of(config)
    if state["mode"] == "llm" and runtime.llm is not None:
        try:
            if len(findings) > 1:
                text = message_text(
                    runtime.llm.chat(
                        [
                            SystemMessage(f"{RESPONSE_PROMPT}\n\n{GUARDRAILS}"),
                            HumanMessage(f"Request: {state['user_message']}\n\nFindings:\n{wrap_untrusted(text)}"),
                        ]
                    )
                )
            unverified = unsupported_amounts(text, state.get("tool_results", []))
            if unverified or not text:
                update["warnings"] = [
                    "The AI-written answer contained figures that could not be traced to your records, "
                    "so the calculated answer is shown instead."
                ]
                text = combine("reference")
        except LlmUnavailable as exc:
            update["warnings"] = [f"{exc} The calculated answer is shown instead."]
            text = combine("reference")
    if state.get("errors"):
        text += "\n\n" + "\n".join(f"> {e}" for e in dict.fromkeys(state["errors"]))
    return {**update, "final_response": text}


def handle_error(state: AgentState, config: RunnableConfig) -> dict:
    """Produce a safe message when nothing useful could be computed."""
    messages = list(dict.fromkeys(state.get("errors", []))) or ["The request could not be completed."]
    return {
        "final_response": "I could not complete this request.\n\n" + "\n".join(f"- {m}" for m in messages),
        "trace": trace("error_handler", "Reported the problem"),
    }


# --------------------------------------------------------------- grounding ---
_AMOUNT = re.compile(
    r"(?:[$€£₹]|\b(?:USD|EUR|GBP|INR)\s?)\s?(\d[\d,]*(?:\.\d+)?)\s?([kKmM]\b)?|\b(\d{1,3}(?:,\d{3})+(?:\.\d+)?)\b"
)


def _numbers(value: Any) -> set[float]:
    if isinstance(value, bool) or value is None:
        return set()
    if isinstance(value, (int, float)):
        return {abs(float(value))}
    if isinstance(value, str):
        return {float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", value)}
    children = value.values() if isinstance(value, dict) else value
    return set().union(*(_numbers(child) for child in children)) if children else set()


def unsupported_amounts(text: str, tool_results: list[dict]) -> list[str]:
    """Monetary figures in ``text`` that no tool returned (rounding is tolerated)."""
    known = _numbers([r["data"] for r in tool_results])
    missing = []
    for match in _AMOUNT.finditer(text):
        raw, suffix = match[1] or match[3], (match[2] or "").lower()
        value = float(raw.replace(",", "")) * {"k": 1e3, "m": 1e6}.get(suffix, 1)
        tolerance = value * 0.05 if suffix else (0.005 if "." in raw else 0.5)
        if not any(abs(value - n) <= tolerance + 1e-9 for n in known):
            missing.append(match[0].strip())
    return missing
