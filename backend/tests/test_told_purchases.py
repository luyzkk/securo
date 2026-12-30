"""A purchase the person tells Securo about, and the bank charge that joins it (ADR 9004)."""
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.app_clock import app_today
from app.models.account import Account
from app.models.bank_connection import BankConnection
from app.models.category import Category
from app.models.payee import Payee
from app.models.recurring_transaction import RecurringTransaction
from app.models.transaction import Transaction
from app.models.user import User
from app.models.workspace import Workspace
from app.providers.base import AccountData, BillData, TransactionData
from app.schemas.rule import RuleAction, RuleCondition, RuleCreate
from app.services import admin_service, month_leftover_service, purchase_question_service, told_purchase_service
from app.services.connection_service import sync_connection
from app.services.rule_service import create_rule

pytestmark = pytest.mark.asyncio

URL = "/api/told-purchases"
WALLET = "Wallet*Someone"


@pytest_asyncio.fixture
async def groceries(session: AsyncSession, test_user: User, test_workspace: Workspace) -> Category:
    return await _category(session, test_user, test_workspace, "Groceries")


@pytest_asyncio.fixture
async def card(session: AsyncSession, test_user: User, test_workspace: Workspace) -> Account:
    return await _connected(session, test_user, test_workspace, "credit_card")


async def _category(session: AsyncSession, user: User, workspace: Workspace, name: str) -> Category:
    category = Category(user_id=user.id, workspace_id=workspace.id, name=name)
    session.add(category)
    await session.commit()
    return category


async def _connected(session: AsyncSession, user: User, workspace: Workspace, kind: str) -> Account:
    connection = BankConnection(
        user_id=user.id, workspace_id=workspace.id, provider="test", external_id=f"ext-{uuid.uuid4().hex[:8]}",
        institution_name="Bank", credentials={"token": "fake"}, status="active",
        last_sync_at=datetime.now(timezone.utc), created_at=datetime.now(timezone.utc),
    )
    session.add(connection)
    await session.flush()
    account = Account(
        user_id=user.id, workspace_id=workspace.id, connection_id=connection.id, name="Connected", type=kind,
        external_id="acc-1", balance=Decimal("0"), currency="BRL",
        statement_close_day=26 if kind == "credit_card" else None,
        payment_due_day=2 if kind == "credit_card" else None,
    )
    session.add(account)
    await session.commit()
    return account


def _charge(amount: str, on: date | None = None, **extra) -> TransactionData:
    values: dict[str, Any] = {
        "external_id": f"tx-{uuid.uuid4().hex[:8]}", "description": WALLET, "amount": Decimal(amount),
        "date": on or app_today(), "type": "debit", "currency": "BRL",
    }
    return TransactionData(**{**values, **extra})


def _parcels(amounts: list[str], bought: date | None = None, **extra) -> list[TransactionData]:
    bought = bought or app_today()
    return [
        _charge(
            amount, bought + timedelta(days=30 * index), installment_number=index + 1,
            total_installments=len(amounts), installment_purchase_date=bought, status="pending", **extra,
        )
        for index, amount in enumerate(amounts)
    ]


async def _sync(session: AsyncSession, account: Account, charges: list[TransactionData], bills=()) -> None:
    provider = AsyncMock()
    provider.refresh_credentials = AsyncMock(return_value={"token": "t"})
    provider.get_accounts = AsyncMock(return_value=[
        AccountData(external_id="acc-1", name="Connected", type=account.type, balance=Decimal("0"), currency="BRL")
    ])
    provider.get_transactions = AsyncMock(return_value=charges)
    provider.get_bills = AsyncMock(return_value=list(bills))
    assert account.connection_id is not None
    with patch("app.services.connection_service.get_provider", return_value=provider):
        await sync_connection(session, account.connection_id, account.workspace_id, account.user_id)
    await session.refresh(account)


async def _tell(session: AsyncSession, account: Account, category: Category, amount: str, **extra):
    values: dict[str, Any] = {"description": "Corner shop", "amount": Decimal(amount), "is_new": True}
    return await told_purchase_service.tell(
        session, account.workspace_id, account.user_id, account_id=account.id, category_id=category.id,
        **{**values, **extra},
    )


async def _rows(session: AsyncSession, account: Account) -> list[Transaction]:
    found = await session.execute(
        select(Transaction)
        .where(Transaction.account_id == account.id, Transaction.source != "opening_balance")
        .order_by(Transaction.date, Transaction.installment_number, Transaction.created_at)
        .execution_options(populate_existing=True)
    )
    return list(found.scalars())


async def test_counts_in_the_month_before_the_bank_knows(
    session: AsyncSession, test_user: User, test_workspace: Workspace, card: Account, groceries: Category
):
    await admin_service.set_app_setting(session, "credit_card_accounting_mode", "accrual")
    await _tell(session, card, groceries, "100", installments=3)

    rows = await _rows(session, card)
    assert [row.amount for row in rows] == [Decimal("33.34"), Decimal("33.33"), Decimal("33.33")]
    assert {row.installment_total_amount for row in rows} == {Decimal("100")}
    spent = [
        (await month_leftover_service.month_leftover(session, test_workspace.id, test_user.id, row.effective_date)).expenses
        for row in rows
    ]
    assert spent == [row.amount for row in rows]


async def test_the_banks_charge_joins_it_whatever_its_text_says(session: AsyncSession, card: Account, groceries: Category):
    await _tell(session, card, groceries, "87.40")
    charge = _charge("87.40", app_today() - timedelta(days=1))

    await _sync(session, card, [charge])
    await _sync(session, card, [charge])

    [row] = await _rows(session, card)
    assert (row.description, row.original_description) == ("Corner shop", WALLET)
    assert (row.category_id, row.external_id, row.source) == (groceries.id, charge.external_id, "sync")
    assert row.date == charge.date
    assert await told_purchase_service.waiting(session, card.workspace_id) == []


async def test_an_ordinary_manual_entry_still_needs_the_text(session: AsyncSession, card: Account, groceries: Category):
    session.add(Transaction(
        user_id=card.user_id, workspace_id=card.workspace_id, account_id=card.id, category_id=groceries.id,
        description="Corner shop", amount=Decimal("87.40"), currency="BRL", date=app_today(),
        effective_date=app_today(), type="debit", source="manual", status="posted",
    ))
    await session.commit()

    await _sync(session, card, [_charge("87.40")])

    assert len(await _rows(session, card)) == 2


@pytest.mark.parametrize("charge", [
    _charge("87.40", app_today() - timedelta(days=4)),
    _charge("87.40", type="credit"),
    _charge("87.39"),
    _charge("29.14", installment_number=1, total_installments=3),
])
async def test_another_charge_does_not_join_it(session: AsyncSession, card: Account, groceries: Category, charge):
    await _tell(session, card, groceries, "87.40")

    await _sync(session, card, [charge])

    assert len(await _rows(session, card)) == 2
    assert len(await told_purchase_service.waiting(session, card.workspace_id)) == 1


async def test_two_alike_take_one_charge_each(
    session: AsyncSession, test_user: User, test_workspace: Workspace, card: Account, groceries: Category
):
    snack = await _category(session, test_user, test_workspace, "Snack")
    await _tell(session, card, groceries, "20")
    await _tell(session, card, snack, "20", description="Bakery")

    await _sync(session, card, [_charge("20", description="BAKERY 123"), _charge("20")])

    rows = await _rows(session, card)
    assert {(row.original_description, row.category_id) for row in rows} == {
        ("BAKERY 123", snack.id), (WALLET, groceries.id)
    }


async def test_each_installment_joins_its_own(session: AsyncSession, card: Account, groceries: Category):
    await _tell(session, card, groceries, "100", installments=3)

    await _sync(session, card, _parcels(["33.33", "33.33", "33.34"]))

    rows = await _rows(session, card)
    assert [(row.installment_number, row.amount, row.source) for row in rows] == [
        (1, Decimal("33.33"), "sync"), (2, Decimal("33.33"), "sync"), (3, Decimal("33.34"), "sync")
    ]
    assert {row.category_id for row in rows} == {groceries.id}


async def test_installments_the_bank_dates_one_by_one_join_too(session: AsyncSession, card: Account, groceries: Category):
    await _tell(session, card, groceries, "100", installments=2)
    charges = _parcels(["50", "50"])
    for charge in charges:
        charge.installment_purchase_date = None

    await _sync(session, card, charges)

    assert [row.source for row in await _rows(session, card)] == ["sync", "sync"]


async def test_a_fee_the_card_added_is_taken_from_the_bank(session: AsyncSession, card: Account, groceries: Category):
    await _tell(session, card, groceries, "100")
    await _tell(session, card, groceries, "200", installments=2)

    await _sync(session, card, [_charge("105"), *_parcels(["113.70", "113.70"], installment_total_amount=Decimal("227.40"))])

    rows = await _rows(session, card)
    assert sorted(row.amount for row in rows) == [Decimal("105"), Decimal("113.70"), Decimal("113.70")]
    assert {row.amount_primary for row in rows if row.total_installments} == {Decimal("113.70")}
    assert {row.installment_total_amount for row in rows if row.total_installments} == {Decimal("227.40")}


@pytest.mark.parametrize("amount", ["99.90", "111"])
async def test_a_difference_no_fee_explains_is_another_purchase(
    session: AsyncSession, card: Account, groceries: Category, amount: str
):
    await _tell(session, card, groceries, "100")

    await _sync(session, card, [_charge(amount)])

    assert len(await _rows(session, card)) == 2


async def test_off_a_card_there_is_no_fee(
    session: AsyncSession, test_user: User, test_workspace: Workspace, groceries: Category
):
    checking = await _connected(session, test_user, test_workspace, "checking")
    await _tell(session, checking, groceries, "100")

    await _sync(session, checking, [_charge("105")])

    assert len(await _rows(session, checking)) == 2


async def test_the_exact_charge_wins_over_one_with_a_fee(session: AsyncSession, card: Account, groceries: Category):
    await _tell(session, card, groceries, "100")

    await _sync(session, card, [_charge("104", description="Other"), _charge("100")])

    rows = await _rows(session, card)
    assert {(row.amount, row.category_id) for row in rows} == {(Decimal("104"), None), (Decimal("100"), groceries.id)}


async def test_a_charge_already_there_does_not_hold_the_fee_match(
    session: AsyncSession, card: Account, groceries: Category
):
    old = _charge("100", description="Other")
    await _sync(session, card, [old])
    await _tell(session, card, groceries, "100")

    await _sync(session, card, [old, _charge("105")])

    rows = await _rows(session, card)
    assert sorted((row.amount, row.description) for row in rows) == [
        (Decimal("100"), "Other"), (Decimal("105"), "Corner shop")
    ]


async def test_rules_leave_what_the_person_said(
    session: AsyncSession, test_user: User, test_workspace: Workspace, card: Account, groceries: Category
):
    asking = await _category(session, test_user, test_workspace, "To identify")
    await purchase_question_service.choose(session, test_workspace.id, asking.id)
    await create_rule(session, test_workspace.id, test_user.id, RuleCreate(
        name="Wallet", conditions=[RuleCondition(field="description", op="contains", value="Wallet")],
        actions=[RuleAction(op="set_category", value=str(asking.id)), RuleAction(op="set_description", value="Wallet")],
    ))
    await _tell(session, card, groceries, "87.40")
    held = _charge("87.40", status="pending")

    await _sync(session, card, [held])
    held.status = "posted"
    await _sync(session, card, [held])

    [row] = await _rows(session, card)
    assert (row.status, row.category_id, row.description) == ("posted", groceries.id, "Corner shop")
    assert await purchase_question_service.waiting(session, test_workspace.id) == []


async def test_a_charge_already_there_is_shown_before_anything_is_stored(
    session: AsyncSession, card: Account, groceries: Category
):
    await _sync(session, card, [_charge("105"), _charge("300"), _charge("100", app_today() - timedelta(days=9))])

    told = await _tell(session, card, groceries, "100", is_new=False)

    assert [row.amount for row in told.already_there] == [Decimal("105")]
    assert told.rows == []
    assert len(await _rows(session, card)) == 3


async def test_the_charge_picked_takes_what_the_person_said(session: AsyncSession, card: Account, groceries: Category):
    await _sync(session, card, _parcels(["35", "35", "35"]))
    asked = await _tell(session, card, groceries, "100", installments=3, is_new=False)
    [charge] = asked.already_there

    await _tell(session, card, groceries, "100", installments=3, is_new=False, transaction_id=charge.id)

    rows = await _rows(session, card)
    assert [(row.description, row.category_id, row.amount) for row in rows] == [
        ("Corner shop", groceries.id, Decimal("35"))
    ] * 3
    assert (await _tell(session, card, groceries, "100", installments=3, is_new=False)).already_there == []


async def test_only_a_charge_that_was_shown_can_be_picked(session: AsyncSession, card: Account, groceries: Category):
    await _sync(session, card, [_charge("300")])
    [row] = await _rows(session, card)

    with pytest.raises(told_purchase_service.NotFoundError):
        await _tell(session, card, groceries, "100", is_new=False, transaction_id=row.id)


async def test_waits_only_where_a_bank_will_bring_it(
    session: AsyncSession, card: Account, groceries: Category
):
    cash = Account(
        user_id=card.user_id, workspace_id=card.workspace_id, name="Cash", type="wallet", balance=Decimal("0"),
        currency="BRL",
    )
    session.add(cash)
    await session.commit()
    await _tell(session, cash, groceries, "10")
    await _tell(session, card, groceries, "100", installments=3)

    [[purchase, *_]] = await told_purchase_service.waiting(session, card.workspace_id)

    assert (purchase.account_id, purchase.installment_number, purchase.installment_total_amount) == (
        card.id, 1, Decimal("100")
    )


def _body(account: Account, category: Category, **extra) -> dict:
    return {
        "amount": "87.40", "account_id": str(account.id), "category_id": str(category.id),
        "description": "Corner shop", **extra,
    }


async def test_told_and_listed_over_the_api(client: AsyncClient, auth_headers, card: Account, groceries: Category):
    told = await client.post(URL, json=_body(card, groceries), headers=auth_headers)
    listed = await client.get(URL, headers=auth_headers)

    assert told.status_code == 200
    assert (told.json()["recorded"], told.json()["already_there"]) == (True, [])
    [item] = listed.json()
    assert (item["description"], item["amount"], item["installments"]) == ("Corner shop", "87.40", 1)


@pytest.mark.parametrize("wrong", [
    {"amount": "0"}, {"amount": "0.01", "installments": 2}, {"installments": 0}, {"description": "  "},
    {"date": (app_today() + timedelta(days=1)).isoformat()},
])
async def test_refuses_what_is_not_a_purchase(client: AsyncClient, auth_headers, card: Account, groceries: Category, wrong):
    refused = await client.post(URL, json=_body(card, groceries, **wrong), headers=auth_headers)

    assert refused.status_code == 422


@pytest.mark.parametrize("field", ["account_id", "category_id", "transaction_id"])
async def test_refuses_what_is_not_in_the_workspace(
    client: AsyncClient, auth_headers, card: Account, groceries: Category, field: str
):
    refused = await client.post(URL, json=_body(card, groceries, **{field: str(uuid.uuid4())}), headers=auth_headers)

    assert refused.status_code == 404


async def test_a_viewer_cannot_tell(client: AsyncClient, viewer_auth_headers, card: Account, groceries: Category):
    refused = await client.post(URL, json=_body(card, groceries), headers=viewer_auth_headers)

    assert refused.status_code == 403


async def test_takes_the_bill_the_bank_names(session: AsyncSession, card: Account, groceries: Category):
    due = app_today() + timedelta(days=75)
    await _tell(session, card, groceries, "87.40")

    await _sync(session, card, [_charge("87.40", bill_external_id="bill-1")], [BillData("bill-1", due, Decimal("0"))])

    [row] = await _rows(session, card)
    assert row.effective_date == due


async def test_an_ignored_one_takes_no_charge(session: AsyncSession, card: Account, groceries: Category):
    told = await _tell(session, card, groceries, "100")
    told.rows[0].is_ignored = True
    await session.commit()

    await _sync(session, card, [_charge("100"), _charge("105")])

    assert sorted(row.amount for row in await _rows(session, card) if row.external_id) == [100, 105]


async def test_a_bill_paid_by_the_charge_goes_first(session: AsyncSession, card: Account, groceries: Category):
    bill = RecurringTransaction(
        user_id=card.user_id, workspace_id=card.workspace_id, account_id=card.id, description="Streaming",
        amount=Decimal("55"), currency="BRL", type="debit", frequency="monthly",
        start_date=app_today(), next_occurrence=app_today() + timedelta(days=30),
    )
    session.add(bill)
    await session.flush()
    session.add(Transaction(
        user_id=card.user_id, workspace_id=card.workspace_id, account_id=card.id, description="Streaming",
        amount=Decimal("55"), currency="BRL", type="debit", source="recurring", status="pending",
        date=app_today(), effective_date=app_today(), recurring_transaction_id=bill.id,
    ))
    await session.commit()
    await _tell(session, card, groceries, "50")
    streaming = _charge("55", description="STREAMING")

    await _sync(session, card, [streaming])
    await _sync(session, card, [streaming, _charge("50")])

    assert sorted((row.description, row.amount) for row in await _rows(session, card)) == [
        ("Corner shop", 50), ("Streaming", 55),
    ]


async def test_a_bill_not_generated_yet_goes_first(session: AsyncSession, card: Account, groceries: Category):
    bill = RecurringTransaction(
        user_id=card.user_id, workspace_id=card.workspace_id, account_id=card.id, description="Streaming",
        amount=Decimal("55"), currency="BRL", type="debit", frequency="monthly",
        start_date=app_today(), next_occurrence=app_today(),
    )
    session.add(bill)
    await session.commit()
    await _tell(session, card, groceries, "50")

    await _sync(session, card, [_charge("55", description="STREAMING")])

    [streaming] = [row for row in await _rows(session, card) if row.external_id]
    assert (streaming.amount, streaming.recurring_transaction_id) == (55, bill.id)


async def test_a_hold_that_settles_under_another_id_goes_first(
    session: AsyncSession, card: Account, groceries: Category
):
    await _sync(session, card, [_charge("12", description="COFFEE HOUSE", status="pending")])
    await _tell(session, card, groceries, "12")
    settled = _charge("12", description="COFFEE HOUSE")

    await _sync(session, card, [settled])
    await _sync(session, card, [settled, _charge("12", description="BAKERY CENTRAL")])

    rows = await _rows(session, card)
    assert sorted((row.description, row.original_description) for row in rows) == [
        ("COFFEE HOUSE", "COFFEE HOUSE"), ("Corner shop", "BAKERY CENTRAL"),
    ]


@pytest.mark.parametrize("late", [0, 20], ids=["a month on", "weeks off"])
async def test_installments_the_bank_dates_as_their_own_purchase_join_too(
    session: AsyncSession, card: Account, groceries: Category, late: int
):
    """Some banks send a billed installment with its own day as the purchase day."""
    await _tell(session, card, groceries, "100", installments=2)
    bought = app_today()
    day = bought + timedelta(days=30 + late)
    first, second = (
        _charge("50", on, description=f"STORE {number}/2", installment_number=number, total_installments=2,
                installment_purchase_date=on)
        for number, on in ((1, bought), (2, day))
    )

    await _sync(session, card, [first])
    await _sync(session, card, [first, second])

    rows = await _rows(session, card)
    assert [(row.external_id, row.date, row.description) for row in rows] == [
        (first.external_id, bought, "Corner shop"), (second.external_id, day, "Corner shop"),
    ]


@pytest.mark.parametrize("fee_first", [True, False])
async def test_an_exact_charge_holds_one_purchase_not_every_one_alike(
    session: AsyncSession, card: Account, groceries: Category, fee_first: bool
):
    await _tell(session, card, groceries, "100")
    await _tell(session, card, groceries, "100", description="Paid by wallet")
    charges = [_charge("105"), _charge("100")]

    await _sync(session, card, charges if fee_first else charges[::-1])

    rows = await _rows(session, card)
    assert sorted(row.amount for row in rows) == [100, 105]
    assert {row.source for row in rows} == {"sync"}


async def test_a_charge_in_another_currency_joins_by_what_the_account_paid(
    session: AsyncSession, card: Account, groceries: Category
):
    await _tell(session, card, groceries, "55")

    await _sync(session, card, [_charge("10", currency="USD", amount_in_account_currency=Decimal("55"))])

    [row] = await _rows(session, card)
    assert (row.description, row.amount, row.currency, row.amount_account) == ("Corner shop", 10, "USD", 55)


async def test_a_charge_in_another_currency_is_shown_when_it_came_first(
    session: AsyncSession, card: Account, groceries: Category
):
    await _sync(session, card, [_charge("10", currency="USD", amount_in_account_currency=Decimal("55"))])

    assert (await _tell(session, card, groceries, "10", is_new=False)).already_there == []
    [there] = (await _tell(session, card, groceries, "55", is_new=False)).already_there
    assert there.currency == "USD"


async def _waiting(client: AsyncClient, headers: dict[str, str]) -> list[dict[str, Any]]:
    return (await client.get(URL, headers=headers)).json()


async def test_deleting_what_waits_keeps_the_installments_that_joined(
    session: AsyncSession, client: AsyncClient, auth_headers, card: Account, groceries: Category
):
    await _tell(session, card, groceries, "300", installments=3)
    await _sync(session, card, _parcels(["130", "100", "100"]))

    [left] = await _waiting(client, auth_headers)
    assert (Decimal(left["amount"]), left["installments"], len(left["transaction_ids"])) == (100, 1, 1)
    await client.post(
        "/api/transactions/bulk-delete", json={"transaction_ids": left["transaction_ids"]}, headers=auth_headers
    )

    assert [row.amount for row in await _rows(session, card)] == [130, 100, 100]
    assert await _waiting(client, auth_headers) == []


async def test_a_later_installment_waits_in_sight_once_its_day_came(
    session: AsyncSession, client: AsyncClient, auth_headers, card: Account, groceries: Category
):
    bought = app_today() - timedelta(days=40)
    await _tell(session, card, groceries, "300", installments=3, on=bought)
    first, *_ = _parcels(["100", "100", "100"], bought)
    await _sync(session, card, [first])

    [left] = await _waiting(client, auth_headers)
    assert (Decimal(left["amount"]), left["installments"]) == (200, 2)


async def test_installments_still_ahead_are_not_listed_after_the_first_joined(
    session: AsyncSession, client: AsyncClient, auth_headers, card: Account, groceries: Category
):
    await _tell(session, card, groceries, "300", installments=3)
    await _sync(session, card, _parcels(["100", "100", "100"])[:1])

    assert await _waiting(client, auth_headers) == []


@pytest.mark.parametrize("taken_by", ["bill", "entry", "hold"])
async def test_a_charge_with_a_fee_joins_when_the_exact_one_is_something_else(
    session: AsyncSession, card: Account, groceries: Category, taken_by: str
):
    known = {
        "user_id": card.user_id, "workspace_id": card.workspace_id, "account_id": card.id,
        "description": "Streaming", "amount": Decimal("50"), "currency": "BRL", "type": "debit",
    }
    if taken_by == "bill":
        session.add(RecurringTransaction(
            **known, frequency="monthly", start_date=app_today(), next_occurrence=app_today()
        ))
        await session.commit()
    elif taken_by == "entry":
        session.add(Transaction(**known, date=app_today(), effective_date=app_today(), source="manual", status="posted"))
        await session.commit()
    else:
        await _sync(session, card, [_charge("50", description="STREAMING", status="pending")])
    await _tell(session, card, groceries, "50")

    await _sync(session, card, [_charge("52"), _charge("50", description="STREAMING")])

    assert sorted(row.amount for row in await _rows(session, card)) == [50, 52]


@pytest.mark.parametrize("newest_first", [True, False])
async def test_installments_join_in_whatever_order_the_bank_lists_them(
    session: AsyncSession, card: Account, groceries: Category, newest_first: bool
):
    await _tell(session, card, groceries, "100", installments=2)
    charges = [
        _charge("50", on, description=f"STORE {number}/2", installment_number=number, total_installments=2,
                installment_purchase_date=on)
        for number, on in ((1, app_today()), (2, app_today() + timedelta(days=50)))
    ]

    await _sync(session, card, charges[::-1] if newest_first else charges)

    assert [row.external_id for row in await _rows(session, card)] == [charge.external_id for charge in charges]


async def test_the_joined_purchase_keeps_who_the_bank_says_was_paid(
    session: AsyncSession, card: Account, groceries: Category
):
    await _tell(session, card, groceries, "100")

    await _sync(session, card, [_charge("100", payee="Someone Shop")])

    [row] = await _rows(session, card)
    [payee] = (await session.execute(select(Payee))).scalars()
    assert row.payee_id == payee.id


async def test_picking_a_charge_leaves_its_refund_alone(session: AsyncSession, card: Account, groceries: Category):
    first, second = _parcels(["50", "50"])
    refund = _parcels(["50", "50"], type="credit", description="REFUND")[1]
    await _sync(session, card, [first, refund])
    [charge] = (await _tell(session, card, groceries, "100", installments=2, is_new=False)).already_there

    await _tell(session, card, groceries, "100", installments=2, transaction_id=charge.id)

    assert [row.description for row in await _rows(session, card)] == ["Corner shop", "REFUND"]


async def _beside(session: AsyncSession, first: Account, kind: str) -> Account:
    """Another account of the same connection."""
    account = Account(
        user_id=first.user_id, workspace_id=first.workspace_id, connection_id=first.connection_id, name="Other",
        type=kind, external_id="acc-2", balance=Decimal("0"), currency="BRL",
    )
    session.add(account)
    await session.commit()
    return account


async def _sync_both(session: AsyncSession, first: Account, second: Account, feeds: dict[str, list[TransactionData]]):
    provider = AsyncMock()
    provider.refresh_credentials = AsyncMock(return_value={"token": "t"})
    provider.get_accounts = AsyncMock(return_value=[
        AccountData(external_id=external_id, name=external_id, type=account.type, balance=Decimal("0"), currency="BRL")
        for external_id, account in (("acc-1", first), ("acc-2", second))
    ])
    provider.get_transactions = AsyncMock(side_effect=lambda _, external_id, *args, **kwargs: feeds.get(external_id, []))
    provider.get_bills = AsyncMock(return_value=[])
    assert first.connection_id is not None
    with patch("app.services.connection_service.get_provider", return_value=provider):
        await sync_connection(session, first.connection_id, first.workspace_id, first.user_id)
    await session.refresh(first)
    await session.refresh(second)


async def test_the_copy_a_debit_card_leaves_on_the_account_is_still_set_aside(
    session: AsyncSession, test_user: User, test_workspace: Workspace, groceries: Category
):
    checking = await _connected(session, test_user, test_workspace, "checking")
    debit_card = await _beside(session, checking, "credit_card")
    await _tell(session, debit_card, groceries, "40")

    def feed() -> list[TransactionData]:
        return [
            _charge(amount, description=f"CARTE {store}")
            for amount, store in (("40", "PADARIA CENTRAL"), ("7", "FARMACIA SOL"), ("9", "LIVRARIA LUA"))
        ]

    await _sync_both(session, checking, debit_card, {"acc-1": feed(), "acc-2": feed()})

    counted = [row for account in (checking, debit_card) for row in await _rows(session, account) if not row.is_ignored]
    assert sorted(row.amount for row in counted) == [7, 9, 40]


async def test_money_received_elsewhere_does_not_turn_it_into_a_transfer(
    session: AsyncSession, client: AsyncClient, auth_headers, test_user: User, test_workspace: Workspace,
    groceries: Category,
):
    checking = await _connected(session, test_user, test_workspace, "checking")
    other = await _beside(session, checking, "checking")
    await _tell(session, checking, groceries, "100")
    received = _charge("100", description="RECEIVED FROM SOMEONE", type="credit")

    await _sync_both(session, checking, other, {"acc-2": [received]})

    [told] = await _rows(session, checking)
    assert told.transfer_pair_id is None
    [left] = await _waiting(client, auth_headers)
    await client.post(
        "/api/transactions/bulk-delete", json={"transaction_ids": left["transaction_ids"]}, headers=auth_headers
    )
    assert [row.external_id for row in await _rows(session, other)] == [received.external_id]


async def test_one_the_person_made_a_transfer_waits_for_nothing(
    session: AsyncSession, client: AsyncClient, auth_headers, card: Account, groceries: Category
):
    told = await _tell(session, card, groceries, "100")
    told.rows[0].transfer_pair_id = uuid.uuid4()
    await session.commit()

    assert await _waiting(client, auth_headers) == []


async def test_another_purchase_through_the_same_wallet_is_not_the_next_installment(
    session: AsyncSession, card: Account, groceries: Category
):
    await _tell(session, card, groceries, "300", installments=3)

    def part(number: int, amount: str, days: int) -> TransactionData:
        return _charge(
            amount, app_today() + timedelta(days=days), description=f"{WALLET} {number}/3",
            installment_number=number, total_installments=3,
        )

    first, another, second = part(1, "110", 0), part(2, "120", 20), part(2, "110", 50)
    await _sync(session, card, [first])
    await _sync(session, card, [first, another])
    await _sync(session, card, [first, another, second])

    names = {row.external_id: row.description for row in await _rows(session, card) if row.external_id}
    assert names == {
        first.external_id: "Corner shop", another.external_id: another.description, second.external_id: "Corner shop",
    }
