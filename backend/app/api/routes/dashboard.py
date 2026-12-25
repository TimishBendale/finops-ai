"""Dashboard endpoints."""

from fastapi import APIRouter

from backend.app.api.dependencies import Context, Range, require
from backend.app.core.permissions import Permission as P
from backend.app.services.analytics_service import AnalyticsService
from backend.app.services.health_service import HealthService

router = APIRouter(prefix="/dashboard", tags=["Dashboard"], dependencies=[require(P.DASHBOARD_READ)])


@router.get("/summary")
def summary(ctx: Context, rng: Range):
    """KPI values with the preceding period for comparison."""
    return AnalyticsService(ctx).summary(rng)


@router.get("/cash-flow")
def cash_flow(ctx: Context, rng: Range):
    """Invoiced amount, cash in, cash out and net per month."""
    return {"start_date": rng.start, "end_date": rng.end, "months": AnalyticsService(ctx).monthly_cash_flow(rng)}


@router.get("/health")
def health(ctx: Context):
    """Financial health score with the evidence behind every factor."""
    return HealthService(ctx).score()


@router.get("/analytics")
def analytics(ctx: Context, rng: Range):
    """Data for all dashboard charts."""
    return AnalyticsService(ctx).analytics(rng)
