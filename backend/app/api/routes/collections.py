"""Collection priorities and payment behaviour."""

from fastapi import APIRouter

from backend.app.api.dependencies import Context, require
from backend.app.core.permissions import Permission as P
from backend.app.schemas.common import RecordId
from backend.app.services.collections_service import CollectionsService

router = APIRouter(prefix="/collections", tags=["Collections"])


@router.get("/priorities", dependencies=[require(P.INVOICE_READ)])
def priorities(ctx: Context):
    """Overdue invoices ranked by an explained score."""
    return CollectionsService(ctx).priorities()


@router.get("/reminders/{customer_id}", dependencies=[require(P.INVOICE_READ)])
def reminder(customer_id: RecordId, ctx: Context):
    """Payment reminder draft for a customer. Nothing is sent."""
    return CollectionsService(ctx).reminder_for(customer_id)


@router.get("/behaviour", dependencies=[require(P.PAYMENT_READ)])
def behaviour(ctx: Context):
    """How reliably each customer pays."""
    return CollectionsService(ctx).behaviour()
