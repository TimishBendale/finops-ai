"""Chat sessions, graph execution and approvals."""

from __future__ import annotations

from sqlalchemy import update

from backend.app.agents import evidence
from backend.app.agents.graph import run_graph
from backend.app.agents.llm import LlmClient, LlmUnavailable, build_chat_model
from backend.app.agents.state import AgentRuntime
from backend.app.agents.tools import build_tools, to_jsonable
from backend.app.core.config import Settings
from backend.app.core.errors import ConflictError, NotFoundError, PermissionDenied
from backend.app.core.permissions import Permission
from backend.app.models import ChatMessage, ChatSession, PendingApproval
from backend.app.models.enums import ApprovalStatus
from backend.app.repositories.finance import ApprovalRepository, ChatRepository, UserRepository
from backend.app.services.context import RequestContext
from backend.app.services.reconciliation_service import ReconciliationService
from backend.app.utils.dates import utcnow

HISTORY_LIMIT = 6


def create_llm_client(settings: Settings) -> LlmClient | None:
    """LLM client in LLM mode, ``None`` in Demo Mode."""
    if settings.ai_mode != "llm":
        return None
    return LlmClient(build_chat_model(settings))


class ChatService:
    """Runs the agent graph and stores the conversation."""

    def __init__(self, ctx: RequestContext) -> None:
        ctx.require(Permission.AI_USE)
        self.ctx = ctx
        self.repo = ChatRepository(ctx.db, ctx.org_id)

    def _session(self, session_id: int) -> ChatSession:
        session = self.repo.get(session_id)
        if session.user_id != self.ctx.user.id:
            raise NotFoundError(f"Conversation {session_id} was not found.")
        return session

    def ask(self, message: str, session_id: int | None) -> dict:
        """Answer one message."""
        session = self._session(session_id) if session_id else None
        history = [
            {"sender": m.sender, "content": m.content, "intents": m.payload.get("intents", [])}
            for m in (session.messages[-HISTORY_LIMIT:] if session else [])
        ]
        settings, warnings = self.ctx.settings, []
        try:
            llm = create_llm_client(settings)
        except LlmUnavailable as exc:
            llm = None
            warnings.append(f"{exc} This answer was produced by the rule-based engine instead.")
        runtime = AgentRuntime(self.ctx, build_tools(self.ctx), llm, settings.ai_max_steps)
        state = run_graph(message, history, runtime)
        used_llm = state["mode"] == "llm"
        payload = {
            "mode": state["mode"],
            "provider": f"{settings.llm_provider} ({settings.llm_model})" if used_llm else None,
            "intents": state.get("detected_intents", []),
            "agents": state.get("completed_agents", []),
            "trace": state.get("trace", []),
            "evidence": evidence.collect(state.get("tool_results", [])),
            "tables": state.get("tables", []),
            "charts": state.get("charts", []),
            "downloads": state.get("downloads", []),
            "pending_approvals": state.get("pending_approvals", []),
            "warnings": list(dict.fromkeys(warnings + state.get("warnings", []))),
        }
        with self.ctx.transaction():
            if session is None:
                session = self.repo.add(ChatSession(user_id=self.ctx.user.id, title=message[:80]))
            session.messages.append(ChatMessage(sender="user", content=message, payload={}))
            session.messages.append(ChatMessage(sender="assistant", content=state["final_response"], payload=payload))
            session.updated_at = utcnow()
            self.ctx.audit("ai.query", "chat_session", session.id, agents=payload["agents"], mode=payload["mode"])
        return {"session_id": session.id, "answer": state["final_response"], **payload}

    def history(self, session_id: int | None) -> dict:
        """The user's conversations and, optionally, the messages of one."""
        sessions, _ = self.repo.search([ChatSession.user_id == self.ctx.user.id], page_size=30)
        messages = self._session(session_id).messages if session_id else []
        return {"sessions": sessions, "session_id": session_id, "messages": messages}

    def delete(self, session_id: int) -> None:
        """Delete a conversation."""
        session = self._session(session_id)
        with self.ctx.transaction() as db:
            db.delete(session)


class ApprovalService:
    """Human decisions on actions proposed by agents."""

    def __init__(self, ctx: RequestContext) -> None:
        self.ctx = ctx
        self.repo = ApprovalRepository(ctx.db, ctx.org_id)

    def list(self, include_decided: bool = False) -> list[dict]:
        """Open requests, or all recent ones, with their evidence and expected impact."""
        self.ctx.require(Permission.RECONCILIATION_READ)
        waiting = [PendingApproval.status == ApprovalStatus.PENDING.value, PendingApproval.expires_at > utcnow()]
        rows, _ = self.repo.search([] if include_decided else waiting, page_size=50)
        users = {u.id: u.full_name for u in UserRepository(self.ctx.db, self.ctx.org_id).search([], page_size=None)[0]}
        return [self._present(row, users) for row in rows]

    def _present(self, row: PendingApproval, users: dict[int, str]) -> dict:
        matches = ReconciliationService(self.ctx)
        records = matches.by_ids(row.payload.get("record_ids", []))
        waiting = row.status == ApprovalStatus.PENDING
        return {
            **{c: getattr(row, c) for c in ("id", "action_type", "summary", "payload", "created_at", "expires_at")},
            "status": "Expired" if waiting and row.expires_at <= utcnow() else row.status,
            "requested_by": users.get(row.requested_by_id, "Unknown"),
            "decided_by": users.get(row.decided_by_id) if row.decided_by_id else None,
            "decided_at": row.decided_at,
            "evidence": records,
            # After the decision the records have changed, so the stored estimate is shown.
            "impact": matches.impact(records) if waiting else row.payload.get("impact"),
            "result": row.payload.get("result"),
            "reason": row.payload.get("reason", ""),
            "blocked": self._why_blocked(row) if waiting and self.ctx.can(Permission.RECONCILIATION_APPROVE) else None,
        }

    def _why_blocked(self, approval: PendingApproval) -> str | None:
        """Why the second-approver rule stops the current user from approving, if it does."""
        if not self.ctx.org_settings.require_second_approver:
            return None
        if approval.requested_by_id == self.ctx.user.id:
            return "You raised this request, so another administrator has to approve it."
        if ReconciliationService(self.ctx).own_proposal_among(approval.payload["record_ids"]):
            return "You proposed some of these matches, so another administrator has to approve them."
        return None

    def decide(self, approval_id: int, approve: bool, reason: str = "") -> dict:
        """Approve (apply the stored matches) or decline a request."""
        self.ctx.require(Permission.RECONCILIATION_APPROVE)
        approval = self.repo.get(approval_id)
        if approval.expires_at <= utcnow():
            raise ConflictError("This approval request has expired. Run the analysis again.")
        # Checked before the request is claimed, so that it stays open for someone else.
        if approve and (blocked := self._why_blocked(approval)):
            raise PermissionDenied(blocked)
        matches = ReconciliationService(self.ctx)
        impact = matches.impact(matches.by_ids(approval.payload["record_ids"]))
        status = ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED
        with self.ctx.transaction() as db:
            # Conditional update: only one of two simultaneous decisions can win.
            claimed = db.execute(
                update(PendingApproval)
                .where(
                    PendingApproval.id == approval.id,
                    PendingApproval.organization_id == self.ctx.org_id,
                    PendingApproval.status == ApprovalStatus.PENDING.value,
                )
                .values(status=status.value, decided_by_id=self.ctx.user.id, decided_at=utcnow())
                .execution_options(synchronize_session=False)
            ).rowcount
            if not claimed:
                raise ConflictError("This request has already been decided.")
            details = {"reason": reason} if reason and not approve else {}
            self.ctx.audit(f"approval.{status.value.lower()}", "approval", approval.id, **details)
        result = {"succeeded": [], "failed": []}
        if approve:
            result = matches.decide(approval.payload["record_ids"], approve=True)
        self.ctx.db.refresh(approval)
        with self.ctx.transaction():
            outcome = {"applied": len(result["succeeded"]), "failed": [f["message"] for f in result["failed"]]}
            declined = {"reason": reason} if reason and not approve else {}
            approval.payload = {**approval.payload, "impact": to_jsonable(impact), "result": outcome, **declined}
        return {"approval_id": approval.id, "status": approval.status, **result}
