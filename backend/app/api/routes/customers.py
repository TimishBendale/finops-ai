"""Customer endpoints."""

from typing import Literal

from fastapi import APIRouter, Response

from backend.app.api.dependencies import Context, Pages, check_sort, report_response, require
from backend.app.core.permissions import Permission as P
from backend.app.models.enums import CustomerStatus
from backend.app.repositories import CustomerRepository
from backend.app.schemas.common import Page, RecordId
from backend.app.schemas.finance import CustomerDetail, CustomerIn, CustomerOut
from backend.app.services.customer_service import CustomerService
from backend.app.services.export_service import ExportFormat
from backend.app.services.report_service import customer_report

router = APIRouter(prefix="/customers", tags=["Customers"])
READ, WRITE = [require(P.CUSTOMER_READ)], [require(P.CUSTOMER_WRITE)]


@router.get("", response_model=Page[CustomerOut], dependencies=READ)
def list_customers(
    ctx: Context,
    paging: Pages,
    search: str | None = None,
    status: CustomerStatus | None = None,
    country: str | None = None,
):
    """Search and filter customers. Sorted by company name unless ``sort_by`` is given."""
    check_sort(paging, CustomerRepository.sortable)
    options = paging.kwargs()
    if paging.sort_by is None:
        options["descending"] = False
    rows, total = CustomerService(ctx).list(search=search, status=status, country=country, **options)
    return paging.result(rows, total)


@router.post("", response_model=CustomerOut, status_code=201, dependencies=WRITE)
def create_customer(data: CustomerIn, ctx: Context):
    """Add a customer."""
    return CustomerService(ctx).create(data)


@router.get("/export", dependencies=READ)
def export_customers(
    ctx: Context,
    format: Literal["csv", "xlsx", "pdf"] = "xlsx",
    search: str | None = None,
    status: CustomerStatus | None = None,
    country: str | None = None,
):
    """Download the filtered customer list."""
    rows, _ = CustomerService(ctx).list(search=search, status=status, country=country, page_size=None, descending=False)
    return report_response(customer_report(ctx, rows), ExportFormat(format))


@router.get("/{customer_id}", response_model=CustomerDetail, dependencies=READ)
def get_customer(customer_id: RecordId, ctx: Context):
    """Customer with balances, invoices and payment history."""
    return CustomerService(ctx).detail(customer_id)


@router.put("/{customer_id}", response_model=CustomerOut, dependencies=WRITE)
def update_customer(customer_id: RecordId, data: CustomerIn, ctx: Context):
    """Replace a customer's details."""
    return CustomerService(ctx).update(customer_id, data)


@router.post("/{customer_id}/deactivate", response_model=CustomerOut, dependencies=WRITE)
def deactivate_customer(customer_id: RecordId, ctx: Context):
    """Stop new invoices while keeping history."""
    return CustomerService(ctx).set_status(customer_id, CustomerStatus.INACTIVE)


@router.post("/{customer_id}/activate", response_model=CustomerOut, dependencies=WRITE)
def activate_customer(customer_id: RecordId, ctx: Context):
    """Reactivate a customer."""
    return CustomerService(ctx).set_status(customer_id, CustomerStatus.ACTIVE)


@router.delete("/{customer_id}", status_code=204, response_class=Response, dependencies=WRITE)
def delete_customer(customer_id: RecordId, ctx: Context):
    """Delete a customer without financial records (409 otherwise)."""
    CustomerService(ctx).delete(customer_id)
