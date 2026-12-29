"""Asking a person what a purchase was (ADR 9002).

Some purchases reach the bank with no sign of the store: a wallet paid by card
always shows the wallet's own name. A workspace picks one category that means
"to identify", filled by its own rules; every new purchase filed there is a
question, and the answer is the category it moves to. Nothing about a purchase
is stored here: it waits while it sits in that category.
"""
import json
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Optional

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.app_clock import app_today
from app.models.app_settings import AppSetting
from app.models.category import Category
from app.models.transaction import Transaction
from app.services import transaction_service


@dataclass(frozen=True)
class Asking:
    category_id: uuid.UUID
    #: Purchases from before this day are never asked about.
    since: date


class NotWaitingError(LookupError):
    """The transaction is not a question: answered, moved or never one."""


def setting_key(workspace_id: uuid.UUID) -> str:
    return f"purchase_questions:{workspace_id}"


async def asking(session: AsyncSession, workspace_id: uuid.UUID) -> Optional[Asking]:
    setting = await session.get(AppSetting, setting_key(workspace_id), populate_existing=True)
    if setting is None:
        return None
    stored = json.loads(setting.value)
    category_id = uuid.UUID(stored["category_id"])
    if not await _owns(session, workspace_id, category_id):
        return None  # Deleted since.
    return Asking(category_id, date.fromisoformat(stored["since"]))


async def choose(
    session: AsyncSession, workspace_id: uuid.UUID, category_id: Optional[uuid.UUID], *, today: Optional[date] = None
) -> None:
    """Ask about purchases in this category from today on, or stop asking."""
    setting = await session.get(AppSetting, setting_key(workspace_id), populate_existing=True, with_for_update=True)
    if category_id is None:
        if setting is not None:
            await session.delete(setting)
            await session.commit()
        return
    if not await _owns(session, workspace_id, category_id):
        raise ValueError("Category not found")
    if setting is not None and json.loads(setting.value)["category_id"] == str(category_id):
        return
    value = json.dumps({"category_id": str(category_id), "since": (today or app_today()).isoformat()})
    if setting is None:
        session.add(AppSetting(key=setting_key(workspace_id), value=value))
    else:
        setting.value = value
    await session.commit()


async def waiting(session: AsyncSession, workspace_id: uuid.UUID) -> list[Transaction]:
    """The purchases nobody identified yet, newest first.

    A purchase in installments is one question, asked by the earliest that
    waits: the first one, or a later one the bank only brought after the
    answer. A later one dated by itself may belong to a purchase from before
    `since`, so it is not asked about."""
    chosen = await asking(session, workspace_id)
    if chosen is None:
        return []
    rows = await session.execute(
        select(Transaction)
        .where(
            *_unidentified(workspace_id, chosen),
            func.coalesce(Transaction.installment_purchase_date, Transaction.date) >= chosen.since,
            Transaction.date <= app_today(),
            or_(
                Transaction.installment_number.is_(None),
                Transaction.installment_number == 1,
                Transaction.installment_purchase_date < Transaction.date,
            ),
        )
        .order_by(Transaction.date.desc(), Transaction.created_at.desc(), Transaction.id)
    )
    found = list(rows.scalars())
    return [row for row in found if not any(_is_later_installment(row, other) for other in found)]


def bought_on(purchase: Transaction) -> date:
    """The day the person remembers: an installment may be billed months later."""
    return purchase.installment_purchase_date or purchase.date


async def answer(
    session: AsyncSession, workspace_id: uuid.UUID, transaction_id: uuid.UUID, category_id: uuid.UUID
) -> int:
    """File the purchase, every installment of it, and say how many rows moved."""
    chosen = await asking(session, workspace_id)
    purchase = next((row for row in await waiting(session, workspace_id) if row.id == transaction_id), None)
    if chosen is None or purchase is None:
        raise NotWaitingError("This purchase is not waiting for an answer")
    if category_id == chosen.category_id:
        raise ValueError("Choose a category other than the one that asks")
    rows = [purchase, *await later_installments(session, workspace_id, purchase, *_unidentified(workspace_id, chosen))]
    return await transaction_service.bulk_update_category(
        session, workspace_id, [row.id for row in rows], category_id
    )


def _unidentified(workspace_id: uuid.UUID, chosen: Asking) -> list[ColumnElement[bool]]:
    return [
        Transaction.workspace_id == workspace_id,
        Transaction.category_id == chosen.category_id,
        Transaction.type == "debit",
        Transaction.is_ignored.is_(False),
        Transaction.transfer_pair_id.is_(None),
        Transaction.has_category_lines.is_(False),
    ]


def _is_later_installment(row: Transaction, of: Transaction) -> bool:
    """Whether the bank's rows read as the same purchase, this one billed later.

    Banks give no id to the purchase, so it is the same card, purchase day and
    number of installments, and an amount that differs by no more than the
    cents left over from the division."""
    return (
        of.total_installments is not None
        and of.installment_purchase_date is not None
        and (row.account_id, row.currency, row.total_installments, row.installment_purchase_date)
        == (of.account_id, of.currency, of.total_installments, of.installment_purchase_date)
        and (row.installment_number or 1) > (of.installment_number or 1)
        and abs(row.amount - of.amount) <= Decimal(of.total_installments) / 100
    )


async def later_installments(
    session: AsyncSession, workspace_id: uuid.UUID, purchase: Transaction, *only: ColumnElement[bool]
) -> list[Transaction]:
    """One row per later installment, the closest in amount: two purchases
    alike in everything else are worth the same, so either's will do."""
    if purchase.installment_purchase_date is None:
        return []
    rows = await session.execute(
        select(Transaction)
        .where(
            *only,
            Transaction.workspace_id == workspace_id,
            Transaction.account_id == purchase.account_id,
            Transaction.installment_purchase_date == purchase.installment_purchase_date,
        )
        .order_by(Transaction.id)
    )
    closest: dict[Optional[int], Transaction] = {}
    for row in rows.scalars():
        if not _is_later_installment(row, purchase):
            continue
        held = closest.get(row.installment_number)
        if held is None or abs(row.amount - purchase.amount) < abs(held.amount - purchase.amount):
            closest[row.installment_number] = row
    return list(closest.values())


async def _owns(session: AsyncSession, workspace_id: uuid.UUID, category_id: uuid.UUID) -> bool:
    owned = select(Category.id).where(Category.id == category_id, Category.workspace_id == workspace_id)
    return await session.scalar(owned) is not None
