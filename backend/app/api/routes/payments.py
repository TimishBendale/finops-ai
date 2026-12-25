"""Payment endpoints."""

from datetime import date
from typing import Literal

from fastapi import APIRouter

from backend.app.api.dependencies import (
    Context,
    IdempotencyKey,
    Pages,
    attachment,
    check_sort,
    report_response,
    require,
)
from backend.app.core.permissions import Permission as P
from backend.app.models.enums import PaymentMethod, PaymentStatus
from backend.app.repositories import PaymentRepository
from backend.app.schemas.common import Page, RecordId
from backend.app.schemas.finance import PaymentIn, PaymentOut, VoidRequest
from backend.app.services.export_service import ExportFormat, receipt_pdf
from backend.app.services.payment_service import PaymentService
from backend.app.services.report_service import list_report

router = APIRouter(prefix="/payments", tags=["Payments"])
READ, WRITE = [require(P.PAYMENT_READ)], [require(P.PAYMENT_WRITE)]


@router.get("", response_model=Page[PaymentOut], dependencies=READ)
def list_payments(
    ctx: Context,
    paging: Pages,
    search: str | None = None,
    method: PaymentMethod | None = None,
    status: PaymentStatus | None = None,
    customer_id: RecordId | None = None,
    invoice_id: RecordId | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
):
    """Filter by reference, invoice number, method, status, customer and date."""
    check_sort(paging, PaymentRepository.sortable)
    rows, total = PaymentService(ctx).list(
        search=search,
        method=method,
        status=status,
        customer_id=customer_id,
        invoice_id=invoice_id,
        start=start_date,
        end=end_date,
        **paging.kwargs(),
    )
    return paging.result(rows, total)


@router.post("", response_model=PaymentOut, status_code=201, dependencies=WRITE)
def record_payment(data: PaymentIn, ctx: Context, idempotency_key: IdempotencyKey = None):
    """Record a full or partial payment.

    Send a unique ``Idempotency-Key`` header; repeating the request with the same
    key returns the original payment instead of creating another one.
    """
    return PaymentService(ctx).record(data, idempotency_key)


@router.get("/export", dependencies=READ)
def export_payments(
    ctx: Context,
    format: Literal["csv", "xlsx", "pdf"] = "xlsx",
    search: str | None = None,
    method: PaymentMethod | None = None,
    status: PaymentStatus | None = None,
    customer_id: RecordId | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
):
    """Download the filtered payment list."""
    rows, _ = PaymentService(ctx).list(
        search=search,
        method=method,
        status=status,
        customer_id=customer_id,
        start=start_date,
        end=end_date,
        page_size=None,
    )
    return report_response(list_report(ctx, "Payments", "payments", rows), ExportFormat(format))


@router.get("/{payment_id}", response_model=PaymentOut, dependencies=READ)
def get_payment(payment_id: RecordId, ctx: Context):
    """One payment."""
    return PaymentService(ctx).get(payment_id)


@router.get("/{payment_id}/receipt", dependencies=READ)
def download_receipt(payment_id: RecordId, ctx: Context):
    """Payment receipt as PDF."""
    payment = PaymentService(ctx).get(payment_id)
    content = receipt_pdf(payment, ctx.user.organization.name, ctx.org_settings)
    return attachment(content, "application/pdf", f"receipt-{payment.id:06d}.pdf")


@router.post("/{payment_id}/void", response_model=PaymentOut, dependencies=[require(P.PAYMENT_VOID)])
def void_payment(payment_id: RecordId, data: VoidRequest, ctx: Context):
    """Reverse a payment (administrators only)."""
    return PaymentService(ctx).void(payment_id, data.reason)
