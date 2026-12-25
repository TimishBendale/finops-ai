"""Renders reports, invoices and receipts to PDF, Excel and CSV."""

from __future__ import annotations

import io
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from backend.app.models import Invoice, OrganizationSettings, Payment
from backend.app.models.enums import InvoiceStatus
from backend.app.services.pdf_fonts import BOLD, REGULAR, base_font, markup, needs_shaping
from backend.app.services.report_service import Report
from backend.app.utils.dates import utcnow
from backend.app.utils.money import money
from backend.app.utils.text import spreadsheet_safe

NAVY = colors.HexColor("#14213D")
LIGHT = colors.HexColor("#F1F4FA")
GRID = colors.HexColor("#D5DBE7")
PAYMENT_WARNING = (
    "We never change these details by e-mail. If you receive a change, "
    "call us on a number you already know before paying."
)


class ExportFormat(StrEnum):
    """Download formats."""

    JSON = "json"
    PDF = "pdf"
    XLSX = "xlsx"
    CSV = "csv"


MEDIA_TYPES = {
    ExportFormat.PDF: "application/pdf",
    ExportFormat.XLSX: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ExportFormat.CSV: "text/csv; charset=utf-8",
}


def render(report: Report, fmt: ExportFormat) -> bytes:
    """Render a report in a downloadable format."""
    return {ExportFormat.PDF: to_pdf, ExportFormat.XLSX: to_xlsx, ExportFormat.CSV: to_csv}[fmt](report)


def format_cell(value: Any, kind: str = "text") -> str:
    """Human-readable cell text."""
    if value is None or value == "":
        return ""
    if kind == "money" or isinstance(value, Decimal):
        return f"{value:,.2f}"
    if isinstance(value, (date, datetime)):
        return f"{value:%d %b %Y}"
    return str(value)


# --------------------------------------------------------------------- CSV ---
def to_csv(report: Report) -> bytes:
    """CSV with raw values; text cells are protected against formula injection."""
    frame = pd.DataFrame(
        [{c.label: spreadsheet_safe(row.get(c.key)) for c in report.columns} for row in report.rows],
        columns=[c.label for c in report.columns],
    )
    # The BOM makes Excel recognise UTF-8.
    return frame.to_csv(index=False, lineterminator="\r\n").encode("utf-8-sig")


# ------------------------------------------------------------------- Excel ---
def to_xlsx(report: Report) -> bytes:
    """Formatted workbook with numeric amounts."""
    book = Workbook()
    sheet = book.active
    sheet.title = "Report"
    header = [
        (report.organization, Font(bold=True, size=14, color="14213D")),
        (report.title, Font(bold=True, size=12)),
        (f"Period: {report.period_text}", Font(color="5A6478")),
        (
            f"Generated: {report.generated_at:%d %b %Y %H:%M} UTC   Currency: {report.currency}",
            Font(color="5A6478"),
        ),
    ]
    for text, font in header:
        sheet.append([spreadsheet_safe(text)])
        sheet.cell(sheet.max_row, 1).font = font
    if report.note:
        sheet.append([report.note])
    for label, value in report.summary:
        sheet.append([spreadsheet_safe(label), spreadsheet_safe(value)])
        if isinstance(value, Decimal):
            sheet.cell(sheet.max_row, 2).number_format = "#,##0.00"
    # append([]) does not advance the sheet, so address the header row directly.
    top = sheet.max_row + 2
    for index, column in enumerate(report.columns, start=1):
        cell = sheet.cell(top, index, column.label)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="14213D")
        cell.alignment = Alignment(horizontal="right" if column.kind in ("money", "int") else "left")
    sheet.freeze_panes = sheet.cell(top + 1, 1)
    for row_index, row in enumerate(report.rows, start=top + 1):
        for index, column in enumerate(report.columns, start=1):
            cell = sheet.cell(row_index, index, spreadsheet_safe(row.get(column.key)))
            if column.kind == "money":
                cell.number_format = "#,##0.00"
            elif column.kind == "date":
                cell.number_format = "yyyy-mm-dd"
    if report.totals:
        total_row = top + len(report.rows) + 1
        sheet.cell(total_row, 1, "Total")
        for index, column in enumerate(report.columns, start=1):
            if column.key in report.totals:
                sheet.cell(total_row, index, report.totals[column.key]).number_format = "#,##0.00"
            sheet.cell(total_row, index).font = Font(bold=True)
    for index, column in enumerate(report.columns, start=1):
        widest = max([len(column.label), *(len(format_cell(r.get(column.key), column.kind)) for r in report.rows)])
        sheet.column_dimensions[get_column_letter(index)].width = min(max(widest + 3, 12), 45)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


# --------------------------------------------------------------------- PDF ---
class _NumberedCanvas(Canvas):
    """Canvas that knows the page total, for "Page X of Y"."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._pages: list[dict] = []

    def showPage(self) -> None:  # noqa: N802 - ReportLab API
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        for state in self._pages:
            self.__dict__.update(state)
            self.setFont(REGULAR, 8)
            self.setFillColor(colors.HexColor("#5A6478"))
            self.drawRightString(self._pagesize[0] - 15 * mm, 9 * mm, f"Page {self._pageNumber} of {len(self._pages)}")
            self.drawString(15 * mm, 9 * mm, f"Generated by FinOps AI on {utcnow():%d %b %Y %H:%M} UTC")
            super().showPage()
        super().save()


_styles = getSampleStyleSheet()
_TITLE = ParagraphStyle(
    "T", parent=_styles["Title"], fontName=BOLD, textColor=NAVY, alignment=0, fontSize=18, spaceAfter=2
)
_SUB = ParagraphStyle("S", parent=_styles["Normal"], fontName=REGULAR, textColor=colors.HexColor("#5A6478"), fontSize=9)
_CELL = ParagraphStyle("C", parent=_styles["Normal"], fontName=REGULAR, fontSize=8, leading=10)
_CELL_RIGHT = ParagraphStyle("CR", parent=_CELL, alignment=TA_RIGHT)
_HEAD = ParagraphStyle("H", parent=_CELL, textColor=colors.white, fontName=BOLD)
_HEAD_RIGHT = ParagraphStyle("HR", parent=_HEAD, alignment=TA_RIGHT)


def _p(value: Any, style: ParagraphStyle = _CELL) -> Paragraph:
    """Paragraph with user text escaped, so markup in names is inert."""
    text = str(value)
    if needs_shaping(text):
        font = base_font(text, bold=style.fontName == BOLD)
        style = ParagraphStyle(f"{style.name}-shaped", parent=style, shaping=1, fontName=font)
    return Paragraph(markup(text), style)


def _document(buffer: io.BytesIO, title: str, pagesize=A4) -> SimpleDocTemplate:
    return SimpleDocTemplate(
        buffer,
        pagesize=pagesize,
        title=title,
        author="FinOps AI",
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=15 * mm,
        bottomMargin=18 * mm,
    )


def _grid(data: list[list], widths: list[float], total_row: bool = False) -> Table:
    table = Table(data, colWidths=widths, repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT]),
        ("LINEBELOW", (0, 0), (-1, -1), 0.3, GRID),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]
    if total_row:
        style.append(("LINEABOVE", (0, -1), (-1, -1), 1, NAVY))
    table.setStyle(TableStyle(style))
    return table


def to_pdf(report: Report) -> bytes:
    """Paginated PDF; wide reports switch to landscape."""
    buffer = io.BytesIO()
    pagesize = landscape(A4) if len(report.columns) > 6 else A4
    doc = _document(buffer, report.title, pagesize)
    story: list = [
        _p(report.organization, _SUB),
        _p(report.title, _TITLE),
        _p(
            f"Period: {report.period_text}  |  Generated: {report.generated_at:%d %b %Y %H:%M} UTC  |  "
            f"Currency: {report.currency}",
            _SUB,
        ),
        Spacer(1, 5 * mm),
    ]
    if report.summary:
        pairs = [[_p(label), _p(format_cell(value), _CELL_RIGHT)] for label, value in report.summary]
        table = Table(pairs, colWidths=[90 * mm, 45 * mm], hAlign="LEFT")
        table.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.3, GRID)]))
        story += [table, Spacer(1, 5 * mm)]

    def is_right(kind: str) -> bool:
        return kind in ("money", "int")

    weights = [
        min(max(len(c.label), *(len(format_cell(r.get(c.key), c.kind)) for r in report.rows[:200]), 6), 34)
        if report.rows
        else len(c.label) + 4
        for c in report.columns
    ]
    widths = [doc.width * w / sum(weights) for w in weights]
    data = [[_p(c.label, _HEAD_RIGHT if is_right(c.kind) else _HEAD) for c in report.columns]]
    for row in report.rows:
        data.append(
            [
                _p(format_cell(row.get(c.key), c.kind), _CELL_RIGHT if is_right(c.kind) else _CELL)
                for c in report.columns
            ]
        )
    if report.totals:
        cells = [
            _p(
                format_cell(report.totals[c.key], c.kind) if c.key in report.totals else "",
                ParagraphStyle("TR", parent=_CELL_RIGHT, fontName=BOLD),
            )
            for c in report.columns
        ]
        cells[0] = _p("Total", ParagraphStyle("TL", parent=_CELL, fontName=BOLD))
        data.append(cells)
    story.append(_grid(data, widths, bool(report.totals)))
    if not report.rows:
        story.append(_p("No records in this period.", _SUB))
    if report.note:
        story += [Spacer(1, 4 * mm), _p(report.note, _SUB)]
    doc.build(story, canvasmaker=_NumberedCanvas)
    return buffer.getvalue()


def _party(title: str, lines: list[str]) -> list[Paragraph]:
    shown = [line for line in lines if line and line.strip(" ,")]
    return [_p(title, _SUB), *(_p(line) for line in shown)]


def _address(invoice: Invoice) -> list[str]:
    c = invoice.customer
    return [
        c.company_name,
        c.customer_name,
        c.billing_address,
        ", ".join(part for part in (c.city, c.state, c.postal_code) if part),
        c.country,
        c.email,
    ]


def invoice_pdf(invoice: Invoice, organization: str, settings: OrganizationSettings) -> bytes:
    """Customer-facing invoice document."""
    buffer = io.BytesIO()
    doc = _document(buffer, invoice.invoice_number)
    code = invoice.currency
    heading = Table(
        [
            [
                [_p(organization, _TITLE), _p(settings.address, _SUB), _p(settings.contact_email, _SUB)],
                [
                    _p("INVOICE", ParagraphStyle("I", parent=_TITLE, alignment=TA_RIGHT)),
                    _p(invoice.invoice_number, ParagraphStyle("N", parent=_CELL_RIGHT, fontSize=11)),
                    _p(f"Status: {invoice.status}", _CELL_RIGHT),
                ],
            ]
        ],
        colWidths=[doc.width * 0.6, doc.width * 0.4],
    )
    heading.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    parties = Table(
        [
            [
                _party("Bill to", _address(invoice)),
                _party(
                    "Details",
                    [
                        f"Issue date: {invoice.issue_date:%d %b %Y}",
                        f"Due date: {invoice.due_date:%d %b %Y}",
                        f"Currency: {code}",
                    ],
                ),
            ]
        ],
        colWidths=[doc.width * 0.6, doc.width * 0.4],
    )
    parties.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    rows = [
        [
            _p("Description", _HEAD),
            _p("Quantity", _HEAD_RIGHT),
            _p("Unit price", _HEAD_RIGHT),
            _p("Amount", _HEAD_RIGHT),
        ]
    ]
    for item in invoice.items:
        rows.append(
            [
                _p(item.description),
                _p(f"{item.quantity.normalize():f}", _CELL_RIGHT),
                _p(format_cell(item.unit_price), _CELL_RIGHT),
                _p(format_cell(item.line_total), _CELL_RIGHT),
            ]
        )
    bold = ParagraphStyle("B", parent=_CELL_RIGHT, fontName=BOLD, fontSize=10)
    totals = Table(
        [
            [_p("Subtotal", _CELL_RIGHT), _p(format_cell(invoice.subtotal), _CELL_RIGHT)],
            [_p("Discount", _CELL_RIGHT), _p(f"-{format_cell(invoice.discount)}", _CELL_RIGHT)],
            [_p(f"Tax ({invoice.tax_rate}%)", _CELL_RIGHT), _p(format_cell(invoice.tax_amount), _CELL_RIGHT)],
            [_p("Total", bold), _p(f"{code} {format_cell(invoice.total_amount)}", bold)],
            [_p("Amount paid", _CELL_RIGHT), _p(format_cell(invoice.amount_paid), _CELL_RIGHT)],
            [_p("Balance due", bold), _p(f"{code} {format_cell(invoice.balance)}", bold)],
        ],
        colWidths=[40 * mm, 45 * mm],
        hAlign="RIGHT",
    )
    totals.setStyle(TableStyle([("LINEABOVE", (0, 3), (-1, 3), 0.7, NAVY), ("LINEABOVE", (0, 5), (-1, 5), 0.7, NAVY)]))
    w = doc.width
    story = [
        heading,
        Spacer(1, 8 * mm),
        parties,
        Spacer(1, 8 * mm),
        _grid(rows, [w * 0.49, w * 0.15, w * 0.18, w * 0.18]),
        Spacer(1, 4 * mm),
        totals,
    ]
    if invoice.notes:
        story += [Spacer(1, 6 * mm), *_party("Notes", [invoice.notes])]
    if settings.payment_instructions and invoice.payment_state not in (InvoiceStatus.PAID, InvoiceStatus.CANCELLED):
        lines = [*settings.payment_instructions.splitlines(), PAYMENT_WARNING]
        story += [Spacer(1, 6 * mm), *_party("How to pay", lines)]
    doc.build(story, canvasmaker=_NumberedCanvas)
    return buffer.getvalue()


def receipt_pdf(payment: Payment, organization: str, settings: OrganizationSettings) -> bytes:
    """Payment receipt."""
    buffer = io.BytesIO()
    doc = _document(buffer, f"Receipt {payment.transaction_reference}")
    rows = [
        ("Receipt number", f"RCPT-{payment.id:06d}"),
        ("Received from", payment.customer_name),
        ("Payment date", f"{payment.payment_date:%d %b %Y}"),
        ("Amount", f"{payment.currency} {format_cell(money(payment.amount))}"),
        *(
            [
                (
                    "Exchange rate",
                    f"1 {payment.currency} = {payment.exchange_rate.normalize():f} {settings.currency_code}",
                ),
                ("Value received", f"{settings.currency_code} {format_cell(payment.base_amount)}"),
            ]
            if payment.currency != settings.currency_code
            else []
        ),
        ("Method", payment.payment_method),
        ("Transaction reference", payment.transaction_reference),
        ("Applied to invoice", payment.invoice_number),
        ("Payment status", payment.status),
        ("Invoice balance today", f"{payment.invoice.currency} {format_cell(payment.invoice.balance)}"),
    ]
    table = Table([[_p(a, _SUB), _p(b)] for a, b in rows], colWidths=[55 * mm, 110 * mm], hAlign="LEFT")
    table.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.3, GRID)]))
    doc.build(
        [_p(organization, _SUB), _p("Payment Receipt", _TITLE), Spacer(1, 6 * mm), table],
        canvasmaker=_NumberedCanvas,
    )
    return buffer.getvalue()
