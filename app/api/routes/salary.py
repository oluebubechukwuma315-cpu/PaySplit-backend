from fastapi import APIRouter, Request

from app.api.deps import CurrentUser, DbSession, VerifiedUser
from app.core.limiter import limiter
from app.schemas.salary import (
    CollectionAccountOut,
    SalaryProfileOut,
    SalaryProfileRequest,
)
from app.services.collection_account import (
    create_collection_account,
    get_collection_account,
)
from app.services.salary import get_salary_profile, save_salary_profile

router = APIRouter(tags=["salary"])


@router.post("/collection-account", response_model=CollectionAccountOut)
@limiter.limit("20/hour")
def post_collection_account(
    request: Request,
    current: VerifiedUser,
    db: DbSession,
):
    return create_collection_account(
        db,
        current.user,
        ip=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )


@router.get("/collection-account", response_model=CollectionAccountOut)
def read_collection_account(current: CurrentUser, db: DbSession):
    return get_collection_account(db, current.user)


@router.put("/salary-profile", response_model=SalaryProfileOut)
def put_salary_profile(
    request: Request,
    body: SalaryProfileRequest,
    current: CurrentUser,
    db: DbSession,
):
    return save_salary_profile(
        db,
        current.user,
        body,
        ip=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )


@router.get("/salary-profile", response_model=SalaryProfileOut)
def read_salary_profile(current: CurrentUser, db: DbSession):
    return get_salary_profile(db, current.user)
