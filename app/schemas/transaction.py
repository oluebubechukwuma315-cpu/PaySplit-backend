from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class TransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    reference: str
    type: str
    status: str
    amount: int
    fee: int
    currency: str
    source_name: str | None
    destination_name: str | None
    created_at: datetime
    completed_at: datetime | None
