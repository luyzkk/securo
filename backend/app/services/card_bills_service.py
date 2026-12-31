"""Each card's bills, to check against what the bank shows (ADR 9009).

The bill to pay next and the ones after it, with what Securo counts on each
and, once the bank published the bill, what the bank says it is. What counts
is what `counts_on_bill` says the bank bills, placed where a purchase is
placed everywhere else: on the bill chosen by hand, or else on the one its
`effective_date` names.
"""
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.app_clock import app_today
from app.models.account import Account
from app.models.credit_card_bill import CreditCardBill
from app.models.transaction import Transaction
from app.services._query_filters import amount_in_account_currency, counts_on_bill
from app.services.credit_card_service import _clamp_day, close_date_for_bill

#: The bill to pay next and the two after it: a purchase made today is on one of them.
BILLS_AHEAD = 3
_CENT = Decimal("0.01")

#: closed: takes no more purchases and waits to be paid. open: the one a purchase
#: made today goes on. upcoming: holds only what was dated ahead, as installments are.
State = Literal["closed", "open", "upcoming"]


@dataclass(frozen=True)
class Bill:
    due: date
    closes: date
    state: State
    #: What Securo counts on it.
    total: Decimal
    #: What the bank says it is, once it published the bill.
    bank_total: Optional[Decimal]


@dataclass(frozen=True)
class CardBills:
    account_id: uuid.UUID
    name: str
    currency: str
    #: Without its closing and due days a card has no bills to tell apart.
    has_cycle: bool
    bills: list[Bill]
    #: The day of the newest purchase Securo has of the card: what the bank shows after it is missing here.
    newest_purchase: Optional[date]
    #: When the bank was last read, for a card that comes from a connection.
    synced_at: Optional[datetime]


def _month(day: date) -> date:
    return day.replace(day=1)


def _next_month(month: date) -> date:
    return (month + timedelta(days=32)).replace(day=1)


async def _published(session: AsyncSession, card: Account, since: date) -> dict[date, CreditCardBill]:
    """The bills the bank published, by the month they fall due in."""
    rows = await session.execute(
        select(CreditCardBill)
        .where(CreditCardBill.account_id == card.id, CreditCardBill.due_date >= since)
        .order_by(CreditCardBill.due_date)
    )
    # Two in one month would be the bank's doing: the later one is the bill of that month.
    return {_month(bill.due_date): bill for bill in rows.scalars()}


async def _counted(session: AsyncSession, card: Account, since: date, until: date) -> dict[date, Decimal]:
    """What counts on the bill of each month, refunds taken off."""
    placed = func.coalesce(Transaction.effective_bill_date, Transaction.effective_date)
    rows = await session.execute(
        select(placed, Transaction.type, func.sum(amount_in_account_currency(card.currency)))
        .where(
            Transaction.account_id == card.id,
            placed >= since,
            placed < until,
            counts_on_bill(),
            Transaction.source != "opening_balance",
        )
        .group_by(placed, Transaction.type)
    )
    totals: dict[date, Decimal] = {}
    for on, kind, amount in rows:
        signed = Decimal(str(amount or 0)) * (1 if kind == "debit" else -1)
        totals[_month(on)] = totals.get(_month(on), Decimal(0)) + signed
    return totals


async def _newest_purchase(session: AsyncSession, card: Account, today: date) -> Optional[date]:
    """The day of the last purchase made, installments dated ahead aside."""
    return await session.scalar(
        select(func.max(Transaction.date)).where(
            Transaction.account_id == card.id,
            Transaction.type == "debit",
            Transaction.date <= today,
            counts_on_bill(),
            Transaction.source != "opening_balance",
        )
    )


async def _bills(session: AsyncSession, card: Account, today: date) -> list[Bill]:
    close_day, due_day = card.statement_close_day, card.payment_due_day
    if not close_day or not due_day:
        return []
    first = _month(today)
    # One month more than is listed: this month's bill may already be due.
    months = [first]
    while len(months) <= BILLS_AHEAD:
        months.append(_next_month(months[-1]))
    published = await _published(session, card, first)
    counted = await _counted(session, card, first, _next_month(months[-1]))

    bills: list[Bill] = []
    open_found = False
    for month in months:
        bank = published.get(month)
        due = bank.due_date if bank else _clamp_day(month.year, month.month, due_day)
        if due < today or len(bills) == BILLS_AHEAD:
            continue
        closes = close_date_for_bill(due, close_day)
        # A purchase on the closing day already goes on the next bill.
        state: State = "upcoming"
        if bank or closes <= today:
            state = "closed"
        elif not open_found:
            state, open_found = "open", True
        bills.append(Bill(
            due=due,
            closes=closes,
            state=state,
            total=counted.get(month, Decimal(0)).quantize(_CENT),
            bank_total=bank.total_amount.quantize(_CENT) if bank else None,
        ))
    return bills


async def card_bills(session: AsyncSession, workspace_id: uuid.UUID) -> list[CardBills]:
    """The open cards of a workspace, by name, each with its next bills."""
    today = app_today()
    rows = await session.execute(
        select(Account)
        .options(selectinload(Account.connection))
        .where(
            Account.workspace_id == workspace_id,
            Account.type == "credit_card",
            Account.is_closed.is_(False),
        )
    )
    cards = sorted(rows.scalars(), key=lambda card: (card.display_name or card.name).casefold())
    return [
        CardBills(
            account_id=card.id,
            name=card.display_name or card.name,
            currency=card.currency,
            has_cycle=bool(card.statement_close_day and card.payment_due_day),
            bills=await _bills(session, card, today),
            newest_purchase=await _newest_purchase(session, card, today),
            synced_at=card.connection.last_sync_at if card.connection else None,
        )
        for card in cards
    ]
