"""What a purchase would leave in each month, before it is made."""
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.app_clock import app_today
from app.models.account import Account
from app.models.recurring_transaction import RecurringTransaction
from app.models.transaction import Transaction
from app.models.user import User
from app.models.workspace import Workspace
from app.schemas.transaction import InstallmentSeriesCreate, TransactionCreate
from app.services import (
    admin_service,
    month_leftover_service,
    purchase_preview_service,
    transaction_service,
)

pytestmark = pytest.mark.asyncio

URL = "/api/purchase-preview"


async def _salary(session: AsyncSession, user: User, workspace: Workspace, account: Account, amount: str = "1000"):
    on = app_today().replace(day=1)
    session.add(
        RecurringTransaction(
            user_id=user.id, workspace_id=workspace.id, account_id=account.id, description="Pay",
            amount=Decimal(amount), currency=user.primary_currency, type="credit", frequency="monthly",
            start_date=on, next_occurrence=on, is_active=True, auto_generate=False,
            created_at=datetime.now(timezone.utc),
        )
    )
    await session.commit()


async def _card(session: AsyncSession, user: User, workspace: Workspace, close: int | None = 26, due: int | None = 2):
    card = Account(
        user_id=user.id, workspace_id=workspace.id, name="Card", type="credit_card", balance=Decimal("0"),
        currency=user.primary_currency, statement_close_day=close, payment_due_day=due,
    )
    session.add(card)
    await session.commit()
    return card


@pytest.mark.parametrize("mode", ["accrual", "cash"])
@pytest.mark.parametrize("on_card", [True, False])
async def test_says_what_the_months_say_once_the_purchase_is_there(
    session: AsyncSession, test_user: User, test_workspace: Workspace, test_account: Account, mode, on_card
):
    await admin_service.set_app_setting(session, "credit_card_accounting_mode", mode)
    await _salary(session, test_user, test_workspace, test_account)
    card = await _card(session, test_user, test_workspace)

    preview = await purchase_preview_service.preview(
        session, test_workspace.id, test_user.id, Decimal("300"), 3, card.id if on_card else None
    )
    await transaction_service.create_installment_series(
        session, test_workspace.id, test_user.id,
        InstallmentSeriesCreate(
            base=TransactionCreate(
                description="Sofa", amount=Decimal("100"), date=app_today(), type="debit",
                account_id=card.id if on_card else test_account.id,
            ),
            installments=3,
        ),
    )

    assert len(preview.months) == 3 and preview.currency == test_user.primary_currency
    for item in preview.months:
        real = await month_leftover_service.month_leftover(
            session, test_workspace.id, test_user.id, item.before.month
        )
        assert item.cost == Decimal("100")
        assert item.before.leftover - real.leftover == item.cost
        assert item.after == real.leftover


async def test_installments_add_up_to_the_price_to_the_cent(
    session: AsyncSession, test_user: User, test_workspace: Workspace
):
    preview = await purchase_preview_service.preview(
        session, test_workspace.id, test_user.id, Decimal("100"), 3
    )

    assert [item.cost for item in preview.months] == [Decimal("33.34"), Decimal("33.33"), Decimal("33.33")]


async def test_installments_after_a_year_are_counted_without_their_months(
    session: AsyncSession, test_user: User, test_workspace: Workspace
):
    today = app_today()
    preview = await purchase_preview_service.preview(
        session, test_workspace.id, test_user.id, Decimal("1400"), 14
    )

    assert len(preview.months) == 12
    assert preview.months[0].before.month == today.replace(day=1)
    assert preview.later_cost == Decimal("200")
    # Thirteen months on from this one.
    years, month = divmod(today.month - 1 + 13, 12)
    assert preview.last_month == date(today.year + years, month + 1, 1)


@pytest.mark.parametrize(
    "today,close,due,months",
    [
        # Bought after the close: the bill of the month after next.
        (date(2026, 1, 27), 26, 2, [date(2026, 3, 1), date(2026, 4, 1)]),
        (date(2026, 1, 25), 26, 2, [date(2026, 2, 1), date(2026, 3, 1)]),
        # Without its days a card reports a purchase on its own date.
        (date(2026, 1, 25), None, None, [date(2026, 1, 1), date(2026, 2, 1)]),
        # February ends before the 31st, and March's installment is back on it, past the close.
        (date(2026, 1, 31), 30, 5, [date(2026, 3, 1), date(2026, 4, 1), date(2026, 5, 1)]),
    ],
)
async def test_each_installment_falls_in_the_month_its_bill_is_paid(
    session: AsyncSession, test_user: User, test_workspace: Workspace, monkeypatch, today, close, due, months
):
    await admin_service.set_app_setting(session, "credit_card_accounting_mode", "accrual")
    card = await _card(session, test_user, test_workspace, close, due)
    monkeypatch.setattr(purchase_preview_service, "app_today", lambda: today)

    preview = await purchase_preview_service.preview(
        session, test_workspace.id, test_user.id, Decimal("80"), len(months), card.id
    )

    assert [item.before.month for item in preview.months] == months


async def test_answers_over_the_api_and_keeps_nothing(
    client: AsyncClient, session: AsyncSession, viewer_auth_headers: dict, test_user: User,
    test_workspace: Workspace, test_account: Account,
):
    await _salary(session, test_user, test_workspace, test_account, "50")
    rows = await session.scalar(select(func.count()).select_from(Transaction))

    response = await client.get(URL, params={"amount": "80.10", "installments": 1}, headers=viewer_auth_headers)

    assert response.status_code == 200
    body = response.json()
    [month] = body["months"]
    assert month["month"] == app_today().replace(day=1).isoformat()
    assert Decimal(month["cost"]) == Decimal("80.10")
    assert Decimal(month["before"]) - Decimal(month["after"]) == Decimal("80.10")
    assert month["has_income"] is True
    assert Decimal(body["later_cost"]) == 0
    assert await session.scalar(select(func.count()).select_from(Transaction)) == rows


async def test_refuses_an_account_from_elsewhere(client: AsyncClient, auth_headers: dict):
    response = await client.get(
        URL, params={"amount": "10", "account_id": str(uuid.uuid4())}, headers=auth_headers
    )
    assert response.status_code == 404


@pytest.mark.parametrize(
    "params", [{}, {"amount": "0"}, {"amount": "-5"}, {"amount": "1.001"}, {"amount": "10", "installments": 0}]
)
async def test_refuses_a_purchase_that_makes_no_sense(client: AsyncClient, auth_headers: dict, params):
    assert (await client.get(URL, params=params, headers=auth_headers)).status_code == 422
