import uuid
from datetime import date as Date
from decimal import Decimal
from typing import Annotated, Optional

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from app.core.app_clock import app_today


class ToldPurchaseCreate(BaseModel):
    # The whole price, in the account's currency.
    amount: Decimal = Field(gt=0, max_digits=15, decimal_places=2)
    installments: int = Field(1, ge=1, le=360)
    account_id: uuid.UUID
    category_id: uuid.UUID
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    date: Optional[Date] = None
    # The charge already there that this purchase is, or that it is none of them.
    transaction_id: Optional[uuid.UUID] = None
    is_new: bool = False

    @field_validator("date")
    @classmethod
    def not_ahead(cls, value: Optional[Date]) -> Optional[Date]:
        if value is not None and value > app_today():
            raise ValueError("A purchase cannot be dated ahead")
        return value

    @model_validator(mode="after")
    def at_least_a_cent_each(self) -> "ToldPurchaseCreate":
        if self.amount * 100 < self.installments:
            raise ValueError("Each installment must be at least one cent")
        return self


class PurchaseRowRead(BaseModel):
    transaction_id: uuid.UUID
    account_id: uuid.UUID
    category_id: Optional[uuid.UUID]
    description: str
    date: Date
    # The whole price, over `installments`.
    amount: Decimal
    currency: str
    installments: int


class WaitingPurchaseRead(PurchaseRowRead):
    """The part of a told purchase no charge joined: `amount` and
    `installments` are of these rows."""

    transaction_ids: list[uuid.UUID]


class ToldPurchaseResult(BaseModel):
    # False when the person has to say first which of `already_there` it is.
    recorded: bool
    already_there: list[PurchaseRowRead] = []
