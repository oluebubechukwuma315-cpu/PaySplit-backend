from pydantic import BaseModel


class BalancesOut(BaseModel):
    """All amounts are in kobo."""

    currency: str
    salary: int
    wallets_total: int
    in_transit: int
