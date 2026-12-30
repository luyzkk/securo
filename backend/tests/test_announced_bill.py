"""The bill the bank announces for a card purchase before that bill closes (ADR 9005)."""
import uuid
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.app_clock import app_today
from app.models.account import Account
from app.models.category import Category
from app.models.credit_card_bill import CreditCardBill
from app.models.transaction import Transaction
from app.models.user import User
from app.models.workspace import Workspace
from app.providers.base import BillData
from app.schemas.account import AccountUpdate
from app.services import (
    account_service,
    admin_service,
    month_leftover_service,
    told_purchase_service,
    transaction_service,
)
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


def _installment(number: int, bought: date, on: date, amount: str = "10.00", **extra):
    return _charge(
        amount, on, status="pending", installment_number=number, total_installments=12,
        installment_purchase_date=bought, **extra,
    )


@pytest.mark.parametrize("number, on, due", [
    (7, date(2027, 1, 14), date(2027, 1, 14)),
    (8, date(2027, 2, 15), date(2027, 2, 14)),
    (9, date(2027, 3, 18), date(2027, 3, 14)),
    # Dated in the cycle, as other banks do.
    (7, date(2026, 12, 12), date(2027, 1, 14)),
    # Billed a month after its turn.
    (7, date(2027, 1, 25), date(2027, 2, 14)),
    (7, date(2027, 1, 7), date(2027, 2, 14)),
])
def test_an_installment_dated_on_its_bills_due_day_is_paid_on_that_bill(number, on, due):
    row = SimpleNamespace(
        date=on, effective_bill_date=None, effective_date=None, raw_data=None,
        installment_number=number, installment_purchase_date=date(2026, 6, 12),
    )
    apply_effective_date(row, SimpleNamespace(type="credit_card", statement_close_day=7, payment_due_day=14))
    assert row.effective_date == due


@pytest.mark.asyncio
async def test_a_sync_refiles_the_open_purchases_it_no_longer_lists(session: AsyncSession, card: Account):
    bought = app_today() - timedelta(days=40)
    due = _bill_due(2, bought)
    postponed = _charge("36.50", bought, status="pending", raw_data=_announced(due))
    scheduled = _installment(3, bought, due)
    await _sync(session, card, [postponed, scheduled])
    for row in await _rows(session, card):
        row.effective_date = compute_effective_date(row.date, CLOSES, DUE) + timedelta(days=1)
    await session.commit()

    await _sync(session, card, [])

    assert [row.effective_date for row in await _rows(session, card)] == [due, due]


@pytest.mark.asyncio
async def test_a_sync_leaves_a_bill_chosen_by_hand_and_a_closed_one(session: AsyncSession, card: Account):
    closed = _bill_due(0) + timedelta(days=3)
    bill = BillData(external_id="bill-1", due_date=closed, total_amount=Decimal("10"), currency="BRL")
    billed = _charge("10.00", status="posted", bill_external_id="bill-1", raw_data=_announced(_bill_due(2)))
    chosen = _postponed("36.50", 2)
    await _sync(session, card, [billed, chosen], bills=[bill])
    by_amount = {row.amount: row for row in await _rows(session, card)}
    moved = by_amount[Decimal("36.50")]
    moved.effective_bill_date = moved.effective_date = _bill_due(1)
    await session.commit()

    await _sync(session, card, [])

    assert {row.amount: row.effective_date for row in await _rows(session, card)} == {
        Decimal("10.00"): closed, Decimal("36.50"): _bill_due(1),
    }


class TestOnTheCardsPage:
    """Closes on the 26th, due on the 2nd. December's bill closed on 26/11."""

    BOUGHT = date(2026, 11, 20)
    DECEMBER = (date(2026, 11, 3), date(2026, 12, 2))
    OPEN = (date(2026, 11, 26), date(2026, 12, 25))

    @pytest.fixture(autouse=True)
    def _on_december_tenth(self, monkeypatch):
        for module in ("account_service", "bill_placement_service"):
            monkeypatch.setattr(f"app.services.{module}.app_today", lambda: date(2026, 12, 10))

    async def _page(self, session: AsyncSession, card: Account, window, due: date | None = None):
        scope: dict[str, Any] = {"unbilled_only": True}
        if due is not None:
            scope = {"bill_id": await session.scalar(
                select(CreditCardBill.id).where(CreditCardBill.account_id == card.id, CreditCardBill.due_date == due)
            )}
        rows, _, _ = await transaction_service.get_transactions(
            session, card.workspace_id, card.user_id, account_ids=[card.id],
            from_date=window[0], to_date=window[1], statement_view=True, **scope,
        )
        summary = await account_service.get_account_summary(session, card.id, card.workspace_id, *window, **scope)
        assert summary is not None
        return sorted(row.amount for row in rows), Decimal(str(summary["projected_expenses"])).quantize(Decimal("0.01"))

    @staticmethod
    def _bill(due: date, total: str) -> BillData:
        return BillData(external_id=f"bill-{due}", due_date=due, total_amount=Decimal(total), currency="BRL")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", ["pending", "posted"])
    async def test_a_postponed_purchase_waits_in_the_open_cycle(self, session: AsyncSession, card: Account, status: str):
        december = self._bill(date(2026, 12, 2), "10")
        on_it = _charge("10.00", self.BOUGHT, bill_external_id=december.external_id)
        late = _charge("36.50", self.BOUGHT, status=status, raw_data=_announced(date(2027, 2, 2)))
        open_one = _charge("5.00", date(2026, 12, 5), status=status)
        await _sync(session, card, [on_it, late, open_one], bills=[december])

        assert await self._page(session, card, self.DECEMBER, date(2026, 12, 2)) == ([Decimal("10.00")], Decimal("10.00"))
        assert await self._page(session, card, self.OPEN) == ([Decimal("5.00"), Decimal("36.50")], Decimal("41.50"))

    @pytest.mark.asyncio
    async def test_a_postponed_purchase_joins_its_bill_when_it_closes_on_another_day(
        self, session: AsyncSession, card: Account
    ):
        bills = [self._bill(due, "1") for due in (date(2026, 12, 2), date(2027, 1, 2), date(2027, 2, 3))]
        late = _charge("36.50", self.BOUGHT, status="pending", raw_data=_announced(date(2027, 2, 2)))
        await _sync(session, card, [late], bills=bills)

        february = (date(2027, 1, 3), date(2027, 2, 3))
        assert await self._page(session, card, february, date(2027, 2, 3)) == ([Decimal("36.50")], Decimal("36.50"))
        assert await self._page(session, card, self.DECEMBER, date(2026, 12, 2)) == ([], Decimal("0.00"))

    @pytest.mark.asyncio
    async def test_a_postponed_purchase_leaves_the_cycle_whose_bill_is_still_to_come(
        self, session: AsyncSession, card: Account, monkeypatch
    ):
        """Between the close and the bill the page shows that cycle and the open one."""
        for module in ("account_service", "bill_placement_service"):
            monkeypatch.setattr(f"app.services.{module}.app_today", lambda: date(2026, 12, 30))
        late = _charge("36.50", date(2026, 12, 10), status="pending", raw_data=_announced(date(2027, 3, 2)))
        spent = _charge("50.00", date(2026, 12, 27))
        paid = _charge("20.00", date(2026, 12, 28), type="credit")
        await _sync(session, card, [late, spent, paid], bills=[self._bill(date(2026, 12, 2), "10")])
        await self._pair_the_payment(session, card)

        assert await self._page(session, card, self.OPEN) == ([], Decimal("0.00"))
        rows, total = await self._page(session, card, (date(2026, 12, 26), date(2027, 1, 25)))
        assert (rows, total) == ([Decimal("20.00"), Decimal("36.50"), Decimal("50.00")], Decimal("66.50"))

    @staticmethod
    async def _pair_the_payment(session: AsyncSession, card: Account) -> None:
        payment = next(row for row in await _rows(session, card) if row.type == "credit")
        payment.transfer_pair_id = uuid.uuid4()
        opening = await session.scalar(select(Transaction).where(Transaction.source == "opening_balance"))
        if opening is not None:
            await session.delete(opening)
        await session.commit()

    @pytest.mark.asyncio
    async def test_an_installment_dated_on_the_due_day_is_in_the_cycle_that_bill_closes(
        self, session: AsyncSession, card: Account
    ):
        december = self._bill(date(2026, 12, 2), "10")
        bought = date(2026, 6, 10)
        await _sync(session, card, [
            _installment(7, bought, date(2027, 1, 2), "10.00"), _installment(8, bought, date(2027, 2, 2), "11.00"),
        ], bills=[december])

        assert await self._page(session, card, self.OPEN) == ([Decimal("10.00")], Decimal("10.00"))

    @pytest.mark.asyncio
    async def test_what_is_paid_later_is_not_older_debt_of_a_bill(self, session: AsyncSession, card: Account):
        """A payment settles older debt first, so counting the postponed one would hide the payment."""
        january = self._bill(date(2027, 1, 2), "50")
        late = _charge("36.50", self.BOUGHT, raw_data=_announced(date(2027, 3, 2)))
        spent = _charge("50.00", date(2026, 12, 1), bill_external_id=january.external_id)
        paid = _charge("20.00", date(2026, 12, 9), type="credit", bill_external_id=january.external_id)
        await _sync(session, card, [late, spent, paid], bills=[self._bill(date(2026, 12, 2), "10"), january])
        await self._pair_the_payment(session, card)

        _, total = await self._page(session, card, (date(2026, 12, 3), date(2027, 1, 2)), date(2027, 1, 2))
        assert total == Decimal("30.00")
