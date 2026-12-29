"""What a purchase would leave in each month, asked before making it (ADR 9003).

Nothing is stored. Each installment is placed the way the purchase would be
once it is real: a month apart, in the month its card bill is paid when the
instance reports cards that way. The months themselves are the leftover the
dashboard shows (ADR 9001), so the two cannot disagree.
"""
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.app_clock import app_today
from app.models.account import Account
from app.services import account_service, admin_service, month_leftover_service
from app.services.credit_card_service import compute_effective_date
from app.services.month_leftover_service import MonthLeftover
from app.services.recurring_transaction_service import _advance_date

#: Each month is a whole dashboard summary; the ones after these are only totalled.
MONTHS_SHOWN = 12


class AccountNotFoundError(ValueError):
    pass


@dataclass(frozen=True)
class MonthEffect:
    before: MonthLeftover
    cost: Decimal

    @property
    def after(self) -> Decimal:
        return self.before.leftover - self.cost


@dataclass(frozen=True)
class PurchasePreview:
    currency: str
    months: list[MonthEffect]
    last_month: date
    later_cost: Decimal


def _installments(amount: Decimal, count: int) -> list[Decimal]:
    """Equal parts that add up to the price: the first ones take the spare cents."""
    cents, spare = divmod(int(amount * 100), count)
    return [Decimal(cents + (index < spare)) / 100 for index in range(count)]


def _cost_by_month(
    amount: Decimal, installments: int, card: Optional[Account]
) -> dict[date, Decimal]:
    today = app_today()
    on = today
    costs: dict[date, Decimal] = {}
    for part in _installments(amount, installments):
        paid = compute_effective_date(on, card.statement_close_day, card.payment_due_day) if card else on
        month = paid.replace(day=1)
        costs[month] = costs.get(month, Decimal(0)) + part
        on = _advance_date(on, "monthly", intended_day=today.day)
    return costs


async def preview(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    amount: Decimal,
    installments: int = 1,
    account_id: Optional[uuid.UUID] = None,
) -> PurchasePreview:
    """`amount` is the whole price, in the person's display currency."""
    card = None
    if account_id is not None:
        account = await account_service.get_account(session, account_id, workspace_id)
        if account is None:
            raise AccountNotFoundError("Account not found")
        by_bill = await admin_service.get_credit_card_accounting_mode(session) == "accrual"
        card = account if by_bill and account.type == "credit_card" else None

    costs = _cost_by_month(amount, installments, card)
    shown = list(costs)[:MONTHS_SHOWN]
    later = list(costs)[MONTHS_SHOWN:]
    months = [
        MonthEffect(
            before=await month_leftover_service.month_leftover(session, workspace_id, user_id, month),
            cost=costs[month],
        )
        for month in shown
    ]
    return PurchasePreview(
        currency=months[0].before.currency,
        months=months,
        last_month=list(costs)[-1],
        later_cost=sum((costs[month] for month in later), Decimal(0)),
    )
