"""Bank reconciliation endpoints."""

from datetime import date
from typing import Literal

from fastapi import APIRouter, Query, UploadFile

from backend.app.api.dependencies import Context, Pages, attachment, report_response, require
from backend.app.core.config import PROJECT_ROOT
from backend.app.core.errors import BusinessRuleError
from backend.app.core.permissions import Permission as P
from backend.app.models.enums import ReconciliationStatus
from backend.app.schemas.common import Page, RecordId
from backend.app.schemas.operations import (
    AnalyzeResult,
    BankTransactionOut,
    DecisionResult,
    ImportResult,
    ManualMatch,
    ReconciliationOut,
    RecordIds,
    TieOut,
)
from backend.app.services.export_service import ExportFormat
from backend.app.services.reconciliation_service import ReconciliationService

router = APIRouter(prefix="/reconciliation", tags=["Reconciliation"])
READ, WRITE = [require(P.RECONCILIATION_READ)], [require(P.RECONCILIATION_WRITE)]


@router.get("/template", dependencies=READ)
def template():
    """Sample CSV with the expected columns."""
    content = (PROJECT_ROOT / "sample_data" / "bank_transactions.csv").read_bytes()
    return attachment(content, "text/csv", "bank_transactions_template.csv")


@router.post("/import", response_model=ImportResult, dependencies=WRITE)
def import_transactions(
    file: UploadFile,
    ctx: Context,
    preview: bool = Query(False),
    date_order: Literal["auto", "dmy", "mdy"] = Query("auto"),
):
    """Upload a bank CSV. With ``preview=true`` the file is only validated."""
    if not (file.filename or "").lower().endswith(".csv"):
        raise BusinessRuleError("Please upload a .csv file.")
    # Read one byte past the limit: enough to detect oversize without loading it all.
    content = file.file.read(ctx.settings.max_upload_bytes + 1)
    return ReconciliationService(ctx).import_csv(content, preview, date_order)


@router.post("/analyze", response_model=AnalyzeResult, dependencies=WRITE)
def analyze(ctx: Context):
    """Propose matches for unmatched transactions."""
    return ReconciliationService(ctx).analyze()


@router.post("/match", response_model=ReconciliationOut, status_code=201, dependencies=WRITE)
def manual_match(data: ManualMatch, ctx: Context):
    """Propose a specific invoice for a transaction."""
    return ReconciliationService(ctx).manual_match(data.bank_transaction_id, data.invoice_id)


@router.post("/approve", response_model=DecisionResult, dependencies=[require(P.RECONCILIATION_APPROVE)])
def approve(data: RecordIds, ctx: Context):
    """Apply proposed matches (administrators only)."""
    return ReconciliationService(ctx).decide(data.record_ids, approve=True, exchange_rate=data.exchange_rate)


@router.post("/reject", response_model=DecisionResult, dependencies=WRITE)
def reject(data: RecordIds, ctx: Context):
    """Decline proposed matches."""
    return ReconciliationService(ctx).decide(data.record_ids, approve=False)


@router.get("/history", response_model=Page[ReconciliationOut], dependencies=READ)
def history(ctx: Context, paging: Pages, status: ReconciliationStatus | None = None):
    """Proposals and decisions."""
    rows, total = ReconciliationService(ctx).history(status, **paging.kwargs())
    return paging.result(rows, total)


@router.get("/transactions", response_model=Page[BankTransactionOut], dependencies=READ)
def transactions(ctx: Context, paging: Pages, status: ReconciliationStatus | None = None):
    """Imported bank transactions."""
    rows, total = ReconciliationService(ctx).list_transactions(status, **paging.kwargs())
    return paging.result(rows, total)


@router.post("/transactions/{transaction_id}/reopen", response_model=BankTransactionOut, dependencies=WRITE)
def reopen(transaction_id: RecordId, ctx: Context):
    """Put a rejected transaction back in the queue."""
    return ReconciliationService(ctx).reopen(transaction_id)


@router.get("/tie-out", response_model=TieOut, dependencies=READ)
def tie_out(ctx: Context, start_date: date | None = None, end_date: date | None = None):
    """Bank lines with no record and records not seen at the bank, over the statement dates."""
    return ReconciliationService(ctx).tie_out(start_date, end_date)


@router.get("/tie-out/export", dependencies=READ)
def export_tie_out(
    ctx: Context,
    format: Literal["csv", "xlsx", "pdf"] = "xlsx",
    start_date: date | None = None,
    end_date: date | None = None,
):
    """Download the books and bank check."""
    report = ReconciliationService(ctx).tie_out_report(start_date, end_date)
    return report_response(report, ExportFormat(format))


@router.get("/summary", dependencies=READ)
def summary(ctx: Context) -> dict[str, int]:
    """Transactions per status."""
    return ReconciliationService(ctx).status_counts()
