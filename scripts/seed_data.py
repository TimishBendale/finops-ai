"""Populate a development database with synthetic, internally consistent data.

Usage: python scripts/seed_data.py [--reset-demo-passwords]

* Deterministic: the same seed produces the same data relative to today's date.
* Idempotent: nothing happens when the demo organization already exists.
* Refuses to run when APP_ENV=production.
"""

from __future__ import annotations

import argparse
import random
import secrets
import sys
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.config import Settings, get_settings
from backend.app.core.permissions import Role
from backend.app.core.security import hash_password
from backend.app.models import (
    AuditLog,
    BankTransaction,
    Customer,
    Expense,
    Invoice,
    InvoiceItem,
    InvoiceSequence,
    Notification,
    Organization,
    OrganizationSettings,
    Payment,
    User,
)
from backend.app.models.enums import InvoiceStatus, PaymentMethod, ReconciliationStatus
from backend.app.services.context import RequestContext
from backend.app.services.payment_service import refresh_payment_state
from backend.app.services.reconciliation_service import ReconciliationService
from backend.app.utils.dates import add_months, month_end, today
from backend.app.utils.money import calculate_invoice_totals, money

RANDOM_SEED = 20_240_601
DEMO_ORG = "Meridian Peak Consulting (Demo)"
INVOICE_COUNT = 165
DEMO_USERS = (
    ("admin@demo.example.com", "Avery Morgan", Role.ADMIN, "demo_admin_password"),
    ("accountant@demo.example.com", "Jordan Lee", Role.ACCOUNTANT, "demo_accountant_password"),
    ("viewer@demo.example.com", "Riley Chen", Role.VIEWER, "demo_viewer_password"),
)
COMPANIES = (
    ("Bluebird Logistics LLC", "Dana Whitfield", "Denver", "Colorado", "United States"),
    ("Copperleaf Studios Inc", "Marcus Oyelaran", "Austin", "Texas", "United States"),
    ("Harborline Foods Ltd", "Priya Raman", "Portland", "Oregon", "United States"),
    ("Silverpine Robotics Inc", "Elena Petrov", "Boston", "Massachusetts", "United States"),
    ("Quillstone Publishing", "Theo Laurent", "Chicago", "Illinois", "United States"),
    ("Tidewater Marine Supply", "Grace Kimura", "Seattle", "Washington", "United States"),
    ("Emberfield Energy Corp", "Omar Haddad", "Houston", "Texas", "United States"),
    ("Larkspur Health Partners", "Naomi Brandt", "Nashville", "Tennessee", "United States"),
    ("Ironwood Construction Co", "Diego Salazar", "Phoenix", "Arizona", "United States"),
    ("Juniper & Vale Interiors", "Sofia Lindqvist", "Atlanta", "Georgia", "United States"),
    ("Cloudmere Analytics", "Arjun Mehta", "San Jose", "California", "United States"),
    ("Fernhollow Organics", "Hannah Doyle", "Madison", "Wisconsin", "United States"),
    ("Granite Bay Outfitters", "Lucas Moreau", "Salt Lake City", "Utah", "United States"),
    ("Willowmark Education", "Aisha Farouk", "Raleigh", "North Carolina", "United States"),
    ("Northgate Textiles Ltd", "Peter Nowak", "Toronto", "Ontario", "Canada"),
    ("Redthorn Security Group", "Camila Duarte", "Miami", "Florida", "United States"),
    ("Saffron Lane Catering", "Imran Qureshi", "Philadelphia", "Pennsylvania", "United States"),
    ("Oakhaven Realty Partners", "Julia Hartmann", "Charlotte", "North Carolina", "United States"),
    ("Starling Freight Systems", "Ben Okafor", "Memphis", "Tennessee", "United States"),
    ("Velvet Harbor Hotels", "Mei Tanaka", "San Diego", "California", "United States"),
    ("Pinnacle Rowe Legal", "Rachel Abrams", "New York", "New York", "United States"),
    ("Mossbridge Pharma Inc", "Viktor Hansen", "Newark", "New Jersey", "United States"),
    ("Goldfinch Media Group", "Tessa Nguyen", "Los Angeles", "California", "United States"),
    ("Summit Arc Fitness", "Caleb Turner", "Boise", "Idaho", "United States"),
    ("Riverbend Auto Parts", "Leila Karimi", "Detroit", "Michigan", "United States"),
)
SERVICES = (
    ("Financial process review", 1200, 3200),
    ("ERP configuration", 1400, 4200),
    ("Data migration support", 900, 2600),
    ("Monthly advisory retainer", 1500, 2500),
    ("Dashboard development", 1100, 3400),
    ("Staff training session", 450, 1100),
    ("Compliance assessment", 1000, 2800),
    ("Integration maintenance", 350, 900),
    ("Cost optimisation workshop", 700, 1700),
)
MONTHLY_EXPENSES = (
    ("Salaries", "Brightdesk Payroll", "Monthly payroll", 31000, 0.02, 27),
    ("Rent", "Crestview Properties", "Office rent", 5200, 0.0, 1),
    ("Utilities", "Cascade Power & Water", "Electricity and water", 640, 0.15, 12),
    ("Software subscriptions", "Nimbus Cloud Services", "Cloud and software licences", 2350, 0.05, 5),
    ("Marketing", "Lantern Creative Agency", "Digital campaigns", 2600, 0.12, 16),
    ("Transportation", "Wayfarer Travel Desk", "Client travel", 980, 0.25, 20),
    ("Office supplies", "Paper Crane Supplies", "Stationery and consumables", 310, 0.3, 9),
)
METHOD_WEIGHTS = {"Bank Transfer": 55, "Credit Card": 22, "Check": 12, "Debit Card": 7, "Cash": 2, "Other": 2}


class DemoDataBuilder:
    """Builds the whole demo organization in one transaction."""

    def __init__(self, db: Session, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.rng = random.Random(RANDOM_SEED)
        self.now = today()
        self.first_month = add_months(self.now, -13)
        self.payment_number = 0

    # -- helpers -----------------------------------------------------------
    @staticmethod
    def _stamp(day: date) -> datetime:
        return datetime.combine(day, time(9, 30))

    def _between(self, low: int, high: int) -> Decimal:
        """Random amount in steps of 5, which looks like a real price list."""
        return Decimal(self.rng.randrange(low, high + 1, 5))

    # -- identity --------------------------------------------------------------
    def organization(self) -> None:
        self.org = Organization(name=DEMO_ORG, is_demo=True)
        self.db.add(self.org)
        self.db.flush()
        self.db.add(
            OrganizationSettings(
                organization_id=self.org.id,
                currency_code="USD",
                address="200 Demo Plaza, Suite 400, Denver, CO 80202",
                contact_email="billing@demo.example.com",
                default_tax_rate=Decimal("8.25"),
                default_payment_terms_days=30,
                opening_cash_balance=Decimal("85000.00"),
                low_cash_threshold=Decimal("60000.00"),
                invite_code=secrets.token_urlsafe(12),
            )
        )
        self.users = {}
        for email, name, role, key in DEMO_USERS:
            password = getattr(self.settings, key)
            if not password:
                raise RuntimeError(f"{key.upper()} is not set. Run 'python run.py' or fill in .env.")
            user = User(
                organization_id=self.org.id,
                email=email,
                full_name=name,
                role=role.value,
                hashed_password=hash_password(password, self.settings.bcrypt_rounds),
            )
            self.db.add(user)
            self.users[role] = user
        self.db.flush()

    # -- customers and invoices ------------------------------------------------
    def customers(self) -> None:
        self.customer_rows = []
        for index, (company, contact, city, state, country) in enumerate(COMPANIES):
            slug = company.lower().split()[0].strip("&,.")
            row = Customer(
                organization_id=self.org.id,
                customer_name=contact,
                company_name=company,
                email=f"accounts@{slug}.example.com",
                phone=f"+1 555 01{index:02d}",
                billing_address=f"{self.rng.randint(10, 990)} {self.rng.choice(['Market', 'Lakeview', 'Union', 'Mill'])} Street",
                city=city,
                state=state,
                country=country,
                postal_code=f"{self.rng.randint(10000, 98999)}",
                payment_terms_days=self.rng.choice([15, 30, 30, 30, 45]),
                credit_limit=Decimal(self.rng.choice([15000, 25000, 40000, 60000])),
                status="Inactive" if index == len(COMPANIES) - 1 else "Active",
                created_at=self._stamp(self.first_month),
            )
            self.customer_rows.append(row)
        self.db.add_all(self.customer_rows)
        self.db.flush()

    def invoices(self) -> None:
        span = (self.now - self.first_month).days
        # The square root skews dates towards today: a gently growing business.
        dates = sorted(
            self.first_month + timedelta(days=int(span * self.rng.random() ** 0.85)) for _ in range(INVOICE_COUNT)
        )
        weights = [6, 5, 5, 4, 4] + [2] * 20
        counters: dict[int, int] = {}
        self.invoice_rows = []
        for index, issued in enumerate(dates):
            customer = self.rng.choices(self.customer_rows, weights)[0]
            lines = []
            for name, low, high in self.rng.sample(SERVICES, self.rng.choice([2, 2, 3])):
                lines.append((name, Decimal(self.rng.choice([1, 1, 1, 2])), self._between(low, high)))
            if index == INVOICE_COUNT // 2:  # one very large project, visible to anomaly detection
                lines.append(("Enterprise transformation programme", Decimal(1), Decimal("38500.00")))
            discount = self.rng.choice([Decimal(0)] * 5 + [Decimal(100), Decimal(250)])
            totals = calculate_invoice_totals([(q, p) for _, q, p in lines], discount, Decimal("8.25"))
            counters[issued.year] = counters.get(issued.year, 0) + 1
            invoice = Invoice(
                organization_id=self.org.id,
                customer_id=customer.id,
                invoice_number=f"INV-{issued.year}-{counters[issued.year]:04d}",
                issue_date=issued,
                due_date=issued + timedelta(days=customer.payment_terms_days),
                subtotal=totals.subtotal,
                discount=totals.discount,
                tax_rate=Decimal("8.25"),
                tax_amount=totals.tax_amount,
                total_amount=totals.total,
                amount_paid=Decimal(0),
                payment_state=InvoiceStatus.PENDING.value,
                notes="Thank you for your business.",
                created_by_id=self.users[Role.ACCOUNTANT].id,
                created_at=self._stamp(issued),
                items=[
                    InvoiceItem(description=n, quantity=q, unit_price=p, line_total=t)
                    for (n, q, p), t in zip(lines, totals.line_totals, strict=True)
                ],
            )
            self.invoice_rows.append(invoice)
        self.db.add_all(self.invoice_rows)
        self.db.add_all(
            InvoiceSequence(organization_id=self.org.id, sequence_year=year, last_number=number)
            for year, number in counters.items()
        )
        self.db.flush()

    # -- payments -----------------------------------------------------------------
    def _pay(self, invoice: Invoice, amount: Decimal, when: date, method: str | None = None) -> Payment:
        when = min(max(when, invoice.issue_date), self.now)
        self.payment_number += 1
        payment = Payment(
            organization_id=self.org.id,
            invoice_id=invoice.id,
            customer_id=invoice.customer_id,
            payment_date=when,
            amount=amount,
            payment_method=method or self.rng.choices(list(METHOD_WEIGHTS), list(METHOD_WEIGHTS.values()))[0],
            transaction_reference=f"TRX-{when:%y%m%d}-{self.payment_number:04d}",
            created_by_id=self.users[Role.ACCOUNTANT].id,
            created_at=self._stamp(when),
        )
        self.db.add(payment)
        self.payment_rows.append(payment)
        invoice.amount_paid += amount
        refresh_payment_state(invoice)
        return payment

    def payments(self) -> None:
        self.payment_rows: list[Payment] = []
        double_paid = False
        for index, invoice in enumerate(self.invoice_rows):
            roll = self.rng.random()
            late = (self.now - invoice.due_date).days
            large = index == INVOICE_COUNT // 2
            if index in (INVOICE_COUNT - 1, INVOICE_COUNT - 6, INVOICE_COUNT - 11):
                invoice.payment_state = InvoiceStatus.DRAFT.value
            elif not large and roll > 0.96:
                invoice.payment_state = InvoiceStatus.CANCELLED.value
            elif late > 10 and (large or roll < 0.84):
                settled = invoice.due_date + timedelta(days=self.rng.randint(-12, 18))
                if not large and self.rng.random() < 0.15:
                    first = money(invoice.total_amount * Decimal("0.5"))
                    self._pay(invoice, first, settled - timedelta(days=14))
                    self._pay(invoice, invoice.total_amount - first, settled)
                else:
                    self._pay(invoice, invoice.total_amount, settled)
            elif late > 10 and roll < 0.92:
                self._pay(invoice, money(invoice.total_amount * Decimal("0.4")), invoice.due_date)
                if not double_paid and late < 200:  # looks like the same instalment entered twice
                    double_paid = True
                    self._pay(
                        invoice, money(invoice.total_amount * Decimal("0.4")), invoice.due_date + timedelta(days=2)
                    )
            elif late <= 10 and roll < 0.22 and (self.now - invoice.issue_date).days > 5:
                self._pay(invoice, invoice.total_amount, invoice.issue_date + timedelta(days=self.rng.randint(4, 14)))
            elif late <= 10 and roll < 0.32 and (self.now - invoice.issue_date).days > 5:
                self._pay(invoice, money(invoice.total_amount * Decimal("0.3")), invoice.issue_date + timedelta(days=5))
        self.db.flush()

    # -- expenses -------------------------------------------------------------------
    def expenses(self) -> None:
        self.expense_rows: list[Expense] = []

        def add(category: str, vendor: str, text: str, amount: Decimal, when: date) -> None:
            if when > self.now:
                return
            self.expense_rows.append(
                Expense(
                    organization_id=self.org.id,
                    expense_date=when,
                    category=category,
                    vendor=vendor,
                    description=text,
                    amount=money(amount),
                    payment_method=PaymentMethod.BANK_TRANSFER.value,
                    reference=f"EXP-{when:%y%m}-{len(self.expense_rows) + 1:03d}",
                    status="Approved" if when < self.now - timedelta(days=20) else "Pending",
                    created_by_id=self.users[Role.ACCOUNTANT].id,
                    created_at=self._stamp(when),
                )
            )

        last_month = add_months(self.now, -1)
        for offset in range(14):
            month = add_months(self.first_month, offset)
            for category, vendor, text, base, spread, day in MONTHLY_EXPENSES:
                amount = Decimal(str(round(base * (1 + self.rng.uniform(-spread, spread)), 2)))
                if month == last_month and category == "Marketing":
                    amount = money(amount * Decimal("1.8"))  # a visible spending increase
                add(category, vendor, text, amount, min(month + timedelta(days=day - 1), month_end(month)))
            if offset % 3 == 1:
                add(
                    "Professional services",
                    "Hollis & Grant Accounting",
                    "Quarterly bookkeeping review",
                    self._between(1400, 1900),
                    month + timedelta(days=21),
                )
            if offset % 2 == 0:
                add(
                    "Maintenance",
                    "Fixwell Facilities",
                    "Office maintenance",
                    self._between(180, 420),
                    month + timedelta(days=17),
                )
        add(
            "Office supplies",
            "Paper Crane Supplies",
            "Furniture for new meeting rooms",
            Decimal("4850.00"),
            add_months(self.now, -4) + timedelta(days=13),
        )
        repeat = add_months(self.now, -2) + timedelta(days=10)
        for gap in (0, 1):  # entered twice
            add(
                "Transportation",
                "Metro Courier Service",
                "Document delivery",
                Decimal("286.40"),
                repeat + timedelta(days=gap),
            )
        self.db.add_all(self.expense_rows)
        self.db.flush()

    # -- bank statement ---------------------------------------------------------------
    def bank_transactions(self) -> None:
        names = {c.id: c.company_name for c in self.customer_rows}
        rows: list[dict] = []

        def add(when: date, text: str, amount: Decimal, kind: str, reference: str = "", party: str = "") -> None:
            rows.append(
                {
                    "transaction_date": min(when, self.now),
                    "description": text,
                    "amount": amount,
                    "transaction_type": kind,
                    "reference_number": reference,
                    "customer_name": party,
                }
            )

        for p in [p for p in self.payment_rows if p.payment_method == "Bank Transfer"][-18:]:
            add(
                p.payment_date + timedelta(days=1),
                "Incoming transfer",
                p.amount,
                "Credit",
                p.transaction_reference,
                names[p.customer_id],
            )
        still_open = [i for i in self.invoice_rows if i.is_open and (self.now - i.issue_date).days > 6]
        self.rng.shuffle(still_open)
        pending = [i for i in still_open if i.payment_state == InvoiceStatus.PENDING]
        for i in pending[:9]:
            when = max(i.issue_date, min(i.due_date, self.now) - timedelta(days=self.rng.randint(0, 5)))
            add(when, f"Payment {i.invoice_number}", i.balance, "Credit", i.invoice_number, names[i.customer_id])
        for i in pending[9:13]:
            add(
                min(i.due_date, self.now),
                f"Part payment {i.invoice_number}",
                money(i.balance * Decimal("0.5")),
                "Credit",
                i.invoice_number,
                names[i.customer_id],
            )
        for i in pending[13:17]:  # correct amount and customer but no reference
            add(min(i.due_date, self.now), "Incoming transfer", i.balance, "Credit", "", names[i.customer_id])
        for n in range(5):  # unknown senders
            add(
                self.now - timedelta(days=4 + 6 * n),
                "Unidentified deposit",
                money(self._between(120, 900) + Decimal("0.37")),
                "Credit",
                f"UNK-{n + 1:03d}",
                "",
            )
        for e in self.expense_rows[-12:]:
            add(e.expense_date + timedelta(days=1), f"Payment to {e.vendor}", e.amount, "Debit", e.reference, e.vendor)
        for n in range(3):
            add(self.now - timedelta(days=30 * n + 2), "Account maintenance fee", Decimal("35.00"), "Debit")
        rows.sort(key=lambda r: r["transaction_date"])
        for source in [r for r in rows if r["transaction_type"] == "Credit" and r["reference_number"]][-3:]:
            rows.append(dict(source))  # same movement exported twice with new ids
        self.db.add_all(
            BankTransaction(
                organization_id=self.org.id,
                external_id=f"BNK-{number:05d}",
                import_batch="demo-seed",
                status=ReconciliationStatus.UNMATCHED.value,
                **row,
            )
            for number, row in enumerate(rows, start=1)
        )

    def finish(self) -> None:
        overdue = [i for i in self.invoice_rows if i.days_overdue]
        self.db.add(
            Notification(
                organization_id=self.org.id,
                category="overdue",
                title="Overdue invoices need attention",
                message=f"{len(overdue)} invoices were overdue when the demo data was created.",
            )
        )
        self.db.add(
            AuditLog(
                organization_id=self.org.id,
                user_email="system",
                action="demo.seeded",
                entity_type="organization",
                entity_id=self.org.id,
                details={"invoices": len(self.invoice_rows), "payments": len(self.payment_rows)},
            )
        )

    def build(self) -> None:
        """Create everything; any failure rolls the whole seed back."""
        try:
            self.organization()
            self.customers()
            self.invoices()
            self.payments()
            self.expenses()
            self.bank_transactions()
            self.finish()
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def reconcile_history(self) -> None:
        """Use the real services to create suggestions and approve some of them."""
        service = ReconciliationService(RequestContext(self.db, self.users[Role.ADMIN], self.settings, "seed"))
        records = service.analyze()["records"]
        links = [r.id for r in records if r.payment_id and r.status == ReconciliationStatus.SUGGESTED]
        service.decide(links[:12], approve=True)


def demo_organization(db: Session) -> Organization | None:
    """Return the demo organization when it exists."""
    return db.scalar(select(Organization).where(Organization.name == DEMO_ORG, Organization.is_demo == True))  # noqa: E712


def seed(db: Session, settings: Settings) -> bool:
    """Seed once. Returns ``True`` when data was created."""
    if settings.app_env == "production":
        raise RuntimeError("Demo data is never created when APP_ENV=production.")
    if demo_organization(db) is not None:
        return False
    builder = DemoDataBuilder(db, settings)
    builder.build()
    builder.reconcile_history()
    return True


def sync_demo_passwords(db: Session, settings: Settings) -> int:
    """Set the demo users' passwords to the values in .env."""
    if settings.app_env == "production":
        raise RuntimeError("Demo accounts do not exist in production.")
    org = demo_organization(db)
    if org is None:
        return 0
    changed = 0
    for email, _, _, key in DEMO_USERS:
        user = db.scalar(select(User).where(User.email == email, User.organization_id == org.id))
        if user and getattr(settings, key):
            user.hashed_password = hash_password(getattr(settings, key), settings.bcrypt_rounds)
            user.failed_login_count, user.locked_until = 0, None
            changed += 1
    db.commit()
    return changed


def main() -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--reset-demo-passwords", action="store_true", help="apply the passwords from .env")
    arguments = parser.parse_args()
    from backend.app.core.env_file import ensure_env_file
    from backend.app.database.session import new_session

    ensure_env_file()
    settings = get_settings()
    with new_session() as db:
        if arguments.reset_demo_passwords:
            print(f"Updated {sync_demo_passwords(db, settings)} demo password(s).")
            return 0
        print("Demo data created." if seed(db, settings) else "Demo data already exists; nothing changed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
