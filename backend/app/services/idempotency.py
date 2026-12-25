"""Repeat-safe creation: the same request key returns the first record instead of making another."""

from __future__ import annotations

import hashlib
from typing import TypeVar

from pydantic import BaseModel

from backend.app.core.errors import ConflictError
from backend.app.repositories.base import OrgRepository

ModelT = TypeVar("ModelT")


def fingerprint(data: BaseModel) -> str:
    """What a request asked for, so one key cannot silently stand for two different records."""
    return hashlib.sha256(data.model_dump_json().encode()).hexdigest()


def first_result(repo: OrgRepository[ModelT], key: str | None, digest: str | None) -> ModelT | None:
    """The record an earlier request with this key created, or ``None``."""
    if not key:
        return None
    existing = repo.db.scalar(repo.query().where(repo.model.idempotency_key == key))
    if existing is not None and existing.request_hash != digest:
        raise ConflictError(
            "A record was already saved from this form. Close it and check the list before saving a changed one."
        )
    return existing
