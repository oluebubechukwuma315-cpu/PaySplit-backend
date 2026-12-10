
from fastapi import APIRouter, Request, Response, status

from app.api.deps import CurrentUser, DbSession
from app.core.limiter import limiter
from app.schemas.auth import (
    ChangePasswordRequest,
    ForgotPasswordRequest,
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    ResendCodeRequest,
    ResetPasswordRequest,
    TokenResponse,
    UserOut,
    VerifyEmailRequest,
)
from app.services import auth

router = APIRouter(prefix="/auth", tags=["authentication"])


def request_details(request: Request):
    ip = request.client.host if request.client else None
    user_agent = request.headers.get("user-agent")
    return ip, user_agent


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit("5/hour")
def register(
    request: Request,
    body: RegisterRequest,
    db: DbSession,
):
    ip, user_agent = request_details(request)

    return auth.register_user(
        db, body, ip, user_agent
    )


@router.post(
    "/verifyemail",
    response_model=TokenResponse,
)
@limiter.limit("10/15 minutes")
def verify_email(
    request: Request,
    body: VerifyEmailRequest,
    db: DbSession,
):
    ip, user_agent = request_details(request)

    return auth.verify_email(
        db,
        body.email,
        body.code,
        ip,
        user_agent,
    )


@router.post(
    "/verifyemail/resend",
    status_code=status.HTTP_202_ACCEPTED,
)
@limiter.limit("5/hour")
def resend_verification(
    request: Request,
    body: ResendCodeRequest,
    db: DbSession,
):
    ip, user_agent = request_details(request)

    return auth.resend_verification_code(
        db,
        body.email,
        ip,
        user_agent,
    )


@router.post(
    "/login",
    response_model=TokenResponse,
)
@limiter.limit("10/minute")
def login(
    request: Request,
    body: LoginRequest,
    db: DbSession,
):
    ip, user_agent = request_details(request)

    return auth.login_user(
        db,
        body.email,
        body.password,
        ip,
        user_agent,
    )


@router.post(
    "/refresh",
    response_model=TokenResponse,
)
@limiter.limit("30/minute")
def refresh(
    request: Request,
    body: RefreshRequest,
    db: DbSession,
):
    return auth.refresh_session(
        db,
        body.refresh_token,
    )


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
)
def logout(
    body: LogoutRequest,
    db: DbSession,
):
    auth.logout_user(db, body.refresh_token)
    return Response(status_code=204)


@router.post(
    "/password/forgot",
    status_code=status.HTTP_202_ACCEPTED,
)
@limiter.limit("5/hour")
def forgot_password(
    request: Request,
    body: ForgotPasswordRequest,
    db: DbSession,
):
    ip, user_agent = request_details(request)

    return auth.forgot_password(
        db,
        body.email,
        ip,
        user_agent,
    )


@router.post(
    "/password/reset",
    status_code=status.HTTP_204_NO_CONTENT,
)
@limiter.limit("10/15 minutes")
def reset_password(
    request: Request,
    body: ResetPasswordRequest,
    db: DbSession,
):
    ip, user_agent = request_details(request)

    auth.reset_password(
        db,
        body.email,
        body.code,
        body.new_password,
        ip,
        user_agent,
    )

    return Response(status_code=204)


@router.post(
    "/password/change",
    status_code=status.HTTP_204_NO_CONTENT,
)
@limiter.limit("5/15 minutes")
def change_password(
    request: Request,
    body: ChangePasswordRequest,
    current: CurrentUser,
    db: DbSession,
):
    ip, user_agent = request_details(request)

    auth.change_password(
        db,
        current.user,
        current.session_id,
        body.current_password,
        body.new_password,
        ip,
        user_agent,
    )

    return Response(status_code=204)

@router.get("/me", response_model=UserOut)
def get_me(current: CurrentUser):
    return current.user