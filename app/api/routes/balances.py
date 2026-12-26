from fastapi import APIRouter

from app.api.deps import CurrentUser, DbSession
from app.schemas.ledger import BalancesOut
from app.services.ledger import get_user_balances

router = APIRouter(prefix="/balances", tags=["balances"])


@router.get("", response_model=BalancesOut)
def get_balances(current: CurrentUser, db: DbSession):
    return get_user_balances(db, current.user)
