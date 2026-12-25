"""Report endpoints."""

from fastapi import APIRouter

from backend.app.api.dependencies import Context, Range, report_response, require
from backend.app.core.permissions import Permission as P
from backend.app.schemas.common import RecordId
from backend.app.services.export_service import ExportFormat
from backend.app.services.report_service import ReportService, ReportType

router = APIRouter(prefix="/reports", tags=["Reports"], dependencies=[require(P.REPORT_READ)])


@router.get("/{report_type}")
def get_report(
    report_type: ReportType,
    ctx: Context,
    rng: Range,
    format: ExportFormat = ExportFormat.JSON,
    customer_id: RecordId | None = None,
):
    """Any report as JSON, PDF, Excel or CSV.

    ``customer-statement`` needs ``customer_id``. ``aging`` and ``outstanding``
    always describe today and ignore the date range.
    """
    report = ReportService(ctx).build(report_type, rng, customer_id)
    if format is not ExportFormat.JSON:
        with ctx.transaction():
            ctx.audit("report.exported", "report", report=report_type.value, format=format.value)
    return report_response(report, format)
