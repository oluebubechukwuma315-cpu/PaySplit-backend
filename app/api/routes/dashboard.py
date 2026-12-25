from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import CurrentUser, DbSession
from app.schemas.common import Day
from app.schemas.dashboard import CashFlowMonthOut, DashboardOut, Month
from app.services import dashboard as dashboard_service

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get("", response_model=DashboardOut)
def get_dashboard(
    current: CurrentUser,
    db: DbSession,
    first: Annotated[Day | None, Query(alias="from")] = None,
    last: Annotated[Day | None, Query(alias="to")] = None,
):
    return dashboard_service.get_dashboard(db, current.user, first, last)


@router.get("/cash-flow", response_model=list[CashFlowMonthOut])
def get_cash_flow(
    current: CurrentUser,
    db: DbSession,
    first: Annotated[Month, Query(alias="from")],
    last: Annotated[Month, Query(alias="to")],
):
    return dashboard_service.get_cash_flow(db, current.user, first, last)
