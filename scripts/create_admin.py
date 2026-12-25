"""Create a new organization with its first administrator (interactive).

Public sign-up never grants privileges, so this command is how a real
organization is started. Usage: python scripts/create_admin.py
"""

from __future__ import annotations

import getpass
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from backend.app.core.config import get_settings
from backend.app.core.permissions import Role
from backend.app.core.security import hash_password
from backend.app.database.session import new_session
from backend.app.models import Organization, OrganizationSettings, User
from backend.app.schemas.auth import UserCreate


def create_organization(db, name: str, data: UserCreate, rounds: int) -> Organization:
    """Persist the organization, its settings and its administrator."""
    organization = Organization(name=name)
    db.add(organization)
    db.flush()
    db.add(OrganizationSettings(organization_id=organization.id, invite_code=secrets.token_urlsafe(12)))
    db.add(
        User(
            organization_id=organization.id,
            email=data.email.lower(),
            full_name=data.full_name,
            hashed_password=hash_password(data.password, rounds),
            role=Role.ADMIN.value,
        )
    )
    db.commit()
    return organization


def main() -> int:
    """Prompt for details and create the records."""
    name = input("Organization name: ").strip()
    if not name:
        print("The organization name is required.", file=sys.stderr)
        return 1
    try:
        data = UserCreate(
            email=input("Administrator email: ").strip(),
            full_name=input("Full name: ").strip(),
            password=getpass.getpass("Password (min. 10 characters): "),
            role=Role.ADMIN,
        )
    except ValidationError as exc:
        print("\n".join(e["msg"] for e in exc.errors()), file=sys.stderr)
        return 1
    with new_session() as db:
        try:
            create_organization(db, name, data, get_settings().bcrypt_rounds)
        except IntegrityError:
            print("An organization or user with these details already exists.", file=sys.stderr)
            return 1
    print("Organization created. You can now sign in.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
