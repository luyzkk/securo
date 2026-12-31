"""Each card's bills, to check against what the bank shows (ADR 9009)."""
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Optional

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.account import Account
from app.models.bank_connection import BankConnection
from app.models.category import Category
from app.models.credit_card_bill import CreditCardBill
from app.models.transaction import Transaction
from app.models.user import User
from app.models.workspace import Workspace
from app.services import card_bills_service

pytestmark = pytest.mark.asyncio

URL = "/api/card-bills"
TODAY = date(2031, 12, 31)


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr(card_bills_service, "app_today", lambda: TODAY)


async def _card(
    session: AsyncSession, user: User, workspace: Workspace, close: Optional[int] = 26, due: Optional[int] = 2,
    **changes,
) -> Account:
    card = Account(**{
        "user_id": user.id, "workspace_id": workspace.id, "name": "Card", "type": "credit_card",
        "balance": Decimal("0"), "currency": user.primary_currency, "statement_close_day": close,
        "payment_due_day": due, **changes,
    })
    session.add(card)
    await session.commit()
    return card


async def _row(session: AsyncSession, card: Account, amount: str, bill: date, **changes) -> Transaction:
    """A row of the card, already placed on the bill due on `bill`."""
    row = Transaction(**{
        "user_id": card.user_id, "workspace_id": card.workspace_id, "account_id": card.id, "description": "Shop",
        "amount": Decimal(amount), "currency": card.currency, "date": date(2031, 12, 20), "effective_date": bill,
        "type": "debit", "source": "manual", **changes,
    })
    session.add(row)
    await session.commit()
    return row


async def _category(session: AsyncSession, card: Account, name: str, **flags) -> Category:
    category = Category(user_id=card.user_id, workspace_id=card.workspace_id, name=name, **flags)
    session.add(category)
    await session.commit()
    return category


async def _only_card(session: AsyncSession, workspace: Workspace) -> card_bills_service.CardBills:
    [found] = await card_bills_service.card_bills(session, workspace.id)
    return found


async def test_lists_the_bill_to_pay_next_and_the_two_after_it(
    session: AsyncSession, test_user: User, test_workspace: Workspace
):
    card = await _card(session, test_user, test_workspace, close=26, due=2)
    await _row(session, card, "100.10", date(2032, 1, 2))
    await _row(session, card, "50", date(2032, 1, 2))
    await _row(session, card, "30", date(2032, 2, 2))
    await _row(session, card, "999", date(2031, 12, 2))  # Already due: not listed.
    await _row(session, card, "999", date(2032, 4, 2))  # Further than the three.

    found = await _only_card(session, test_workspace)

    assert (found.account_id, found.name, found.currency, found.has_cycle) == (
        card.id, "Card", test_user.primary_currency, True,
    )
    assert [(bill.due, bill.closes, bill.state, bill.total, bill.bank_total) for bill in found.bills] == [
        (date(2032, 1, 2), date(2031, 12, 26), "closed", Decimal("150.10"), None),
        (date(2032, 2, 2), date(2032, 1, 26), "open", Decimal("30.00"), None),
        (date(2032, 3, 2), date(2032, 2, 26), "upcoming", Decimal("0.00"), None),
    ]


async def test_the_bill_still_taking_purchases_is_the_open_one(
    session: AsyncSession, test_user: User, test_workspace: Workspace
):
    await _card(session, test_user, test_workspace, close=3, due=10)

    found = await _only_card(session, test_workspace)

    assert [(bill.due, bill.closes, bill.state) for bill in found.bills] == [
        (date(2032, 1, 10), date(2032, 1, 3), "open"),
        (date(2032, 2, 10), date(2032, 2, 3), "upcoming"),
        (date(2032, 3, 10), date(2032, 3, 3), "upcoming"),
    ]


async def test_a_bill_due_today_is_still_listed(session: AsyncSession, test_user: User, test_workspace: Workspace):
    await _card(session, test_user, test_workspace, close=24, due=31)

    found = await _only_card(session, test_workspace)

    assert found.bills[0].due == TODAY and found.bills[0].state == "closed"


@pytest.mark.parametrize("today", [date(2031, 12, 31), date(2032, 1, 2)])
async def test_a_bill_the_bank_moved_into_the_next_month_stays_its_own_bill(
    session: AsyncSession, test_user: User, test_workspace: Workspace, monkeypatch, today,
):
    """Due on the 31st, a holiday: the bank publishes December's bill due on January 4."""
    monkeypatch.setattr(card_bills_service, "app_today", lambda: today)
    card = await _card(session, test_user, test_workspace, close=24, due=31)
    session.add(CreditCardBill(
        user_id=test_user.id, workspace_id=test_workspace.id, account_id=card.id, external_id="bill-1",
        due_date=date(2032, 1, 4), total_amount=Decimal("500.00"), currency=card.currency,
    ))
    await _row(session, card, "450", date(2032, 1, 4))  # Linked by the sync: dated on the bank's due date.
    await _row(session, card, "50", date(2031, 12, 31))  # Told by hand: dated on the card's own due day.
    await _row(session, card, "200", date(2032, 1, 31))
    await _row(session, card, "999", date(2031, 11, 30))  # The bill before: paid and gone.

    found = await _only_card(session, test_workspace)

    assert [(bill.due, bill.closes, bill.state, bill.total, bill.bank_total) for bill in found.bills] == [
        (date(2032, 1, 4), date(2031, 12, 24), "closed", Decimal("500.00"), Decimal("500.00")),
        (date(2032, 1, 31), date(2032, 1, 24), "open", Decimal("200.00"), None),
        (date(2032, 2, 29), date(2032, 2, 24), "upcoming", Decimal("0.00"), None),
    ]


async def test_a_bill_the_bank_published_a_few_days_early_keeps_what_is_dated_on_the_cards_day(
    session: AsyncSession, test_user: User, test_workspace: Workspace,
):
    card = await _card(session, test_user, test_workspace, close=26, due=2)
    session.add(CreditCardBill(
        user_id=test_user.id, workspace_id=test_workspace.id, account_id=card.id, external_id="bill-1",
        due_date=date(2031, 12, 31), total_amount=Decimal("90.00"), currency=card.currency,
    ))
    await _row(session, card, "60", date(2031, 12, 31))
    await _row(session, card, "30", date(2032, 1, 2))

    found = await _only_card(session, test_workspace)

    assert [(bill.due, bill.state, bill.total, bill.bank_total) for bill in found.bills][:2] == [
        (date(2031, 12, 31), "closed", Decimal("90.00"), Decimal("90.00")),
        (date(2032, 2, 2), "open", Decimal("0.00"), None),
    ]


async def test_a_bill_the_bank_published_before_it_closes_is_still_the_open_one(
    session: AsyncSession, test_user: User, test_workspace: Workspace,
):
    card = await _card(session, test_user, test_workspace, close=3, due=10)
    session.add(CreditCardBill(
        user_id=test_user.id, workspace_id=test_workspace.id, account_id=card.id, external_id="bill-1",
        due_date=date(2032, 1, 10), total_amount=Decimal("40.00"), currency=card.currency,
        raw_data={"billClosingDate": "2032-01-05T03:00:00.000Z"},
    ))
    await session.commit()

    found = await _only_card(session, test_workspace)

    assert [(bill.due, bill.closes, bill.state, bill.bank_total) for bill in found.bills] == [
        (date(2032, 1, 10), date(2032, 1, 5), "open", Decimal("40.00")),
        (date(2032, 2, 10), date(2032, 2, 3), "upcoming", None),
        (date(2032, 3, 10), date(2032, 3, 3), "upcoming", None),
    ]


async def test_counts_what_the_bank_bills(session: AsyncSession, test_user: User, test_workspace: Workspace):
    card = await _card(session, test_user, test_workspace)
    bill = date(2032, 1, 2)
    moved = await _category(session, card, "Moved", treat_as_transfer=True)
    hidden = await _category(session, card, "Hidden", is_ignored=True)
    await _row(session, card, "200", bill)
    await _row(session, card, "40", bill, type="credit", description="Refund")  # Comes off the bill.
    await _row(session, card, "500", bill, type="credit", category_id=moved.id)  # A payment into the card.
    await _row(session, card, "70", bill, category_id=moved.id)  # Still owed, whatever it was filed as.
    await _row(session, card, "11", bill, is_ignored=True)
    await _row(session, card, "13", bill, category_id=hidden.id)

    found = await _only_card(session, test_workspace)

    assert found.bills[0].total == Decimal("230.00")


async def test_a_purchase_moved_to_another_bill_by_hand_counts_there(
    session: AsyncSession, test_user: User, test_workspace: Workspace
):
    card = await _card(session, test_user, test_workspace)
    await _row(session, card, "80", date(2032, 1, 2), effective_bill_date=date(2032, 2, 2))

    found = await _only_card(session, test_workspace)

    assert [bill.total for bill in found.bills] == [Decimal("0.00"), Decimal("80.00"), Decimal("0.00")]


async def test_shows_what_the_bank_says_the_bill_is_once_it_published_it(
    session: AsyncSession, test_user: User, test_workspace: Workspace
):
    card = await _card(session, test_user, test_workspace)
    # The 2nd is not a working day: the bank moved the due date.
    session.add(CreditCardBill(
        user_id=test_user.id, workspace_id=test_workspace.id, account_id=card.id, external_id="bill-1",
        due_date=date(2032, 1, 5), total_amount=Decimal("151.00"), currency=card.currency,
    ))
    await _row(session, card, "150", date(2032, 1, 5))

    found = await _only_card(session, test_workspace)

    first, second, _ = found.bills
    assert (first.due, first.state, first.total, first.bank_total) == (
        date(2032, 1, 5), "closed", Decimal("150.00"), Decimal("151.00"),
    )
    assert (second.due, second.bank_total) == (date(2032, 2, 2), None)


async def test_says_which_is_the_newest_purchase_it_has_of_the_card(
    session: AsyncSession, test_user: User, test_workspace: Workspace
):
    card = await _card(session, test_user, test_workspace, name="Used")
    await _card(session, test_user, test_workspace, name="Unused")
    await _row(session, card, "10", date(2032, 1, 2), date=date(2031, 12, 20), source="sync")
    await _row(session, card, "10", date(2032, 2, 2), date=date(2031, 12, 27), source="csv")
    # Told or typed by the person, or written by Securo: not what the bank sent.
    await _row(session, card, "10", date(2032, 2, 2), date=date(2031, 12, 28), source="manual")
    await _row(session, card, "10", date(2032, 2, 2), date=date(2031, 12, 29), source="recurring")
    await _row(session, card, "10", date(2032, 2, 2), date=date(2031, 12, 29), source="transfer")
    await _row(session, card, "10", date(2032, 3, 2), date=date(2032, 1, 29), source="sync")  # Dated ahead.
    # A later part of a purchase made months ago, sent then and dated on its own month.
    await _row(
        session, card, "10", date(2032, 2, 2), date=date(2031, 12, 30), source="sync",
        installment_number=3, total_installments=10,
    )
    # A charge Securo writes itself out of the bill the bank published.
    await _row(
        session, card, "10", date(2032, 1, 2), date=date(2031, 12, 30), source="sync",
        external_id="bill_charge:bill-1:charge-1",
    )
    await _row(session, card, "10", date(2032, 2, 2), date=date(2031, 12, 30), source="sync", is_ignored=True)
    await _row(session, card, "10", date(2032, 2, 2), date=date(2031, 12, 31), source="sync", type="credit")

    unused, used = await card_bills_service.card_bills(session, test_workspace.id)

    assert (used.newest_purchase, unused.newest_purchase) == (date(2031, 12, 27), None)


async def test_a_card_without_its_days_has_no_bills_to_list(
    session: AsyncSession, test_user: User, test_workspace: Workspace
):
    await _card(session, test_user, test_workspace, close=None, due=None)

    found = await _only_card(session, test_workspace)

    assert (found.has_cycle, found.bills) == (False, [])


async def test_lists_only_this_workspaces_open_cards_by_name(
    session: AsyncSession, test_user: User, test_workspace: Workspace, test_account: Account
):
    other = Workspace(name="Elsewhere", kind="personal", created_by_user_id=test_user.id)
    session.add(other)
    await session.commit()
    await _card(session, test_user, other, name="Elsewhere card")
    await _card(session, test_user, test_workspace, name="Old", is_closed=True)
    await _card(session, test_user, test_workspace, name="Zeta", display_name="Beta")
    await _card(session, test_user, test_workspace, name="Alpha")

    found = await card_bills_service.card_bills(session, test_workspace.id)

    assert [card.name for card in found] == ["Alpha", "Beta"]


async def test_says_when_the_bank_was_last_read(session: AsyncSession, test_user: User, test_workspace: Workspace):
    read_at = datetime(2031, 12, 30, 22, 15, tzinfo=timezone.utc)
    connection = BankConnection(
        user_id=test_user.id, workspace_id=test_workspace.id, provider="test", external_id="conn-1",
        institution_name="Bank", status="error", last_sync_at=read_at,
    )
    session.add(connection)
    await session.commit()
    await _card(session, test_user, test_workspace, name="Linked", connection_id=connection.id)
    await _card(session, test_user, test_workspace, name="Manual")

    linked, manual = await card_bills_service.card_bills(session, test_workspace.id)

    assert linked.synced_at is not None
    assert linked.synced_at.replace(tzinfo=timezone.utc) == read_at
    assert manual.synced_at is None


async def test_answers_over_the_api_to_someone_who_only_reads(
    client: AsyncClient, session: AsyncSession, viewer_auth_headers: dict, test_user: User, test_workspace: Workspace
):
    card = await _card(session, test_user, test_workspace)
    await _row(session, card, "100.10", date(2032, 1, 2))

    response = await client.get(URL, headers=viewer_auth_headers)

    assert response.status_code == 200
    [body] = response.json()
    assert (body["account_id"], body["name"], body["has_cycle"]) == (str(card.id), "Card", True)
    assert (body["newest_purchase"], body["synced_at"]) == (None, None)
    assert body["bills"][0] == {
        "due": "2032-01-02", "closes": "2031-12-26", "state": "closed", "total": "100.10", "bank_total": None,
    }


async def test_refuses_who_is_not_signed_in(client: AsyncClient):
    assert (await client.get(URL)).status_code == 401


async def test_a_card_from_elsewhere_is_not_in_the_answer(
    client: AsyncClient, session: AsyncSession, auth_headers: dict, test_user: User
):
    other = Workspace(name="Elsewhere", kind="personal", created_by_user_id=test_user.id)
    session.add(other)
    await session.commit()
    await _card(session, test_user, other)

    response = await client.get(URL, headers=auth_headers)

    assert response.status_code == 200 and response.json() == []
