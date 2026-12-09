"""What a month is expected to leave, and the notification when it is short."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.app_clock import app_today
from app.models.account import Account
from app.models.notification import Notification
from app.models.recurring_transaction import RecurringTransaction
from app.models.transaction import Transaction
from app.models.user import User
from app.models.workspace import Workspace
from app.services import admin_service, month_leftover_service, notification_service

pytestmark = pytest.mark.asyncio


def _this_month() -> date:
    return app_today().replace(day=1)


def _next_month() -> date:
    return (_this_month() + timedelta(days=32)).replace(day=1)


def _expected(
    user: User, workspace: Workspace, account: Account, on: date, amount: str, kind: str
) -> RecurringTransaction:
    return RecurringTransaction(
        user_id=user.id, workspace_id=workspace.id, account_id=account.id, description="Planned",
        amount=Decimal(amount), currency=user.primary_currency, type=kind, frequency="monthly",
        start_date=on, next_occurrence=on, is_active=True, auto_generate=False,
        created_at=datetime.now(timezone.utc),
    )


def _row(
    user: User, workspace: Workspace, account: Account, on: date, amount: str, kind: str = "debit", **extra
) -> Transaction:
    values = {
        "user_id": user.id, "workspace_id": workspace.id, "account_id": account.id, "description": "Row",
        "amount": Decimal(amount), "amount_primary": Decimal(amount), "currency": user.primary_currency,
        "date": on, "effective_date": on, "type": kind, "source": "manual", "status": "posted",
    }
    return Transaction(**{**values, **extra})


async def _mine(session: AsyncSession, user: User) -> list[Notification]:
    query = select(Notification).where(
        Notification.kind == "month_overspent",
        Notification.user_id == user.id,
        Notification.resolved_at.is_(None),
    )
    return list((await session.execute(query)).scalars())


async def test_leftover_is_expected_income_minus_expected_spending(
    session: AsyncSession, test_user: User, test_workspace: Workspace, test_account: Account
):
    month = _next_month()
    session.add_all([
        _expected(test_user, test_workspace, test_account, month + timedelta(days=4), "3000", "credit"),
        _expected(test_user, test_workspace, test_account, month + timedelta(days=9), "1000", "debit"),
        _row(test_user, test_workspace, test_account, month + timedelta(days=1), "500"),
    ])
    await session.commit()

    got = await month_leftover_service.month_leftover(session, test_workspace.id, test_user.id, month)

    assert got.month == month and got.currency == test_user.primary_currency
    assert (got.income, got.expenses, got.leftover) == (Decimal("3000.00"), Decimal("1500.00"), Decimal("1500.00"))


@pytest.mark.parametrize("mode,this_month,next_month", [("accrual", "0.00", "700.00"), ("cash", "700.00", "0.00")])
async def test_a_card_purchase_counts_in_the_month_the_instance_reports_it(
    session: AsyncSession, test_user: User, test_workspace: Workspace, test_connection, mode, this_month, next_month
):
    card = Account(
        user_id=test_user.id, workspace_id=test_workspace.id, connection_id=test_connection.id,
        external_id="card-ext", name="Card",
        type="credit_card", balance=Decimal("0"), currency=test_user.primary_currency,
    )
    session.add(card)
    await session.flush()
    # Bought this month, on a bill due next month.
    session.add(
        _row(
            test_user, test_workspace, card, _this_month(), "700",
            effective_date=_next_month() + timedelta(days=1),
        )
    )
    await session.commit()
    await admin_service.set_app_setting(session, "credit_card_accounting_mode", mode)

    months = await month_leftover_service.upcoming(session, test_workspace.id, test_user.id)

    assert [item.month for item in months] == [
        _this_month(), _next_month(), (_next_month() + timedelta(days=32)).replace(day=1),
    ]
    assert [str(item.expenses) for item in months[:2]] == [this_month, next_month]


async def test_a_month_that_goes_short_is_told_again_as_it_gets_worse_and_ends_when_it_recovers(
    session: AsyncSession, test_user: User, test_workspace: Workspace, test_account: Account
):
    month = _next_month()
    session.add_all([
        _expected(test_user, test_workspace, test_account, month + timedelta(days=4), "1000", "credit"),
        _row(test_user, test_workspace, test_account, month + timedelta(days=1), "1200"),
    ])
    await session.commit()
    await notification_service.evaluate_workspace(session, test_workspace.id)

    [told] = await _mine(session, test_user)
    assert told.data["month"] == month.isoformat()
    assert (told.data["income"], told.data["expenses"], told.data["short"]) == ("1000.00", "1200.00", "200.00")
    assert told.data["currency"] == test_user.primary_currency

    # Read, and nothing changed: it stays read.
    told.read_at = datetime.now(timezone.utc)
    await session.commit()
    await notification_service.evaluate_workspace(session, test_workspace.id)
    [told] = await _mine(session, test_user)
    assert told.read_at is not None

    # Another purchase digs deeper: it asks again, with the new figure.
    session.add(_row(test_user, test_workspace, test_account, month + timedelta(days=2), "50"))
    await session.commit()
    await notification_service.evaluate_workspace(session, test_workspace.id)
    [told] = await _mine(session, test_user)
    assert told.read_at is None and told.data["short"] == "250.00"

    # Money comes in and the month is back above zero.
    session.add(_row(test_user, test_workspace, test_account, month + timedelta(days=3), "500", "credit"))
    await session.commit()
    await notification_service.evaluate_workspace(session, test_workspace.id)
    assert await _mine(session, test_user) == []


async def test_a_month_with_no_income_expected_is_not_told(
    session: AsyncSession, test_user: User, test_workspace: Workspace, test_account: Account
):
    session.add(_row(test_user, test_workspace, test_account, _next_month() + timedelta(days=1), "900"))
    await session.commit()
    await notification_service.evaluate_workspace(session, test_workspace.id)

    assert await _mine(session, test_user) == []


async def test_a_workspace_with_no_income_in_sight_is_not_read(
    session: AsyncSession, test_user: User, test_workspace: Workspace, test_account: Account
):
    session.add(_row(test_user, test_workspace, test_account, _next_month() + timedelta(days=1), "900"))
    await session.commit()
    with patch.object(month_leftover_service, "upcoming", AsyncMock(return_value=[])) as read:
        await notification_service.evaluate_workspace(session, test_workspace.id)
        read.assert_not_awaited()

        # Pay kept as a recurring entry is a plan to be short of.
        session.add(
            _expected(test_user, test_workspace, test_account, _next_month() + timedelta(days=4), "1000", "credit")
        )
        await session.commit()
        await notification_service.evaluate_workspace(session, test_workspace.id)
        read.assert_awaited()
