"""Bank statement import and reconciliation."""

from __future__ import annotations

import csv
import io
import itertools
import re
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from backend.app.core.errors import (
    AppError,
    BusinessRuleError,
    ConflictError,
    PayloadTooLarge,
    PermissionDenied,
)
from backend.app.core.permissions import Permission
from backend.app.models import (
    BankTransaction,
    Expense,
    Invoice,
    Payment,
    ReconciliationRecord,
)
from backend.app.models.enums import (
    BankTransactionType,
    PaymentMethod,
    PaymentStatus,
    ReconciliationStatus,
)
from backend.app.repositories import ExpenseRepository, InvoiceRepository, PaymentRepository
from backend.app.repositories.finance import (
    BankTransactionRepository,
    ReconciliationRepository,
    date_between,
)
from backend.app.schemas.finance import PaymentIn
from backend.app.schemas.operations import ReconciliationOut
from backend.app.services.context import RequestContext
from backend.app.services.payment_service import LINKED_STATES, PaymentService
from backend.app.services.report_service import Column, Report
from backend.app.utils.dates import EARLIEST, DateRange, today, utcnow
from backend.app.utils.money import MAX_MONEY
from backend.app.utils.text import clean_text, name_similarity

CSV_COLUMNS = (
    "Transaction ID",
    "Transaction Date",
    "Description",
    "Amount",
    "Transaction Type",
    "Reference Number",
    "Customer Name",
)
MAX_ROWS = 5000
INVOICE_PATTERN = re.compile(r"INV-\d{4}-\d{4,}", re.IGNORECASE)

# Confidence weights; they add up to 100.
WEIGHT_REFERENCE, WEIGHT_AMOUNT, WEIGHT_CUSTOMER, WEIGHT_DATE = 45, 30, 15, 10
SUGGEST_AT, REVIEW_AT = 75, 45
NEAR_DAYS = 5
RECORDS_SHOWN = 500  # per response; SQL Server allows 2,100 parameters in one query
DUPLICATE_ENTRY = "Duplicate bank entry"
S = ReconciliationStatus

YEAR_FIRST = re.compile(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})")
YEAR_LAST = re.compile(r"(\d{1,2})([-/.])(\d{1,2})\2(\d{4})")


# --------------------------------------------------------------------- CSV ---
def _file_date_order(values: list[str]) -> str | None:
    """``dmy`` or ``mdy`` when some date in the file can only be read one way."""
    pairs = [(int(m[1]), int(m[3])) for m in map(YEAR_LAST.fullmatch, values) if m]
    day_first = any(first > 12 for first, _ in pairs)
    month_first = any(second > 12 for _, second in pairs)
    if day_first == month_first:
        return None
    return "dmy" if day_first else "mdy"


def parse_bank_date(text: str, order: str | None) -> date:
    """Read a statement date. Excel rewrites ISO dates in the computer's own format.

    Never guesses between day and month: ``order`` must settle an ambiguous date.
    """
    shown = clean_text(text, 30)
    hint = f"Transaction Date '{shown}' is not a date. Use YYYY-MM-DD."
    try:
        if match := YEAR_FIRST.fullmatch(text):
            return date(int(match[1]), int(match[2]), int(match[3]))
        if match := YEAR_LAST.fullmatch(text):
            first, second, year = int(match[1]), int(match[3]), int(match[4])
            if order is None and first != second:
                if max(first, second) <= 12:
                    raise BusinessRuleError(
                        f"Transaction Date '{shown}' could be day/month or month/day. "
                        "Choose the date order, or use YYYY-MM-DD."
                    )
                order = "dmy" if first > 12 else "mdy"
            day, month = (second, first) if order == "mdy" else (first, second)
            return date(year, month, day)
        return datetime.strptime(text.replace(" ", "-"), "%d-%b-%Y").date()
    except BusinessRuleError as exc:
        raise ValueError(exc.message) from None
    except ValueError:
        raise ValueError(hint) from None


def parse_bank_csv(
    content: bytes, max_bytes: int, base_currency: str = "USD", date_order: str = "auto"
) -> tuple[list[dict], list[dict], int]:
    """Validate an upload. Returns ``(valid_rows, errors, total_rows)``."""
    if len(content) > max_bytes:
        raise PayloadTooLarge(f"The file is larger than {max_bytes // 1024} KB.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise BusinessRuleError("The file is not UTF-8 text. Save it as 'CSV UTF-8'.") from exc
    if "\x00" in text:
        raise BusinessRuleError("The file contains binary data and is not a CSV.")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    try:
        headers = {(name or "").strip().lower(): name for name in reader.fieldnames or []}
        missing = [column for column in CSV_COLUMNS if column.lower() not in headers]
        if missing:
            raise BusinessRuleError(f"Missing CSV columns: {', '.join(missing)}.")
        rows, errors, seen, total = [], [], set(), 0
        records = list(itertools.islice(reader, MAX_ROWS + 1))
        if len(records) > MAX_ROWS:
            raise BusinessRuleError(f"A file may contain at most {MAX_ROWS} rows.")
        if date_order == "auto":
            dates = [(raw.get(headers["transaction date"]) or "").strip() for raw in records]
            order = _file_date_order(dates)
        else:
            order = date_order
        for number, raw in enumerate(records, start=2):
            # Excel often leaves rows of bare commas behind; they are not transactions.
            if not any(value.strip() for value in raw.values() if isinstance(value, str)):
                continue
            total += 1
            columns = [*CSV_COLUMNS, "Currency"] if "currency" in headers else CSV_COLUMNS
            values = {c: (raw.get(headers[c.lower()]) or "").strip() for c in columns}
            try:
                row = _parse_row(values, base_currency, order)
                if row["external_id"] in seen:
                    raise ValueError(f"Transaction ID '{row['external_id']}' is repeated in the file.")
            except ValueError as exc:
                errors.append({"row": number, "message": str(exc)})
                continue
            seen.add(row["external_id"])
            rows.append(row)
    except csv.Error as exc:
        raise BusinessRuleError(f"The CSV could not be read: {exc}.") from exc
    if total == 0:
        raise BusinessRuleError("The file contains no transactions.")
    return rows, errors, total


def _preview_row(row: dict, imported_at: datetime | None) -> dict:
    """A parsed row with what the import will do to it, and why."""
    if imported_at is None:
        return {**row, "import_status": "New", "note": ""}
    note = f"Skipped: Transaction ID already imported on {imported_at:%d %b %Y}"
    return {**row, "import_status": "Duplicate", "note": note}


def _parse_row(values: dict[str, str], base_currency: str, date_order: str | None) -> dict:
    external_id = clean_text(values["Transaction ID"], 100)
    if not external_id:
        raise ValueError("Transaction ID is empty.")
    when = parse_bank_date(values["Transaction Date"], date_order)
    if when > today():
        raise ValueError("Transaction Date is in the future.")
    if when < EARLIEST:
        raise ValueError(f"Transaction Date is before {EARLIEST.year}. Check the year.")
    kind = values["Transaction Type"].capitalize()
    if kind not in (BankTransactionType.CREDIT, BankTransactionType.DEBIT):
        raise ValueError(
            f"Transaction Type '{clean_text(values['Transaction Type'], 30)}' must be "
            "Credit (money in) or Debit (money out)."
        )
    try:
        amount = Decimal(values["Amount"].replace(",", ""))
    except InvalidOperation:
        raise ValueError(f"Amount '{clean_text(values['Amount'], 30)}' is not a number.") from None
    if not amount.is_finite():
        raise ValueError("Amount is not a number.")
    if amount < 0 and kind == BankTransactionType.DEBIT:
        amount = -amount  # many banks export withdrawals as negative numbers
    if amount <= 0:
        raise ValueError("Amount must be greater than zero.")
    if amount != amount.quantize(Decimal("0.01")) or amount > MAX_MONEY:
        raise ValueError("Amount must have at most two decimals and a reasonable size.")
    currency = values.get("Currency", "").upper() or base_currency
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError(f"Currency '{clean_text(currency, 10)}' must be a three-letter code such as EUR.")
    return {
        "external_id": external_id,
        "currency": currency,
        "transaction_date": when,
        "description": clean_text(values["Description"], 500),
        "amount": amount.quantize(Decimal("0.01")),
        "transaction_type": str(kind),
        "reference_number": clean_text(values["Reference Number"], 100),
        "customer_name": clean_text(values["Customer Name"], 200),
    }


# ----------------------------------------------------------------- scoring ---
@dataclass
class Candidate:
    """A possible match with its explanation."""

    score: Decimal
    reasons: list[str] = field(default_factory=list)
    match_type: str = ""
    invoice: Invoice | None = None
    payment: Payment | None = None
    expense: Expense | None = None
    needs_review: bool = False


def cited_invoices(tx: BankTransaction) -> set[str]:
    """Invoice numbers written in the reference or the description."""
    return {m.upper() for m in INVOICE_PATTERN.findall(f"{tx.reference_number} {tx.description}")}


def score_invoice(tx: BankTransaction, invoice: Invoice, similarity: float) -> Candidate:
    """Score a bank credit against an open invoice in the same currency."""
    result = Candidate(Decimal(0), invoice=invoice, match_type="Invoice payment")
    cited = cited_invoices(tx)
    if invoice.invoice_number.upper() in cited:
        result.score += WEIGHT_REFERENCE
        result.reasons.append(f"Cites invoice {invoice.invoice_number}")
    elif cited:
        result.reasons.append("Cites a different invoice number")
    if tx.amount == invoice.balance:
        result.score += WEIGHT_AMOUNT
        result.reasons.append("Amount equals the remaining balance")
    elif tx.amount < invoice.balance:
        result.match_type = "Partial payment"
        if invoice.invoice_number.upper() in cited:
            result.score += WEIGHT_AMOUNT * Decimal("0.6")
        result.reasons.append("Amount is lower than the balance: possible partial payment")
    else:
        result.needs_review = True
        result.reasons.append("Amount exceeds the remaining balance")
    if similarity >= 0.75:
        result.score += WEIGHT_CUSTOMER
        result.reasons.append(f"Customer name matches ({similarity:.0%})")
    elif tx.customer_name:
        result.reasons.append(f"Customer name differs ({similarity:.0%} similar)")
    if invoice.issue_date <= tx.transaction_date and abs((tx.transaction_date - invoice.due_date).days) <= 45:
        result.score += WEIGHT_DATE
        result.reasons.append("Date is plausible for this invoice")
    return result


def score_payment(tx: BankTransaction, payment: Payment, similarity: float) -> Candidate:
    """Score a bank credit against a payment that is already recorded (equal amounts)."""
    result = Candidate(
        Decimal(WEIGHT_AMOUNT),
        ["Amount equals a recorded payment"],
        "Existing payment",
        invoice=payment.invoice,
        payment=payment,
    )
    references = f"{tx.reference_number} {tx.description} {tx.external_id}".upper()
    if payment.transaction_reference.upper() in references:
        result.score += WEIGHT_REFERENCE
        result.reasons.append(f"Same transaction reference {payment.transaction_reference}")
    elif payment.invoice_number.upper() in references:
        result.score += WEIGHT_REFERENCE
        result.reasons.append(f"Cites invoice {payment.invoice_number}")
    if similarity >= 0.75:
        result.score += WEIGHT_CUSTOMER
        result.reasons.append(f"Customer name matches ({similarity:.0%})")
    gap = abs((tx.transaction_date - payment.payment_date).days)
    if gap <= NEAR_DAYS:
        result.score += WEIGHT_DATE
        result.reasons.append(f"Dates are {gap} day(s) apart")
    return result


def score_expense(tx: BankTransaction, expense: Expense) -> Candidate:
    """Score a bank debit against a recorded expense (equal amounts)."""
    result = Candidate(Decimal(WEIGHT_AMOUNT), ["Amount equals a recorded expense"], "Expense", expense=expense)
    similarity = max(name_similarity(tx.customer_name, expense.vendor), name_similarity(tx.description, expense.vendor))
    if similarity >= 0.75:
        result.score += WEIGHT_REFERENCE
        result.reasons.append(f"Vendor matches {expense.vendor}")
    gap = abs((tx.transaction_date - expense.expense_date).days)
    if gap <= NEAR_DAYS:
        result.score += WEIGHT_DATE + WEIGHT_CUSTOMER
        result.reasons.append(f"Dates are {gap} day(s) apart")
    return result


# ----------------------------------------------------------------- service ---
class ReconciliationService:
    """Imports statements, proposes matches and applies human decisions."""

    def __init__(self, ctx: RequestContext) -> None:
        self.ctx = ctx
        self.repo = ReconciliationRepository(ctx.db, ctx.org_id)
        self.transactions = BankTransactionRepository(ctx.db, ctx.org_id)
        self.invoices = InvoiceRepository(ctx.db, ctx.org_id)

    # -- import ------------------------------------------------------------
    def import_csv(self, content: bytes, preview: bool, date_order: str = "auto") -> dict:
        """Validate and (unless previewing) store a bank statement."""
        self.ctx.require(Permission.RECONCILIATION_WRITE)
        rows, errors, total = parse_bank_csv(
            content, self.ctx.settings.max_upload_bytes, self.ctx.base_currency, date_order
        )
        known = dict(
            self.ctx.db.execute(
                select(BankTransaction.external_id, BankTransaction.created_at).where(
                    BankTransaction.organization_id == self.ctx.org_id
                )
            ).all()
        )
        fresh = [row for row in rows if row["external_id"] not in known]
        batch = f"{utcnow():%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}"
        if not preview and fresh:
            try:
                with self.ctx.transaction() as db:
                    db.add_all(
                        BankTransaction(organization_id=self.ctx.org_id, import_batch=batch, **row) for row in fresh
                    )
                    db.flush()
                    self.ctx.audit("bank.imported", "bank_transaction", rows=len(fresh), batch=batch)
                    self.ctx.notify(
                        "reconciliation",
                        "Bank statement imported",
                        f"{len(fresh)} transactions are ready for analysis.",
                    )
            except IntegrityError as exc:
                raise ConflictError("Another import stored these transactions first. Try again.") from exc
        return {
            "preview": preview,
            "batch": "" if preview else batch,
            "total_rows": total,
            "valid_rows": len(rows),
            "imported": 0 if preview else len(fresh),
            "duplicates": len(rows) - len(fresh),
            "errors": errors[:100],
            "rows": [_preview_row(row, known.get(row["external_id"])) for row in rows[:200]],
        }

    # -- analysis ------------------------------------------------------------
    def analyze(self) -> dict:
        """Propose matches for every unmatched transaction. Changes no financial record."""
        self.ctx.require(Permission.RECONCILIATION_WRITE)
        db = self.ctx.db
        with self.ctx.transaction():
            pending = list(
                db.scalars(
                    self.transactions.query()
                    .where(BankTransaction.status == S.UNMATCHED.value)
                    .order_by(BankTransaction.id)
                )
            )
            everything = list(db.scalars(self.transactions.query().order_by(BankTransaction.id)))
            linked = self._linked_ids()
            # A person already decided that these are not duplicates.
            cleared = set(
                db.scalars(
                    select(ReconciliationRecord.bank_transaction_id).where(
                        ReconciliationRecord.organization_id == self.ctx.org_id,
                        ReconciliationRecord.match_type == DUPLICATE_ENTRY,
                        ReconciliationRecord.status == S.REJECTED.value,
                    )
                )
            )
            open_invoices = [
                (i, i.invoice_number.upper(), i.balance, i.currency) for i in self.invoices.open_invoices()
            ]
            payments, expenses = defaultdict(list), defaultdict(list)
            for payment in PaymentRepository(db, self.ctx.org_id).completed():
                if payment.id not in linked["payment"]:
                    payments[(payment.amount, payment.currency)].append(payment)
            for expense in ExpenseRepository(db, self.ctx.org_id).in_range():
                if expense.id not in linked["expense"]:
                    expenses[(expense.amount, expense.currency)].append(expense)
            similarity: dict[tuple[str, str], float] = {}

            def similar(left: str, right: str) -> float:
                if (left, right) not in similarity:
                    similarity[(left, right)] = name_similarity(left, right)
                return similarity[(left, right)]

            created, counts = [], Counter()
            for tx in pending:
                duplicate = None if tx.id in cleared else self._find_duplicate(tx, everything)
                if duplicate is not None:
                    status = S.DUPLICATE
                    best = Candidate(
                        Decimal(90),
                        [f"Same amount, type and details as bank transaction {duplicate.external_id}"],
                        DUPLICATE_ENTRY,
                    )
                else:
                    same = (tx.amount, tx.currency)
                    if tx.transaction_type == BankTransactionType.DEBIT:
                        candidates = [score_expense(tx, e) for e in expenses[same]]
                    else:
                        cited = cited_invoices(tx)
                        # Without a cited number or an equal amount, an invoice cannot reach REVIEW_AT.
                        candidates = [
                            score_payment(tx, p, similar(tx.customer_name, p.customer_name)) for p in payments[same]
                        ] + [
                            score_invoice(tx, i, similar(tx.customer_name, i.customer_name))
                            for i, number, balance, currency in open_invoices
                            if currency == tx.currency and (balance == tx.amount or number in cited)
                        ]
                    # On equal scores an existing payment wins, which avoids double counting.
                    best = max(candidates, key=lambda c: (c.score, c.payment is not None), default=None)
                    if best is None or best.score < REVIEW_AT:
                        counts[S.UNMATCHED] += 1
                        continue
                    certain = best.score >= SUGGEST_AT and not best.needs_review
                    status = S.SUGGESTED if certain else S.NEEDS_REVIEW
                    if best.payment is not None:
                        payments[same].remove(best.payment)
                    if best.expense is not None:
                        expenses[same].remove(best.expense)
                tx.status = status.value
                counts[status] += 1
                created.append(self._add_record(tx, best, status))
            self.ctx.audit(
                "reconciliation.analyzed",
                "bank_transaction",
                analyzed=len(pending),
                proposed=len(created),
            )
        return {
            "analyzed": len(pending),
            "suggested": counts[S.SUGGESTED],
            "needs_review": counts[S.NEEDS_REVIEW],
            "duplicates": counts[S.DUPLICATE],
            "unmatched": counts[S.UNMATCHED],
            "records": self.by_ids([r.id for r in created][:RECORDS_SHOWN]),
        }

    def _add_record(self, tx: BankTransaction, best: Candidate, status: S) -> ReconciliationRecord:
        return self.repo.add(
            ReconciliationRecord(
                bank_transaction_id=tx.id,
                invoice_id=best.invoice.id if best.invoice else None,
                payment_id=best.payment.id if best.payment else None,
                expense_id=best.expense.id if best.expense else None,
                match_type=best.match_type,
                confidence=best.score,
                reasons=best.reasons,
                status=status.value,
                proposed_by_id=self.ctx.user.id,
            )
        )

    def _linked_ids(self) -> dict[str, set[int]]:
        """Payments and expenses already claimed by a live record."""
        rows = self.ctx.db.execute(
            select(ReconciliationRecord.payment_id, ReconciliationRecord.expense_id).where(
                ReconciliationRecord.organization_id == self.ctx.org_id,
                ReconciliationRecord.status.in_(LINKED_STATES),
            )
        ).all()
        return {
            "payment": {p for p, _ in rows if p is not None},
            "expense": {e for _, e in rows if e is not None},
        }

    @staticmethod
    def _find_duplicate(tx: BankTransaction, others: list[BankTransaction]) -> BankTransaction | None:
        """Earlier transaction that looks like the same movement under another id."""
        for other in others:
            if other.id >= tx.id:
                return None  # ordered by id: nothing earlier is left
            if (
                other.amount == tx.amount
                and other.currency == tx.currency
                and other.transaction_type == tx.transaction_type
                and other.reference_number == tx.reference_number
                and other.customer_name.lower() == tx.customer_name.lower()
                and (tx.reference_number or tx.customer_name)
                and abs((other.transaction_date - tx.transaction_date).days) <= 3
            ):
                return other
        return None

    # -- manual matching -------------------------------------------------------
    def manual_match(self, transaction_id: int, invoice_id: int) -> ReconciliationOut:
        """Propose a specific invoice. The match still needs approval."""
        self.ctx.require(Permission.RECONCILIATION_WRITE)
        with self.ctx.transaction() as db:
            tx = self._lock_transaction(transaction_id)
            if tx.status == S.MATCHED:
                raise ConflictError("This transaction is already matched.")
            if tx.transaction_type != BankTransactionType.CREDIT:
                raise BusinessRuleError("Only incoming (credit) transactions can be matched to invoices.")
            invoice = self.invoices.get(invoice_id)
            if not invoice.is_open:
                raise BusinessRuleError(f"Invoice {invoice.invoice_number} is not awaiting payment.")
            if tx.currency != invoice.currency:
                raise BusinessRuleError(
                    f"The transaction is in {tx.currency} but invoice {invoice.invoice_number} "
                    f"is in {invoice.currency}."
                )
            if tx.amount > invoice.balance:
                raise BusinessRuleError(
                    "The transaction exceeds the invoice balance of "
                    f"{self.ctx.format_money(invoice.balance, invoice.currency)}."
                )
            candidate = score_invoice(tx, invoice, name_similarity(tx.customer_name, invoice.customer_name))
            candidate.reasons.insert(0, f"Selected manually by {self.ctx.user.full_name}")
            for record in db.scalars(
                self.repo.query().where(
                    ReconciliationRecord.bank_transaction_id == tx.id,
                    ReconciliationRecord.status.in_((S.SUGGESTED.value, S.NEEDS_REVIEW.value, S.DUPLICATE.value)),
                )
            ):
                self._close(record, S.REJECTED)
            candidate.match_type = f"Manual: {candidate.match_type}"
            record = self._add_record(tx, candidate, S.SUGGESTED)
            tx.status = S.SUGGESTED.value
            self.ctx.audit(
                "reconciliation.manual_match",
                "reconciliation",
                record.id,
                transaction=tx.external_id,
                invoice=invoice.invoice_number,
            )
        return self.present(self.repo.get(record.id))

    # -- decisions -----------------------------------------------------------------
    def _lock_transaction(self, transaction_id: int) -> BankTransaction:
        self.ctx.db.execute(
            update(BankTransaction)
            .where(
                BankTransaction.id == transaction_id,
                BankTransaction.organization_id == self.ctx.org_id,
            )
            .values(updated_at=utcnow())
            .execution_options(synchronize_session=False)
        )
        tx = self.ctx.db.scalar(
            self.transactions.query()
            .where(BankTransaction.id == transaction_id)
            .execution_options(populate_existing=True)
        )
        return tx or self.transactions.get(transaction_id)

    def _close(self, record: ReconciliationRecord, status: S) -> None:
        record.status = status.value
        record.reviewed_by_id = self.ctx.user.id
        record.reviewed_at = utcnow()

    def _locked_record(self, record_id: int) -> tuple[ReconciliationRecord, BankTransaction]:
        tx = self._lock_transaction(self.repo.get(record_id).bank_transaction_id)
        record = self.ctx.db.scalar(
            self.repo.query().where(ReconciliationRecord.id == record_id).execution_options(populate_existing=True)
        )
        return record, tx

    def approve(self, record_id: int, exchange_rate: Decimal | None = None) -> ReconciliationRecord:
        """Apply one match: link the existing record or create the payment, atomically."""
        self.ctx.require(Permission.RECONCILIATION_APPROVE)
        with self.ctx.transaction() as db:
            record, tx = self._locked_record(record_id)
            if record.status not in (S.SUGGESTED, S.NEEDS_REVIEW):
                raise ConflictError(f"A record with status '{record.status}' cannot be approved.")
            if self.ctx.org_settings.require_second_approver and record.proposed_by_id == self.ctx.user.id:
                raise PermissionDenied("You proposed this match, so another administrator has to approve it.")
            if record.payment_id is not None:
                self._check_unlinked(ReconciliationRecord.payment_id, record.payment_id)
                if record.payment.status != PaymentStatus.COMPLETED:
                    raise ConflictError("The linked payment has been voided.")
            elif record.expense_id is not None:
                self._check_unlinked(ReconciliationRecord.expense_id, record.expense_id)
                if (record.expense.amount, record.expense.currency) != (tx.amount, tx.currency):
                    raise ConflictError("The expense amount has changed since this match was proposed. Reject it.")
            else:
                record.payment_id = self._create_payment(record, tx, exchange_rate).id
            self._close(record, S.MATCHED)
            tx.status = S.MATCHED.value
            self.ctx.audit(
                "reconciliation.approved",
                "reconciliation",
                record.id,
                transaction=tx.external_id,
                amount=tx.amount,
            )
            db.flush()
        return record

    def own_proposal_among(self, record_ids: list[int]) -> bool:
        """Whether the current user proposed any of these records that still await a decision."""
        return (
            self.ctx.db.scalar(
                select(ReconciliationRecord.id)
                .where(
                    ReconciliationRecord.organization_id == self.ctx.org_id,
                    ReconciliationRecord.id.in_(record_ids),
                    ReconciliationRecord.proposed_by_id == self.ctx.user.id,
                    ReconciliationRecord.status.in_((S.SUGGESTED.value, S.NEEDS_REVIEW.value)),
                )
                .limit(1)
            )
            is not None
        )

    def _check_unlinked(self, column, value: int) -> None:
        taken = self.ctx.db.scalar(
            select(func.count()).where(
                ReconciliationRecord.organization_id == self.ctx.org_id,
                column == value,
                ReconciliationRecord.status == S.MATCHED.value,
            )
        )
        if taken:
            raise ConflictError("That record is already matched to another bank transaction.")

    def _create_payment(
        self, record: ReconciliationRecord, tx: BankTransaction, exchange_rate: Decimal | None
    ) -> Payment:
        invoice = self.invoices.lock(record.invoice_id)
        linked = self._linked_ids()["payment"]
        for payment in invoice.payments:
            if (
                payment.status == PaymentStatus.COMPLETED
                and payment.id not in linked
                and payment.amount == tx.amount
                and abs((payment.payment_date - tx.transaction_date).days) <= NEAR_DAYS
            ):
                raise ConflictError(
                    f"Payment {payment.transaction_reference} already looks like this transaction. "
                    "Reject this match to avoid counting the money twice."
                )
        # The bank's own transaction id is unique; the free-text reference may not be.
        # After a voided payment the id is taken, so the new payment gets a suffix.
        reference = tx.external_id
        if any(p.transaction_reference == reference and p.status == PaymentStatus.VOIDED for p in self._payments(tx)):
            reference = f"{reference[:85]}-R{record.id}"
        return PaymentService(self.ctx).apply(
            PaymentIn(
                invoice_id=invoice.id,
                payment_date=tx.transaction_date,
                amount=tx.amount,
                # One rate may cover a batch, so it applies to foreign invoices only.
                exchange_rate=exchange_rate if invoice.currency != self.ctx.base_currency else None,
                payment_method=PaymentMethod.BANK_TRANSFER,
                transaction_reference=reference,
                notes=f"Created by bank reconciliation of {tx.external_id}.",
            ),
            idempotency_key=f"bank-transaction-{tx.id}-{record.id}",
        )

    def _payments(self, tx: BankTransaction) -> list[Payment]:
        """Payments that carry this transaction's id as their reference."""
        repo = PaymentRepository(self.ctx.db, self.ctx.org_id)
        return list(self.ctx.db.scalars(repo.query().where(Payment.transaction_reference == tx.external_id)))

    def reopen(self, transaction_id: int) -> BankTransaction:
        """Put a rejected transaction back in the queue for analysis."""
        self.ctx.require(Permission.RECONCILIATION_WRITE)
        with self.ctx.transaction():
            tx = self._lock_transaction(transaction_id)
            if tx.status != S.REJECTED:
                raise ConflictError(f"Only rejected transactions can be reopened; this one is {tx.status.lower()}.")
            tx.status = S.UNMATCHED.value
            self.ctx.audit("reconciliation.reopened", "bank_transaction", tx.id, transaction=tx.external_id)
        return tx

    def reject(self, record_id: int) -> ReconciliationRecord:
        """Decline a proposal; no financial record changes."""
        self.ctx.require(Permission.RECONCILIATION_WRITE)
        with self.ctx.transaction():
            record, tx = self._locked_record(record_id)
            if record.status not in (S.SUGGESTED, S.NEEDS_REVIEW, S.DUPLICATE):
                raise ConflictError(f"A record with status '{record.status}' cannot be rejected.")
            self._close(record, S.REJECTED)
            tx.status = S.REJECTED.value
            self.ctx.audit("reconciliation.rejected", "reconciliation", record.id, transaction=tx.external_id)
        return record

    def decide(self, record_ids: list[int], approve: bool, exchange_rate: Decimal | None = None) -> dict:
        """Decide several records; each one succeeds or fails on its own."""
        needed = Permission.RECONCILIATION_APPROVE if approve else Permission.RECONCILIATION_WRITE
        self.ctx.require(needed)
        succeeded, failed = [], []
        for record_id in dict.fromkeys(record_ids):
            try:
                if approve:
                    self.approve(record_id, exchange_rate)
                else:
                    self.reject(record_id)
                succeeded.append(record_id)
            except AppError as exc:
                failed.append({"record_id": record_id, "message": exc.message})
        return {"succeeded": succeeded, "failed": failed}

    # -- queries -------------------------------------------------------------------
    def history(self, status: str | None = None, **paging) -> tuple[list[ReconciliationOut], int]:
        """Reconciliation records, newest first."""
        self.ctx.require(Permission.RECONCILIATION_READ)
        conditions = [ReconciliationRecord.status == status] if status else []
        rows, total = self.repo.search(conditions, **paging)
        return [self.present(row) for row in rows], total

    def by_ids(self, record_ids: list[int]) -> list[ReconciliationOut]:
        """The given records of this organization, in order."""
        self.ctx.require(Permission.RECONCILIATION_READ)
        rows, _ = self.repo.search([ReconciliationRecord.id.in_(record_ids)], page_size=None, descending=False)
        return [self.present(row) for row in rows]

    @staticmethod
    def impact(records: list[ReconciliationOut]) -> dict:
        """What approving the records would change."""
        waiting = [r for r in records if r.status in (S.SUGGESTED, S.NEEDS_REVIEW)]
        payments = [r for r in waiting if r.payment_id is None and r.expense_id is None]
        amounts: dict[str, Decimal] = {}
        for record in payments:
            tx = record.bank_transaction
            amounts[tx.currency] = amounts.get(tx.currency, Decimal(0)) + tx.amount
        return {
            "payments_to_record": len(payments),
            "records_to_link": len(waiting) - len(payments),
            "amounts": amounts,
            "invoices": sorted({r.invoice_number for r in payments if r.invoice_number}),
        }

    def list_transactions(self, status: str | None = None, **paging):
        """Imported bank transactions, newest first."""
        self.ctx.require(Permission.RECONCILIATION_READ)
        conditions = [BankTransaction.status == status] if status else []
        return self.transactions.search(conditions, **paging)

    def status_counts(self) -> dict[str, int]:
        """Number of bank transactions per status."""
        self.ctx.require(Permission.RECONCILIATION_READ)
        rows = self.ctx.db.execute(
            select(BankTransaction.status, func.count())
            .where(BankTransaction.organization_id == self.ctx.org_id)
            .group_by(BankTransaction.status)
        ).all()
        return {status.value: dict(rows).get(status.value, 0) for status in S}

    # -- books and bank ----------------------------------------------------------
    def tie_out(self, start: date | None = None, end: date | None = None) -> dict:
        """What the bank shows that the books do not, and the other way round. Changes nothing.

        Only the dates covered by the imported statements are compared, unless a
        range is given. Cash payments and expenses never reach a bank and are left out.
        """
        self.ctx.require(Permission.RECONCILIATION_READ)
        db, org_id = self.ctx.db, self.ctx.org_id
        first, last = db.execute(
            select(func.min(BankTransaction.transaction_date), func.max(BankTransaction.transaction_date)).where(
                BankTransaction.organization_id == org_id
            )
        ).one()
        if first is None:
            return {"start_date": None, "end_date": None, "currencies": [], "bank_only": [], "books_only": []}
        start, end = start or first, end or last
        if end < start:
            raise BusinessRuleError("The end date is before the start date.")

        def matched(column):
            return select(column).where(
                ReconciliationRecord.organization_id == org_id,
                ReconciliationRecord.status == S.MATCHED.value,
                column.is_not(None),
            )

        def line(where, when, kind, reference, party, detail, currency, amount) -> dict:
            return {
                "where": where,
                "date": when,
                "type": kind,
                "reference": reference,
                "party": party,
                "detail": detail,
                "currency": currency,
                "amount": amount,  # positive is money in, negative is money out
                "age_days": (today() - when).days,
            }

        transactions = db.scalars(
            self.transactions.query()
            .where(
                *date_between(BankTransaction.transaction_date, start, end),
                BankTransaction.id.not_in(matched(ReconciliationRecord.bank_transaction_id)),
            )
            .order_by(BankTransaction.transaction_date, BankTransaction.id)
        )
        bank_only = [
            line(
                "Bank only",
                t.transaction_date,
                "Money in" if t.transaction_type == BankTransactionType.CREDIT else "Money out",
                t.external_id,
                t.customer_name or t.description,
                t.status,
                t.currency,
                t.amount if t.transaction_type == BankTransactionType.CREDIT else -t.amount,
            )
            for t in transactions
        ]
        payments = db.scalars(
            PaymentRepository(db, org_id)
            .query()
            .where(
                Payment.status == PaymentStatus.COMPLETED.value,
                Payment.payment_method != PaymentMethod.CASH.value,
                *date_between(Payment.payment_date, start, end),
                Payment.id.not_in(matched(ReconciliationRecord.payment_id)),
            )
            .options(joinedload(Payment.invoice), joinedload(Payment.customer))
        )
        books_only = [
            line(
                "Books only",
                p.payment_date,
                "Payment",
                p.transaction_reference,
                p.customer_name,
                p.invoice_number,
                p.currency,
                p.amount,
            )
            for p in payments
        ]
        expenses = db.scalars(
            ExpenseRepository(db, org_id)
            .query()
            .where(
                Expense.payment_method != PaymentMethod.CASH.value,
                *date_between(Expense.expense_date, start, end),
                Expense.id.not_in(matched(ReconciliationRecord.expense_id)),
            )
        )
        books_only += [
            line(
                "Books only",
                e.expense_date,
                "Expense",
                e.reference or f"EXP-{e.id}",
                e.vendor,
                e.category,
                e.currency,
                -e.amount,
            )
            for e in expenses
        ]
        books_only.sort(key=lambda row: (row["date"], row["type"], row["reference"]))

        def money_in_and_out(rows: list[dict], code: str) -> tuple[int, Decimal, Decimal]:
            amounts = [row["amount"] for row in rows if row["currency"] == code]
            received = sum((a for a in amounts if a > 0), Decimal("0.00"))
            paid = -sum((a for a in amounts if a < 0), Decimal("0.00"))
            return len(amounts), received, paid

        currencies = []
        for code in sorted({row["currency"] for row in bank_only + books_only}):
            bank_count, bank_in, bank_out = money_in_and_out(bank_only, code)
            books_count, books_in, books_out = money_in_and_out(books_only, code)
            currencies.append(
                {
                    "currency": code,
                    "bank_count": bank_count,
                    "bank_in": bank_in,
                    "bank_out": bank_out,
                    "books_count": books_count,
                    "books_in": books_in,
                    "books_out": books_out,
                    "difference": (bank_in - bank_out) - (books_in - books_out),
                }
            )
        return {
            "start_date": start,
            "end_date": end,
            "currencies": currencies,
            "bank_only": bank_only,
            "books_only": books_only,
        }

    def tie_out_report(self, start: date | None = None, end: date | None = None) -> Report:
        """The books and bank check as a downloadable table."""
        data = self.tie_out(start, end)
        return Report(
            title="Books and bank check",
            organization=self.ctx.user.organization.name,
            currency=self.ctx.base_currency,
            columns=[
                Column("where", "Where"),
                Column("date", "Date", "date"),
                Column("type", "Type"),
                Column("reference", "Reference"),
                Column("party", "Party"),
                Column("detail", "Detail"),
                Column("currency", "Currency"),
                Column("amount", "Amount", "money"),
                Column("age_days", "Age (days)", "int"),
            ],
            rows=data["bank_only"] + data["books_only"],
            summary=[(f"Unexplained difference ({c['currency']})", c["difference"]) for c in data["currencies"]],
            period=DateRange(data["start_date"], data["end_date"]) if data["start_date"] else None,
            note="Each amount is in its own currency. Money out is negative. Cash is not included.",
        )

    def present(self, record: ReconciliationRecord) -> ReconciliationOut:
        """Response model with a plain-language description of the proposed action."""
        out = ReconciliationOut.model_validate(record, from_attributes=True)
        amount = self.ctx.format_money(record.bank_transaction.amount, record.bank_transaction.currency)
        if record.invoice:
            out.invoice_number = record.invoice.invoice_number
            out.invoice_customer = record.invoice.customer_name
            out.invoice_balance = record.invoice.balance
            out.invoice_currency = record.invoice.currency
        if record.status == S.DUPLICATE:
            out.proposed_action = "No action: likely a repeated bank entry"
        elif record.payment:
            out.proposed_action = f"Link to recorded payment {record.payment.transaction_reference}"
        elif record.expense:
            out.proposed_action = f"Link to expense: {record.expense.vendor}"
        elif record.invoice:
            out.proposed_action = f"Record a {amount} payment on {record.invoice.invoice_number}"
        return out
