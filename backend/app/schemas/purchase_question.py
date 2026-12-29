import uuid
from datetime import date
from decimal import Decimal
from typing import Optional

from pydantic import BaseModel


class PurchaseQuestionRead(BaseModel):
    transaction_id: uuid.UUID
    description: str
    date: date
    amount: Decimal
    currency: str
    # How many installments of `amount` it was bought in; 1 when paid at once.
    installments: int


class PurchaseQuestionsRead(BaseModel):
    # The category whose new purchases are asked about; null asks nothing.
    category_id: Optional[uuid.UUID] = None
    since: Optional[date] = None
    items: list[PurchaseQuestionRead] = []


class PurchaseQuestionsUpdate(BaseModel):
    # Required, so an empty body never turns the questions off by accident.
    category_id: Optional[uuid.UUID]


class PurchaseAnswer(BaseModel):
    category_id: uuid.UUID


class PurchaseAnswerResult(BaseModel):
    changed: int
