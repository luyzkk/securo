"""Asking what a purchase was when the bank's text does not say (ADR 9002)."""
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.app_clock import app_today
from app.models.account import Account
from app.models.category import Category
from app.models.notification import Notification
from app.models.transaction import USER_EDITED_KEY, Transaction
from app.models.user import User
from app.models.workspace import Workspace
from app.services import notification_service, purchase_question_service

pytestmark = pytest.mark.asyncio

URL = "/api/purchase-questions"


@pytest_asyncio.fixture
async def asking(session: AsyncSession, test_user: User, test_workspace: Workspace) -> Category:
    return await _category(session, test_user, test_workspace, "Wallet, to identify")


@pytest_asyncio.fixture
async def groceries(session: AsyncSession, test_user: User, test_workspace: Workspace) -> Category:
    return await _category(session, test_user, test_workspace, "Groceries")


async def _category(session: AsyncSession, user: User, workspace: Workspace, name: str) -> Category:
    category = Category(user_id=user.id, workspace_id=workspace.id, name=name)
    session.add(category)
    await session.commit()
    return category


async def _purchase(
    session: AsyncSession, account: Account, category: Category, on: date | None = None, **extra
) -> Transaction:
    on = on or app_today()
    values = {
        "user_id": account.user_id, "workspace_id": category.workspace_id, "account_id": account.id,
        "category_id": category.id, "description": "Wallet*Someone", "amount": Decimal("33.34"),
        "currency": "BRL", "date": on, "effective_date": on, "type": "debit", "source": "sync",
        "status": "posted",
    }
    row = Transaction(**{**values, **extra})
    session.add(row)
    await session.commit()
    return row


async def _parcels(
    session: AsyncSession, account: Account, category: Category, amounts: list[str], on: date | None = None
) -> list[Transaction]:
    bought = on or app_today()
    return [
        await _purchase(
            session, account, category, bought + timedelta(days=30 * index), amount=Decimal(amount),
            description=f"Wallet*Someone {index + 1}/{len(amounts)}", installment_number=index + 1,
            total_installments=len(amounts), installment_purchase_date=bought, status="pending",
        )
        for index, amount in enumerate(amounts)
    ]


async def _told(session: AsyncSession, *, resolved: bool = False) -> list[Notification]:
    query = select(Notification).where(
        Notification.kind == "purchase_unidentified",
        Notification.resolved_at.is_not(None) if resolved else Notification.resolved_at.is_(None),
    )
    return list((await session.execute(query.execution_options(populate_existing=True))).scalars())


async def _ask(session: AsyncSession, category: Category, since: date | None = None) -> None:
    await purchase_question_service.choose(session, category.workspace_id, category.id, today=since)


async def test_asks_nothing_until_a_category_is_chosen(
    session: AsyncSession, client: AsyncClient, auth_headers, test_workspace, test_account, asking
):
    await _purchase(session, test_account, asking)

    body = (await client.get(URL, headers=auth_headers)).json()
    await notification_service.evaluate_workspace(session, test_workspace.id)

    assert body == {"category_id": None, "since": None, "items": []}
    assert await _told(session) == []


async def test_a_new_purchase_is_told_once_with_its_amount_and_day(
    session: AsyncSession, test_workspace, test_account, asking
):
    await _ask(session, asking)
    old = await _purchase(session, test_account, asking, app_today() - timedelta(days=1))
    new = await _purchase(session, test_account, asking)

    for _ in range(2):
        await notification_service.evaluate_workspace(session, test_workspace.id)

    [row] = await _told(session)
    assert row.dedup_key == f"purchase_unidentified:{new.id}" != f"purchase_unidentified:{old.id}"
    assert row.data == {
        "transaction_id": str(new.id), "name": "Wallet*Someone", "date": app_today().isoformat(),
        "amount": "33.34", "currency": "BRL", "installments": 1,
    }


@pytest.mark.parametrize(
    "extra",
    [
        {"type": "credit"},
        {"is_ignored": True},
        {"transfer_pair_id": uuid.uuid4()},
        {"has_category_lines": True},
        {"date": app_today() + timedelta(days=5)},
        {"installment_number": 2, "total_installments": 3},
        {
            "installment_number": 1, "total_installments": 3,
            "installment_purchase_date": app_today() - timedelta(days=9),
        },
    ],
    ids=["money in", "ignored", "transfer", "split by category", "dated ahead", "later installment", "bought before, billed now"],
)
async def test_leaves_out_what_is_not_a_new_purchase(
    session: AsyncSession, test_workspace, test_account, asking, extra
):
    await _ask(session, asking)
    await _purchase(session, test_account, asking, **extra)

    assert await purchase_question_service.waiting(session, test_workspace.id) == []


async def test_answering_files_the_purchase_and_ends_its_notice(
    session: AsyncSession, client: AsyncClient, auth_headers, test_workspace, test_account, asking, groceries
):
    await _ask(session, asking)
    purchase = await _purchase(session, test_account, asking, status="pending")
    other = await _purchase(session, test_account, asking, amount=Decimal("9.90"))
    await notification_service.evaluate_workspace(session, test_workspace.id)
    assert len(await _told(session)) == 2

    response = await client.post(
        f"{URL}/{purchase.id}/answer", json={"category_id": str(groceries.id)}, headers=auth_headers
    )

    assert (response.status_code, response.json()) == (200, {"changed": 1})
    await session.refresh(purchase)
    assert purchase.category_id == groceries.id
    # The bank dropping the pending row must not take the answer with it.
    assert (purchase.raw_data or {}).get(USER_EDITED_KEY) is True
    assert [row.data["transaction_id"] for row in await _told(session)] == [str(other.id)]
    assert [row.data["transaction_id"] for row in await _told(session, resolved=True)] == [str(purchase.id)]


async def test_a_purchase_in_installments_is_asked_once_and_answered_whole(
    session: AsyncSession, client: AsyncClient, auth_headers, test_workspace, test_account, asking, groceries
):
    await _ask(session, asking)
    mine = await _parcels(session, test_account, asking, ["33.34", "33.33", "33.33"])
    twin = await _parcels(session, test_account, asking, ["33.40", "33.39", "33.39"])
    shorter = await _parcels(session, test_account, asking, ["33.34", "33.33"])

    [asked] = [
        item for item in (await client.get(URL, headers=auth_headers)).json()["items"]
        if item["transaction_id"] == str(mine[0].id)
    ]
    assert (asked["amount"], asked["installments"]) == ("33.34", 3)

    response = await client.post(
        f"{URL}/{mine[0].id}/answer", json={"category_id": str(groceries.id)}, headers=auth_headers
    )

    assert response.json() == {"changed": 3}
    for rows, category in [(mine, groceries), (twin, asking), (shorter, asking)]:
        for row in rows:
            await session.refresh(row)
        assert {row.category_id for row in rows} == {category.id}


async def test_an_installment_that_arrives_after_the_answer_is_asked_about(
    session: AsyncSession, client: AsyncClient, auth_headers, test_workspace, test_account, asking, groceries
):
    bought = app_today() - timedelta(days=62)
    await _ask(session, asking, since=bought)
    first = await _purchase(
        session, test_account, asking, bought, installment_number=1, total_installments=3,
        installment_purchase_date=bought,
    )
    url = f"{URL}/{first.id}/answer"
    await client.post(url, json={"category_id": str(groceries.id)}, headers=auth_headers)

    # Now the bank brings the other two, a month apart, and the rule files them.
    second, third = [
        await _purchase(
            session, test_account, asking, bought + timedelta(days=31 * (number - 1)), installment_number=number,
            total_installments=3, installment_purchase_date=bought,
        )
        for number in (2, 3)
    ]

    [item] = (await client.get(URL, headers=auth_headers)).json()["items"]
    await notification_service.evaluate_workspace(session, test_workspace.id)
    [notice] = await _told(session)
    assert item["transaction_id"] == notice.data["transaction_id"] == str(second.id)
    # The day the person remembers, not the day this installment is billed.
    assert item["date"] == notice.data["date"] == bought.isoformat()
    url = f"{URL}/{second.id}/answer"
    response = await client.post(url, json={"category_id": str(groceries.id)}, headers=auth_headers)
    assert response.json() == {"changed": 2}
    await session.refresh(third)
    assert third.category_id == groceries.id


@pytest.mark.parametrize("bought_days_ago", [40, 0], ids=["bought before", "dated by the installment itself"])
async def test_a_later_installment_of_an_older_purchase_is_not_asked_about(
    session: AsyncSession, test_workspace, test_account, asking, bought_days_ago
):
    await _ask(session, asking)
    await _purchase(
        session, test_account, asking, installment_number=2, total_installments=3,
        installment_purchase_date=app_today() - timedelta(days=bought_days_ago),
    )

    assert await purchase_question_service.waiting(session, test_workspace.id) == []


async def test_moving_the_purchase_anywhere_else_ends_the_question(
    session: AsyncSession, test_workspace, test_account, asking, groceries
):
    await _ask(session, asking)
    purchase = await _purchase(session, test_account, asking)
    await notification_service.evaluate_workspace(session, test_workspace.id)

    purchase.category_id = groceries.id
    await session.commit()
    await notification_service.evaluate_workspace(session, test_workspace.id)

    assert await _told(session) == []


async def test_choosing_starts_today_and_turning_off_ends_the_notices(
    session: AsyncSession, client: AsyncClient, auth_headers, test_workspace, test_account, asking, groceries
):
    started = app_today() - timedelta(days=10)
    await _ask(session, asking, since=started)
    await _purchase(session, test_account, asking, app_today() - timedelta(days=3))
    await notification_service.evaluate_workspace(session, test_workspace.id)

    same = await client.put(URL, json={"category_id": str(asking.id)}, headers=auth_headers)
    assert (same.json()["since"], len(same.json()["items"])) == (started.isoformat(), 1)

    moved = await client.put(URL, json={"category_id": str(groceries.id)}, headers=auth_headers)
    assert moved.json() == {"category_id": str(groceries.id), "since": app_today().isoformat(), "items": []}
    assert await _told(session) == []

    off = await client.put(URL, json={"category_id": None}, headers=auth_headers)
    assert off.json() == {"category_id": None, "since": None, "items": []}


async def test_refuses_an_answer_that_settles_nothing(
    session: AsyncSession, client: AsyncClient, auth_headers, test_account, asking, groceries
):
    await _ask(session, asking)
    purchase = await _purchase(session, test_account, asking)
    filed = await _purchase(session, test_account, groceries)

    async def answer(transaction_id: uuid.UUID, category_id: uuid.UUID) -> int:
        url = f"{URL}/{transaction_id}/answer"
        return (await client.post(url, json={"category_id": str(category_id)}, headers=auth_headers)).status_code

    assert await answer(purchase.id, asking.id) == 400
    assert await answer(purchase.id, uuid.uuid4()) == 400
    assert await answer(filed.id, groceries.id) == 404
    await session.refresh(purchase)
    assert purchase.category_id == asking.id


async def test_a_workspace_never_reaches_another(
    session: AsyncSession, client: AsyncClient, auth_headers, test_user, test_account, asking, groceries
):
    other = Workspace(name="Other", kind="personal", created_by_user_id=test_user.id)
    session.add(other)
    await session.commit()
    theirs = await _category(session, test_user, other, "Theirs")
    await _ask(session, theirs)
    purchase = await _purchase(session, test_account, theirs)

    assert (await client.get(URL, headers=auth_headers)).json()["items"] == []
    chosen = await client.put(URL, json={"category_id": str(theirs.id)}, headers=auth_headers)
    assert chosen.status_code == 400
    answered = await client.post(
        f"{URL}/{purchase.id}/answer", json={"category_id": str(groceries.id)}, headers=auth_headers
    )
    assert answered.status_code == 404


async def test_a_viewer_reads_and_changes_nothing(
    session: AsyncSession, client: AsyncClient, viewer_auth_headers, test_workspace, test_account, asking, groceries
):
    await _ask(session, asking)
    purchase = await _purchase(session, test_account, asking)
    await notification_service.evaluate_workspace(session, test_workspace.id)

    assert (await client.get(URL, headers=viewer_auth_headers)).status_code == 200
    assert (await client.put(URL, json={"category_id": None}, headers=viewer_auth_headers)).status_code == 403
    answered = await client.post(
        f"{URL}/{purchase.id}/answer", json={"category_id": str(groceries.id)}, headers=viewer_auth_headers
    )
    assert answered.status_code == 403
    # Only who can answer hears of it.
    assert len(await _told(session)) == 1


async def test_deleting_the_category_turns_the_questions_off(
    session: AsyncSession, client: AsyncClient, auth_headers, test_workspace, asking
):
    await _ask(session, asking)

    assert (await client.delete(f"/api/categories/{asking.id}", headers=auth_headers)).status_code == 204

    assert (await client.get(URL, headers=auth_headers)).json() == {"category_id": None, "since": None, "items": []}
