"""Customer, invoice, payment and expense schemas."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, EmailStr, Field, model_validator

from backend.app.models.enums import (
    CustomerStatus,
    ExpenseCategory,
    ExpenseStatus,
    PaymentMethod,
)
from backend.app.schemas.common import (
    BusinessDate,
    CurrencyCode,
    ExchangeRate,
    Money,
    OrmModel,
    Percent,
    PositiveMoney,
    RecordId,
    Text,
)


class CustomerIn(BaseModel):
    customer_name: Text(150, 1)
    company_name: Text(200, 1)
    email: EmailStr
    phone: Text(40) = ""
    billing_address: Text(400) = ""
    city: Text(100) = ""
    state: Text(100) = ""
    country: Text(100) = ""
    postal_code: Text(20) = ""
    payment_terms_days: int = Field(default=30, ge=0, le=365)
    credit_limit: Money = Decimal("0")
    status: CustomerStatus = CustomerStatus.ACTIVE


class CustomerOut(OrmModel):
    id: int
    customer_name: str
    company_name: str
    email: str
    phone: str
    billing_address: str
    city: str
    state: str
    country: str
    postal_code: str
    payment_terms_days: int
    credit_limit: Decimal
    status: str
    created_at: datetime
    updated_at: datetime
    outstanding_balance: Decimal = Decimal("0")
    overdue_balance: Decimal = Decimal("0")


class InvoiceItemIn(BaseModel):
    description: Text(300, 1)
    quantity: PositiveMoney
    unit_price: Money


class InvoiceIn(BaseModel):
    """Create or replace an invoice. Totals are always computed by the server."""

    customer_id: RecordId
    issue_date: BusinessDate
    due_date: BusinessDate
    items: list[InvoiceItemIn] = Field(min_length=1, max_length=100)
    discount: Money = Decimal("0")
    tax_rate: Percent = Decimal("0")
    notes: Text(1000) = ""
    is_draft: bool = False
    currency: CurrencyCode | None = None
    exchange_rate: ExchangeRate | None = None

    @model_validator(mode="after")
    def _dates(self) -> InvoiceIn:
        if self.due_date < self.issue_date:
            raise ValueError("Due date cannot be earlier than the issue date.")
        return self


class InvoiceItemOut(OrmModel):
    id: int
    description: str
    quantity: Decimal
    unit_price: Decimal
    line_total: Decimal


class InvoiceOut(OrmModel):
    id: int
    invoice_number: str
    customer_id: int
    customer_name: str
    organization_id: int
    issue_date: date
    due_date: date
    subtotal: Decimal
    discount: Decimal
    tax_rate: Decimal
    tax_amount: Decimal
    total_amount: Decimal
    amount_paid: Decimal
    balance: Decimal
    currency: str
    exchange_rate: Decimal
    base_total: Decimal
    base_balance: Decimal
    status: str
    payment_state: str
    days_overdue: int
    notes: str
    created_by_id: int | None
    created_at: datetime
    updated_at: datetime


class PaymentIn(BaseModel):
    invoice_id: RecordId
    payment_date: BusinessDate
    amount: PositiveMoney
    payment_method: PaymentMethod
    transaction_reference: Text(100) = ""
    notes: Text(1000) = ""
    exchange_rate: ExchangeRate | None = None


class PaymentOut(OrmModel):
    id: int
    invoice_id: int
    invoice_number: str
    customer_id: int
    customer_name: str
    organization_id: int
    payment_date: date
    amount: Decimal
    currency: str
    exchange_rate: Decimal
    base_amount: Decimal
    exchange_difference: Decimal
    payment_method: str
    transaction_reference: str
    status: str
    notes: str
    created_by_id: int | None
    created_at: datetime


class InvoiceDetail(InvoiceOut):
    items: list[InvoiceItemOut]
    payments: list[PaymentOut]


class VoidRequest(BaseModel):
    reason: Text(300, 3)


class ExpenseIn(BaseModel):
    expense_date: BusinessDate
    category: ExpenseCategory
    vendor: Text(200, 1)
    description: Text(500) = ""
    amount: PositiveMoney
    payment_method: PaymentMethod = PaymentMethod.BANK_TRANSFER
    reference: Text(100) = ""
    currency: CurrencyCode | None = None
    exchange_rate: ExchangeRate | None = None


class ExpenseOut(OrmModel):
    id: int
    expense_date: date
    category: str
    vendor: str
    description: str
    amount: Decimal
    currency: str
    exchange_rate: Decimal
    base_amount: Decimal
    payment_method: str
    reference: str
    status: ExpenseStatus
    created_by_id: int | None
    created_at: datetime
    updated_at: datetime


class CustomerDetail(CustomerOut):
    total_invoiced: Decimal
    total_paid: Decimal
    invoices: list[InvoiceOut]
    payments: list[PaymentOut]
