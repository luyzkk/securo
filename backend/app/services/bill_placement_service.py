"""Card purchases whose bill is not the one their date points at (ADR 9005).

The card's page reads a bill as a window of purchase dates. That misses an
installment dated on its bill's due day and a purchase postponed to a later
bill: both are still unbilled, and only their due date says where they go.
"""
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

from sqlalchemy import and_, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.app_clock import app_today
from app.models.account import Account
from app.models.credit_card_bill import CreditCardBill
from app.models.transaction import Transaction
from app.services._query_filters import is_card_repayment
from app.services.credit_card_service import apply_effective_date, compute_effective_date

# A bank moves a due date by some days, never by half a month.
_SAME_BILL = timedelta(days=15)

# Bills close monthly and a purchase waits for two of them at most.
_REFILED_FOR = timedelta(days=120)


@dataclass
class Moved:
    """The purchases of one view: the ones it shows whatever their date, and
    the ones it leaves to an earlier or a later bill."""

    here: list[uuid.UUID] = field(default_factory=list)
    earlier: list[uuid.UUID] = field(default_factory=list)
    later: list[uuid.UUID] = field(default_factory=list)

    def place(self, in_view):
        """`in_view`, the view's own condition by date, with these applied."""
        if self.earlier or self.later:
            in_view = and_(in_view, Transaction.id.not_in(self.earlier + self.later))
        return or_(in_view, Transaction.id.in_(self.here)) if self.here else in_view

    def older(self, before):
        """`before`, the condition for older debt, with these applied."""
        if self.here or self.later:
            before = and_(before, Transaction.id.not_in(self.here + self.later))
        return or_(before, Transaction.id.in_(self.earlier)) if self.earlier else before


async def moved_purchases(
    session: AsyncSession,
    account_id: uuid.UUID,
    days: tuple[Optional[int], Optional[int]],
    window: tuple[date, date],
    bill_id: Optional[uuid.UUID] = None,
) -> Moved:
    """How a bill's view, or with no `bill_id` an unbilled cycle's, places them."""
    moved = Moved()
    if not all(days):
        return moved
    rows = (await session.execute(
        select(Transaction.id, Transaction.date, Transaction.effective_date).where(
            Transaction.account_id == account_id,
            Transaction.source == "sync",
            Transaction.bill_id.is_(None),
            Transaction.effective_bill_date.is_(None),
            # A payment pays the bill it was made for, whatever its cycle.
            not_(is_card_repayment()),
            # On its own date, unless an installment, it was never placed: the
            # card had no closing and due days then.
            or_(
                Transaction.effective_date != Transaction.date,
                Transaction.installment_purchase_date != Transaction.date,
            ),
        )
    )).all()
    placed = [(row.id, row.effective_date, compute_effective_date(row.date, *days)) for row in rows]
    placed = [each for each in placed if each[1] != each[2]]
    if not placed:
        return moved

    closed = {
        bill: due for bill, due in (await session.execute(
            select(CreditCardBill.id, CreditCardBill.due_date).where(CreditCardBill.account_id == account_id)
        )).all()
    }
    if bill_id is not None:
        if bill_id not in closed:
            return moved
        first_due = last_due = closed[bill_id]
    else:
        first_due, last_due = (compute_effective_date(day, *days) for day in window)
    # The page has no view for the bills after the open one.
    takes_the_rest = bill_id is None and window[0] <= app_today() <= window[1]

    def has_closed(due: date) -> bool:
        return any(abs(due - other) <= _SAME_BILL for other in closed.values())

    for row_id, due, cycle_due in placed:
        if due < first_due - _SAME_BILL:
            moved.earlier.append(row_id)
        elif due <= last_due + _SAME_BILL:
            moved.here.append(row_id)
        elif bill_id is not None:
            moved.later.append(row_id)
        elif takes_the_rest and has_closed(cycle_due) and not has_closed(due):
            moved.here.append(row_id)
    return moved


async def refile_unbilled(session: AsyncSession, account: Account) -> None:
    """Place again the purchases still waiting for their bill.

    A sync lists a purchase for some days only, and what the bank said about
    its bill is in the row all along."""
    if account.type != "credit_card":
        return
    rows = await session.execute(
        select(Transaction).where(
            Transaction.account_id == account.id,
            Transaction.source == "sync",
            Transaction.bill_id.is_(None),
            Transaction.date >= app_today() - _REFILED_FOR,
        )
    )
    for row in rows.scalars():
        apply_effective_date(row, account)
