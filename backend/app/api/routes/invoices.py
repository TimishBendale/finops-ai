"""Invoice endpoints."""

from datetime import date
from typing import Literal

from fastapi import APIRouter, Response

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
from backend.app.models.enums import InvoiceStatus
from backend.app.repositories import InvoiceRepository
from backend.app.schemas.common import Page, RecordId
from backend.app.schemas.finance import InvoiceDetail, InvoiceIn, InvoiceOut
from backend.app.services.export_service import ExportFormat, invoice_pdf
from backend.app.services.invoice_service import InvoiceService
from backend.app.services.report_service import list_report

router = APIRouter(prefix="/invoices", tags=["Invoices"])
READ, WRITE = [require(P.INVOICE_READ)], [require(P.INVOICE_WRITE)]


@router.get("", response_model=Page[InvoiceOut], dependencies=READ)
def list_invoices(
    ctx: Context,
    paging: Pages,
    search: str | None = None,
    status: InvoiceStatus | None = None,
    customer_id: RecordId | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
):
    """Filter by number, displayed status, customer and issue date."""
    check_sort(paging, InvoiceRepository.sortable)
    rows, total = InvoiceService(ctx).list(
        search=search, status=status, customer_id=customer_id, start=start_date, end=end_date, **paging.kwargs()
    )
    return paging.result(rows, total)


@router.post("", response_model=InvoiceDetail, status_code=201, dependencies=WRITE)
def create_invoice(data: InvoiceIn, ctx: Context, idempotency_key: IdempotencyKey = None):
    """Create an invoice. Number, totals and status are set by the server.

    Send a unique ``Idempotency-Key`` header; repeating the request with the same
    key returns the original invoice instead of creating another one.
    """
    return InvoiceService(ctx).create(data, idempotency_key)


@router.get("/export", dependencies=READ)
def export_invoices(
    ctx: Context,
    format: Literal["csv", "xlsx", "pdf"] = "xlsx",
    search: str | None = None,
    status: InvoiceStatus | None = None,
    customer_id: RecordId | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
):
    """Download the filtered invoice list."""
    rows, _ = InvoiceService(ctx).list(
        search=search, status=status, customer_id=customer_id, start=start_date, end=end_date, page_size=None
    )
    return report_response(list_report(ctx, "Invoices", "invoices", rows), ExportFormat(format))


@router.get("/{invoice_id}", response_model=InvoiceDetail, dependencies=READ)
def get_invoice(invoice_id: RecordId, ctx: Context):
    """Invoice with items and payments."""
    return InvoiceService(ctx).get(invoice_id)


@router.put("/{invoice_id}", response_model=InvoiceDetail, dependencies=WRITE)
def update_invoice(invoice_id: RecordId, data: InvoiceIn, ctx: Context):
    """Edit a draft or unpaid invoice."""
    return InvoiceService(ctx).update(invoice_id, data)


@router.post("/{invoice_id}/issue", response_model=InvoiceDetail, dependencies=WRITE)
def issue_invoice(invoice_id: RecordId, ctx: Context):
    """Issue a draft."""
    return InvoiceService(ctx).issue(invoice_id)


@router.post("/{invoice_id}/cancel", response_model=InvoiceDetail, dependencies=WRITE)
def cancel_invoice(invoice_id: RecordId, ctx: Context):
    """Cancel an invoice without payments."""
    return InvoiceService(ctx).cancel(invoice_id)


@router.delete("/{invoice_id}", status_code=204, response_class=Response, dependencies=WRITE)
def delete_invoice(invoice_id: RecordId, ctx: Context):
    """Delete a draft invoice."""
    InvoiceService(ctx).delete(invoice_id)


@router.get("/{invoice_id}/pdf", dependencies=READ)
def download_invoice(invoice_id: RecordId, ctx: Context):
    """Invoice as PDF."""
    invoice = InvoiceService(ctx).get(invoice_id)
    content = invoice_pdf(invoice, ctx.user.organization.name, ctx.org_settings)
    return attachment(content, "application/pdf", f"{invoice.invoice_number}.pdf")
