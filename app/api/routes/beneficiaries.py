from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from app.api.deps import Client, CurrentUser, DbSession
from app.schemas.beneficiary import (
    AccountLookupOut,
    AccountLookupRequest,
    BankOut,
    BeneficiaryCreateRequest,
    BeneficiaryDetailOut,
    BeneficiaryOut,
    BeneficiaryUpdateRequest,
)
from app.schemas.common import CleanText, Page
from app.schemas.split_rule import RuleStatus
from app.services import beneficiary as beneficiary_service

router = APIRouter(tags=["beneficiaries"])


@router.get("/banks", response_model=list[BankOut])
def list_banks(current: CurrentUser):
    return beneficiary_service.list_banks()


# A POST that changes nothing: with GET, the account number would be in
# the URL, and URLs end up in server logs.
@router.post("/beneficiaries/lookup", response_model=AccountLookupOut)
def look_up_account(body: AccountLookupRequest, current: CurrentUser):
    return AccountLookupOut(
        account_name=beneficiary_service.look_up_account_name(
            current.user,
            body.bank_code,
            body.account_number,
        )
    )


@router.post(
    "/beneficiaries",
    response_model=BeneficiaryDetailOut,
    status_code=201,
)
def create_beneficiary(
    body: BeneficiaryCreateRequest,
    current: CurrentUser,
    db: DbSession,
    client: Client,
):
    return beneficiary_service.create_beneficiary(
        db, current.user, body, client
    )


@router.get("/beneficiaries", response_model=Page[BeneficiaryOut])
def list_beneficiaries(
    current: CurrentUser,
    db: DbSession,
    q: Annotated[CleanText, Query(max_length=100)] = "",
    rule_status: RuleStatus | None = None,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
):
    return beneficiary_service.list_beneficiaries(
        db, current.user, q, rule_status, page
    )


@router.get(
    "/beneficiaries/{beneficiary_id}",
    response_model=BeneficiaryDetailOut,
)
def get_beneficiary(
    beneficiary_id: UUID,
    current: CurrentUser,
    db: DbSession,
):
    return beneficiary_service.get_beneficiary(
        db, current.user, beneficiary_id
    )


@router.patch(
    "/beneficiaries/{beneficiary_id}",
    response_model=BeneficiaryDetailOut,
)
def update_beneficiary(
    beneficiary_id: UUID,
    body: BeneficiaryUpdateRequest,
    current: CurrentUser,
    db: DbSession,
    client: Client,
):
    return beneficiary_service.update_beneficiary(
        db, current.user, beneficiary_id, body, client
    )


@router.delete("/beneficiaries/{beneficiary_id}", status_code=204)
def delete_beneficiary(
    beneficiary_id: UUID,
    current: CurrentUser,
    db: DbSession,
    client: Client,
):
    beneficiary_service.archive_beneficiary(
        db, current.user, beneficiary_id, client
    )
