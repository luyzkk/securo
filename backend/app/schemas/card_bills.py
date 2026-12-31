import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from pydantic import BaseModel

from app.services.card_bills_service import State


class CardBillRead(BaseModel):
    due: date
    closes: date
    state: State
    # What Securo counts on the bill, and what the bank says it is once it published it.
    total: Decimal
    bank_total: Optional[Decimal]


class CardBillsRead(BaseModel):
    account_id: uuid.UUID
    name: str
    currency: str
    # Without its closing and due days a card has no bills to list.
    has_cycle: bool
    bills: list[CardBillRead]
    # The day of the newest purchase Securo has of the card.
    newest_purchase: Optional[date]
    synced_at: Optional[datetime]
