"""The bill the bank announces for a card purchase before that bill closes (ADR 9005)."""
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.app_clock import app_today
from app.models.account import Account
from app.models.category import Category
from app.models.user import User
from app.models.workspace import Workspace
from app.providers.base import BillData
from app.schemas.account import AccountUpdate
from app.services import account_service, admin_service, month_leftover_service, told_purchase_service
from app.services.credit_card_service import apply_effective_date, compute_effective_date
from app.services.recurring_transaction_service import _advance_date
from tests.test_told_purchases import _category, _charge, _connected, _rows, _sync, _tell

CLOSES, DUE = 26, 2


@pytest_asyncio.fixture
async def card(session: AsyncSession, test_user: User, test_workspace: Workspace) -> Account:
    return await _connected(session, test_user, test_workspace, "credit_card")


@pytest_asyncio.fixture
async def groceries(session: AsyncSession, test_user: User, test_workspace: Workspace) -> Category:
    return await _category(session, test_user, test_workspace, "Groceries")


def _bill_due(months_later: int, bought: date | None = None) -> date:
    due = compute_effective_date(bought or app_today(), CLOSES, DUE)
    for _ in range(months_later):
        due = _advance_date(due, "monthly", intended_day=DUE)
    return due


def _announced(due: date) -> dict[str, Any]:
    return {"creditCardMetadata": {"billForecastDate": due.strftime("%Y-%m")}}


def _postponed(amount: str, months_later: int, **extra):
    return _charge(amount, status="pending", raw_data=_announced(_bill_due(months_later)), **extra)


def _placed(announced: Any, kind: str = "credit_card", override: date | None = None, bill: date | None = None) -> date:
    row = SimpleNamespace(
        date=date(2026, 12, 20), effective_bill_date=override, effective_date=None,
        raw_data={"creditCardMetadata": {"billForecastDate": announced}},
    )
    apply_effective_date(
        row, SimpleNamespace(type=kind, statement_close_day=3, payment_due_day=10), bill_due_date=bill,
    )
    return row.effective_date


@pytest.mark.parametrize("announced, due", [
    ("2027-03", date(2027, 3, 10)),
    ("2027-03-10", date(2027, 3, 10)),
    ("2027-01", date(2027, 1, 10)),
    ("2026-06", date(2027, 1, 10)),
    ("soon", date(2027, 1, 10)),
    ("2027-13", date(2027, 1, 10)),
    (202703, date(2027, 1, 10)),
    (None, date(2027, 1, 10)),
])
def test_a_later_announced_bill_moves_the_purchase(announced, due):
    assert _placed(announced) == due


def test_the_closed_bill_and_the_persons_choice_win_over_the_announced_one():
    assert _placed("2027-03", bill=date(2027, 2, 10)) == date(2027, 2, 10)
    assert _placed("2027-03", override=date(2027, 4, 10)) == date(2027, 4, 10)


def test_off_a_card_nothing_is_announced():
    assert _placed("2027-03", kind="checking") == date(2026, 12, 20)


@pytest.mark.parametrize("raw", [None, [], {}, {"creditCardMetadata": None}, {"creditCardMetadata": "x"}])
def test_a_purchase_without_the_banks_details_follows_the_cycle(raw):
    row = SimpleNamespace(date=date(2026, 12, 20), effective_bill_date=None, effective_date=None, raw_data=raw)
    apply_effective_date(row, SimpleNamespace(type="credit_card", statement_close_day=3, payment_due_day=10))
    assert row.effective_date == date(2027, 1, 10)


@pytest.mark.asyncio
async def test_a_postponed_purchase_counts_in_the_month_it_is_paid(
    session: AsyncSession, test_user: User, test_workspace: Workspace, card: Account
):
    await admin_service.set_app_setting(session, "credit_card_accounting_mode", "accrual")

    await _sync(session, card, [_postponed("36.50", 2)])

    async def spent(on: date) -> Decimal:
        return (await month_leftover_service.month_leftover(session, test_workspace.id, test_user.id, on)).expenses

    assert await spent(_bill_due(0)) == 0
    assert await spent(_bill_due(2)) == Decimal("36.50")


@pytest.mark.asyncio
async def test_a_purchase_already_here_moves_when_the_bank_announces_its_bill(session: AsyncSession, card: Account):
    charge = _charge("36.50", status="pending", raw_data={"id": "x"})
    await _sync(session, card, [charge])
    [row] = await _rows(session, card)
    assert row.effective_date == _bill_due(0)

    charge.raw_data = _announced(_bill_due(2))
    await _sync(session, card, [charge])

    [row] = await _rows(session, card)
    assert row.effective_date == _bill_due(2)


@pytest.mark.asyncio
async def test_a_bill_chosen_by_hand_stays_when_the_bank_announces_another(session: AsyncSession, card: Account):
    charge = _charge("36.50", status="pending")
    await _sync(session, card, [charge])
    [row] = await _rows(session, card)
    row.effective_bill_date = row.effective_date = _bill_due(1)
    await session.commit()

    charge.raw_data = _announced(_bill_due(2))
    await _sync(session, card, [charge])

    [row] = await _rows(session, card)
    assert row.effective_date == _bill_due(1)


@pytest.mark.asyncio
async def test_the_bill_that_closed_replaces_the_announced_one(session: AsyncSession, card: Account):
    charge = _postponed("36.50", 2)
    await _sync(session, card, [charge])
    closed = _bill_due(1) + timedelta(days=3)

    charge.bill_external_id = "bill-1"
    bill = BillData(external_id="bill-1", due_date=closed, total_amount=Decimal("36.50"), currency="BRL")
    await _sync(session, card, [charge], bills=[bill])
    charge.bill_external_id = None
    await _sync(session, card, [charge], bills=[bill])

    [row] = await _rows(session, card)
    assert row.effective_date == closed


@pytest.mark.asyncio
async def test_changing_the_cards_days_keeps_a_purchase_on_the_announced_month(session: AsyncSession, card: Account):
    await _sync(session, card, [_postponed("36.50", 2)])

    await account_service.update_account(session, card.id, card.workspace_id, AccountUpdate(payment_due_day=5))

    [row] = await _rows(session, card)
    assert row.effective_date == _bill_due(2).replace(day=5)


@pytest.mark.asyncio
@pytest.mark.parametrize("told, charged", [("50.00", "66.00"), ("40.00", "43.00"), ("30.00", "36.50")])
async def test_a_told_purchase_takes_the_larger_fee_of_a_postponed_charge(
    session: AsyncSession, card: Account, groceries: Category, told: str, charged: str
):
    await _tell(session, card, groceries, told)

    await _sync(session, card, [_postponed(charged, 2)])

    [row] = await _rows(session, card)
    assert (row.description, row.amount, row.category_id) == ("Corner shop", Decimal(charged), groceries.id)
    assert row.effective_date == _bill_due(2)


@pytest.mark.asyncio
@pytest.mark.parametrize("charged, months_later", [("36.50", 0), ("42.10", 2)])
async def test_a_fee_that_postponing_does_not_explain_is_another_purchase(
    session: AsyncSession, card: Account, groceries: Category, charged: str, months_later: int
):
    await _tell(session, card, groceries, "30.00")

    await _sync(session, card, [_postponed(charged, months_later)])

    assert len(await _rows(session, card)) == 2


@pytest.mark.asyncio
async def test_a_postponed_charge_that_came_first_is_shown(session: AsyncSession, card: Account, groceries: Category):
    await _sync(session, card, [_postponed("36.50", 2)])

    told = await _tell(session, card, groceries, "30.00", is_new=False)

    [row] = await _rows(session, card)
    assert [found.id for found in told.already_there] == [row.id]
    assert await told_purchase_service.waiting(session, card.workspace_id) == []
