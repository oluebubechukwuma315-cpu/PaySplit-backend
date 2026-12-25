from typing import Annotated, Literal

from fastapi import APIRouter, Query, Response

from app.api.deps import CurrentUser, DbSession
from app.api.files import download
from app.schemas.common import Day
from app.services import statements as statement_service

router = APIRouter(prefix="/statements", tags=["statements"])


@router.get(
    "",
    response_class=Response,
    responses={
        200: {"content": {"text/csv": {}, "application/pdf": {}}},
    },
)
def get_statement(
    current: CurrentUser,
    db: DbSession,
    first: Annotated[Day, Query(alias="from")],
    last: Annotated[Day, Query(alias="to")],
    format_: Annotated[Literal["csv", "pdf"], Query(alias="format")] = "csv",
):
    return download(
        statement_service.get_statement(
            db, current.user, first, last, format_
        )
    )
