"""AI assistant endpoints."""

from fastapi import APIRouter, Response

from backend.app.api.dependencies import AppSettings, Context, require
from backend.app.core.permissions import Permission as P
from backend.app.schemas.common import RecordId
from backend.app.schemas.operations import (
    ApprovalDecision,
    ApprovalOut,
    ChatHistory,
    ChatRequest,
    ChatResponse,
    ForecastRequest,
    ScenarioRequest,
)
from backend.app.services.ai_service import ApprovalService, ChatService
from backend.app.services.anomaly_service import AnomalyService
from backend.app.services.forecast_service import ForecastService
from backend.app.services.scenario_service import ScenarioService

router = APIRouter(prefix="/ai", tags=["AI Assistant"], dependencies=[require(P.AI_USE)])


@router.get("/status")
def status(settings: AppSettings, _ctx: Context):
    """Active mode and provider. Never returns keys."""
    llm = settings.ai_mode == "llm"
    return {
        "mode": settings.ai_mode,
        "provider": settings.llm_provider if llm else None,
        "model": settings.llm_model if llm else None,
        "ready": not llm or bool(settings.llm_api_key),
    }


@router.post("/chat", response_model=ChatResponse)
def chat(data: ChatRequest, ctx: Context):
    """Ask the multi-agent assistant."""
    return ChatService(ctx).ask(data.message, data.session_id)


@router.get("/history", response_model=ChatHistory)
def history(ctx: Context, session_id: RecordId | None = None):
    """Your conversations, and the messages of one when ``session_id`` is given."""
    return ChatService(ctx).history(session_id)


@router.delete("/history/{session_id}", status_code=204, response_class=Response)
def delete_history(session_id: RecordId, ctx: Context):
    """Delete one of your conversations."""
    ChatService(ctx).delete(session_id)


@router.post("/forecast")
def forecast(data: ForecastRequest, ctx: Context):
    """Cash forecast for up to 90 days, with assumptions."""
    return ForecastService(ctx).forecast(data.horizon_days)


@router.post("/anomalies")
def anomalies(ctx: Context):
    """Run all anomaly rules."""
    return AnomalyService(ctx).detect_all()


@router.post("/scenario")
def scenario(data: ScenarioRequest, ctx: Context):
    """Compare the forecast with a what-if scenario. Nothing is saved."""
    return ScenarioService(ctx).simulate(data)


@router.get("/approvals", response_model=list[ApprovalOut])
def approvals(ctx: Context, include_decided: bool = False):
    """Actions proposed by agents: those waiting, or all recent ones."""
    return ApprovalService(ctx).list(include_decided)


@router.post("/approvals/{approval_id}/decision", dependencies=[require(P.RECONCILIATION_APPROVE)])
def decide(approval_id: RecordId, data: ApprovalDecision, ctx: Context):
    """Approve or decline a proposed action."""
    return ApprovalService(ctx).decide(approval_id, data.approve, data.reason)
