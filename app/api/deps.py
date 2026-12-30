from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.client import ClientInfo
from app.core.errors import AppError
from app.core.security import decode_access_token
from app.db.session import get_db
from app.models.auth_session import AuthSession
from app.models.user import User
from app.services.kyc import is_kyc_approved

bearer_scheme = HTTPBearer(auto_error=False)

DbSession = Annotated[Session, Depends(get_db)]


def get_client_info(request: Request) -> ClientInfo:
    return ClientInfo(
        ip=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )


Client = Annotated[ClientInfo, Depends(get_client_info)]


@dataclass
class CurrentUserContext:
    user: User
    session_id: UUID


def get_current_user(
    db: DbSession,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(bearer_scheme),
    ],
) -> CurrentUserContext:

    if credentials is None:
        raise AppError(
            401,
            "unauthorized",
            "Authentication required.",
        )

    try:
        payload = decode_access_token(credentials.credentials)

        if payload.get("type") != "access":
            raise ValueError("Invalid token type.")

        user_id = UUID(payload["sub"])
        session_id = UUID(payload["sid"])

    except (jwt.InvalidTokenError, ValueError, KeyError, TypeError):
        raise AppError(
            401,
            "unauthorized",
            "Invalid or expired access token.",
        )

    now = datetime.now(UTC)

    auth_session = db.scalar(
        select(AuthSession).where(
            AuthSession.id == session_id,
            AuthSession.user_id == user_id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > now,
        )
    )

    if auth_session is None:
        raise AppError(
            401,
            "unauthorized",
            "Session is invalid or expired.",
        )

    user = db.get(User, user_id)

    if user is None or not user.is_active:
        raise AppError(
            401,
            "unauthorized",
            "User is unavailable.",
        )

    return CurrentUserContext(
        user=user,
        session_id=session_id,
    )


CurrentUser = Annotated[
    CurrentUserContext,
    Depends(get_current_user),
]


def require_admin(
    current_user: CurrentUser,
) -> CurrentUserContext:

    if current_user.user.role != "admin":
        raise AppError(
            403,
            "forbidden",
            "Admin access required.",
        )

    return current_user


AdminUser = Annotated[
    CurrentUserContext,
    Depends(require_admin),
]


def require_kyc_approved(
    current_user: CurrentUser,
    db: DbSession,
) -> CurrentUserContext:
    if not is_kyc_approved(db, current_user.user):
        raise AppError(
            403,
            "kyc_required",
            "Complete identity verification to access this feature.",
        )

    return current_user


VerifiedUser = Annotated[
    CurrentUserContext,
    Depends(require_kyc_approved),
]
