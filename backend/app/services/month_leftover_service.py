"""What a month is expected to leave: its expected income minus its expected spending.

Both figures are the dashboard's own projected totals, so this number and
the dashboard never disagree: what already posted in the month, what is
pending or dated ahead (a card purchase waiting for its bill, an installment)
and the recurring entries not generated yet. With credit cards reported on
the bill's due date (`credit_card_accounting_mode` = `accrual`), a purchase
counts in the month its bill is paid.
"""
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.app_clock import app_today
from app.services import dashboard_service

#: The current month and the two after it: a card purchase made today is due
#: at most two months ahead.
MONTHS_AHEAD = 3

_CENT = Decimal("0.01")


@dataclass(frozen=True)
class MonthLeftover:
    month: date
    currency: str
    income: Decimal
    expenses: Decimal

    @property
    def leftover(self) -> Decimal:
        return self.income - self.expenses


async def month_leftover(
    session: AsyncSession, workspace_id: uuid.UUID, user_id: uuid.UUID, month: date
) -> MonthLeftover:
    """Expected income and spending of `month`, in the person's display currency."""
    month = month.replace(day=1)
    summary = await dashboard_service.get_summary(session, workspace_id, user_id, month)
    return MonthLeftover(
        month=month,
        currency=summary.primary_currency,
        # The summary rounds to cents and hands out floats.
        income=Decimal(str(summary.projected_income_primary)).quantize(_CENT),
        expenses=Decimal(str(summary.projected_expenses_primary)).quantize(_CENT),
    )


async def upcoming(
    session: AsyncSession, workspace_id: uuid.UUID, user_id: uuid.UUID, months: int = MONTHS_AHEAD
) -> list[MonthLeftover]:
    """The current month and the ones after it, `months` in all."""
    month = app_today().replace(day=1)
    found = []
    for _ in range(months):
        found.append(await month_leftover(session, workspace_id, user_id, month))
        month = (month + timedelta(days=32)).replace(day=1)
    return found
