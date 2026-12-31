"""Each card's bills, to check against what the bank shows (ADR 9009).

The bill to pay next and the ones after it, with what Securo counts on each
and, once the bank published the bill, what the bank says it is. What counts
is what `counts_on_bill` says the bank bills, placed where a purchase is
placed everywhere else: on the bill chosen by hand, or else on the one its
`effective_date` names. A bill is one cycle of the card, not a calendar
month: the bank may publish it due a few days off the card's own due day,
into the next month too.
"""
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal, Optional

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.app_clock import app_today
from app.models.account import Account
from app.models.credit_card_bill import CreditCardBill
from app.models.transaction import Transaction
from app.services._query_filters import amount_in_account_currency, counts_on_bill
from app.services.connection_service import _bill_closing_date
from app.services.credit_card_service import _clamp_day, close_date_for_bill

#: The bill to pay next and the two after it: a purchase made today is on one of them.
BILLS_AHEAD = 3
_CENT = Decimal("0.01")
#: How far from the card's own due day the bank may publish a bill due, weekends and holidays counted.
_DUE_DAY_MOVES = timedelta(days=15)
#: What the person typed or told and what Securo wrote itself: not what the bank sent.
_NOT_FROM_THE_BANK = ("manual", "recurring", "transfer", "opening_balance")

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
    #: The day of the newest purchase the bank sent, by a connection or a file: what the bank shows
    #: after it is missing here, unless the person told it.
    newest_purchase: Optional[date]
    #: When the bank was last read, for a card that comes from a connection.
    synced_at: Optional[datetime]


@dataclass
class _Cycle:
    """One bill of the card: the day the card's own days put it due on, and
    the bill the bank published for it, if it did."""
    own_due: date
    published: Optional[CreditCardBill] = None
    total: Decimal = field(default_factory=Decimal)

    @property
    def due(self) -> date:
        return self.published.due_date if self.published else self.own_due

    def closes(self, close_day: int) -> date:
        """The day the bank says it closes, or else the card's own closing day before it."""
        said = _bill_closing_date(self.published, None) if self.published else None
        return said or close_date_for_bill(self.own_due, close_day)

    @property
    def last_day(self) -> date:
        """Rows dated after the bill before and up to this day are on this one:
        the bank dates them on its due date, Securo on the card's own."""
        return max(self.own_due, self.due)


def _month(day: date) -> date:
    return day.replace(day=1)


def _next_month(month: date) -> date:
    return (month + timedelta(days=32)).replace(day=1)


def _previous_month(month: date) -> date:
    return (month - timedelta(days=1)).replace(day=1)


async def _published(session: AsyncSession, card: Account, since: date) -> list[CreditCardBill]:
    rows = await session.execute(
        select(CreditCardBill)
        .where(CreditCardBill.account_id == card.id, CreditCardBill.due_date >= since)
        .order_by(CreditCardBill.due_date)
    )
    return list(rows.scalars())


async def _counted(session: AsyncSession, card: Account, after: date, until: date) -> list[tuple[date, Decimal]]:
    """What counts on a bill, by the day it is placed on, refunds taken off."""
    placed = func.coalesce(Transaction.effective_bill_date, Transaction.effective_date)
    rows = await session.execute(
        select(placed, Transaction.type, func.sum(amount_in_account_currency(card.currency)))
        .where(
            Transaction.account_id == card.id,
            placed > after,
            placed <= until,
            counts_on_bill(),
            Transaction.source != "opening_balance",
        )
        .group_by(placed, Transaction.type)
    )
    return [(on, Decimal(str(amount or 0)) * (1 if kind == "debit" else -1)) for on, kind, amount in rows]


async def _cycles(session: AsyncSession, card: Account, today: date, due_day: int) -> list[_Cycle]:
    """The card's bills around today, each with the bank's bill and its total.
    The first only marks where the second begins."""
    # Two months back: a bill the bank moved into this month is still to pay,
    # and the one before it says where it begins.
    month = _previous_month(_previous_month(_month(today)))
    cycles: list[_Cycle] = []
    while len(cycles) < BILLS_AHEAD + 4:
        cycles.append(_Cycle(_clamp_day(month.year, month.month, due_day)))
        month = _next_month(month)
    for bill in await _published(session, card, cycles[0].own_due - _DUE_DAY_MOVES):
        nearest = min(cycles, key=lambda cycle: abs(cycle.own_due - bill.due_date))
        if abs(nearest.own_due - bill.due_date) <= _DUE_DAY_MOVES:
            # Two for one cycle would be the bank's doing: the later one stands.
            nearest.published = bill
    for on, amount in await _counted(session, card, cycles[0].last_day, cycles[-1].last_day):
        # The first whose last day has not passed: last days only grow.
        next(cycle for cycle in cycles[1:] if on <= cycle.last_day).total += amount
    return cycles[1:]


async def _newest_purchase(session: AsyncSession, card: Account, today: date) -> Optional[date]:
    """The day of the last purchase the bank sent. A later part of a purchase
    in installments is not one: the bank sent it when the purchase was made
    and dates it on its own month. Nor is a charge Securo writes out of a
    published bill."""
    return await session.scalar(
        select(func.max(Transaction.date)).where(
            Transaction.account_id == card.id,
            Transaction.type == "debit",
            Transaction.date <= today,
            counts_on_bill(),
            Transaction.source.not_in(_NOT_FROM_THE_BANK),
            or_(Transaction.installment_number.is_(None), Transaction.installment_number <= 1),
            or_(Transaction.external_id.is_(None), Transaction.external_id.not_like("bill_charge:%")),
        )
    )


async def _bills(session: AsyncSession, card: Account, today: date) -> list[Bill]:
    close_day, due_day = card.statement_close_day, card.payment_due_day
    if not close_day or not due_day:
        return []
    bills: list[Bill] = []
    open_found = False
    for cycle in await _cycles(session, card, today, due_day):
        if cycle.due < today or len(bills) == BILLS_AHEAD:
            continue
        closes = cycle.closes(close_day)
        state: State = "upcoming"
        # A purchase on the closing day already goes on the next bill. A bill
        # the bank publishes before that day still takes purchases.
        if closes <= today:
            state = "closed"
        elif not open_found:
            state, open_found = "open", True
        bills.append(Bill(
            due=cycle.due,
            closes=closes,
            state=state,
            total=cycle.total.quantize(_CENT),
            bank_total=cycle.published.total_amount.quantize(_CENT) if cycle.published else None,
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
