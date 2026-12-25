"""Generic organization-scoped repository."""

from __future__ import annotations

from typing import Any, ClassVar, Generic, TypeVar

from sqlalchemy import ColumnElement, Select, func, select
from sqlalchemy.orm import Session

from backend.app.core.errors import NotFoundError

ModelT = TypeVar("ModelT")


class OrgRepository(Generic[ModelT]):
    """CRUD helpers that always filter by ``organization_id``.

    Scoping lives here, not in callers, so a forgotten filter cannot leak data
    between tenants.
    """

    model: type[ModelT]
    label = "Record"
    sortable: ClassVar[dict[str, Any]] = {}
    default_sort = "id"

    def __init__(self, db: Session, organization_id: int) -> None:
        self.db = db
        self.organization_id = organization_id

    def query(self) -> Select[tuple[ModelT]]:
        """Base SELECT restricted to the organization."""
        return select(self.model).where(self.model.organization_id == self.organization_id)

    def find(self, record_id: int) -> ModelT | None:
        """Return a record or ``None``."""
        return self.db.scalar(self.query().where(self.model.id == record_id))

    def get(self, record_id: int) -> ModelT:
        """Return a record or raise ``NotFoundError`` (also for other tenants' ids)."""
        record = self.find(record_id)
        if record is None:
            raise NotFoundError(f"{self.label} {record_id} was not found.")
        return record

    def add(self, record: ModelT) -> ModelT:
        """Stage a new record and assign its primary key."""
        record.organization_id = self.organization_id
        self.db.add(record)
        self.db.flush()
        return record

    def search(
        self,
        conditions: list[ColumnElement[bool]],
        sort_by: str | None = None,
        descending: bool = True,
        page: int = 1,
        page_size: int | None = 25,
    ) -> tuple[list[ModelT], int]:
        """Return ``(rows, total)``; ``page_size=None`` returns everything."""
        statement = self.query().where(*conditions)
        total = self.db.scalar(select(func.count()).select_from(statement.subquery())) or 0
        column = self.sortable.get(sort_by or self.default_sort, self.model.id)
        # The id tie-breaker keeps pages stable. It is left out when already sorting by
        # id, because SQL Server rejects a column that appears twice in ORDER BY.
        order = [column] if column is self.model.id else [column, self.model.id]
        statement = statement.order_by(*(c.desc() if descending else c for c in order))
        if page_size is not None:
            statement = statement.offset((page - 1) * page_size).limit(page_size)
        return list(self.db.scalars(statement)), total
