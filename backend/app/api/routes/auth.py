"""Authentication and own-account endpoints."""

from fastapi import APIRouter, Request

from backend.app.api.dependencies import AppSettings, Auth, Context, DbSession, client_ip
from backend.app.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    ProfileOut,
    ProfileUpdate,
    RegisterRequest,
    ResumeRequest,
    SessionOut,
    TokenResponse,
)
from backend.app.schemas.common import Message
from backend.app.services.auth_service import AccountService, AuthService, IssuedSession, build_profile

router = APIRouter(prefix="/auth", tags=["Authentication"])


def _token_response(issued: IssuedSession) -> dict:
    return issued._asdict() | {"user": build_profile(issued.user)}


@router.post("/register", response_model=ProfileOut, status_code=201)
def register(data: RegisterRequest, request: Request, db: DbSession, settings: AppSettings):
    """Join an organization with its invite code. New accounts are always viewers."""
    return build_profile(AuthService(db, settings, client_ip(request)).register(data))


@router.post("/login", response_model=TokenResponse)
def login(data: LoginRequest, request: Request, db: DbSession, settings: AppSettings):
    """Exchange credentials for a JWT access token."""
    return _token_response(AuthService(db, settings, client_ip(request)).login(data.email, data.password))


@router.post("/resume", response_model=TokenResponse)
def resume(data: ResumeRequest, request: Request, db: DbSession, settings: AppSettings):
    """Restore a sign-in after a page refresh. Each resume token works once."""
    return _token_response(AuthService(db, settings, client_ip(request)).resume(data.resume_token))


@router.post("/logout", response_model=Message)
def logout(auth: Auth):
    """Revoke the current token."""
    AccountService(auth.ctx, auth.session).logout()
    return {"message": "You have been signed out."}


@router.get("/me", response_model=ProfileOut)
def me(ctx: Context):
    """Profile and permissions of the signed-in user."""
    return build_profile(ctx.user)


@router.put("/me", response_model=ProfileOut)
def update_me(data: ProfileUpdate, auth: Auth):
    """Change your display name."""
    return build_profile(AccountService(auth.ctx, auth.session).update_profile(data.full_name))


@router.post("/change-password", response_model=Message)
def change_password(data: ChangePasswordRequest, auth: Auth):
    """Change your password and sign out all other sessions."""
    AccountService(auth.ctx, auth.session).change_password(data.current_password, data.new_password)
    return {"message": "Password changed. Other sessions were signed out."}


@router.get("/sessions", response_model=list[SessionOut])
def sessions(auth: Auth):
    """Your active sessions."""
    return AccountService(auth.ctx, auth.session).sessions()


@router.post("/sessions/revoke-others", response_model=Message)
def revoke_others(auth: Auth):
    """Sign out everywhere except here."""
    AccountService(auth.ctx, auth.session).revoke_other_sessions()
    return {"message": "All other sessions were signed out."}
