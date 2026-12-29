from datetime import date
from decimal import Decimal

from pydantic import BaseModel


class PurchasePreviewMonth(BaseModel):
    month: date
    # The month's expected leftover without the purchase, and with it.
    before: Decimal
    cost: Decimal
    after: Decimal
    # Without expected income there is no plan for the month to be short of.
    has_income: bool


class PurchasePreviewRead(BaseModel):
    currency: str
    months: list[PurchasePreviewMonth]
    last_month: date
    # What is still to pay after the months listed, up to `last_month`.
    later_cost: Decimal
