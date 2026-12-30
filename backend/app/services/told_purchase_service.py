"""A purchase the person tells Securo about before the bank does (ADR 9004).

It is an ordinary manual entry with a mark: the sync joins the bank's charge
to a marked one by card, day and amount, without needing the texts to agree,
because the point of telling is that the bank's text will not say it.
"""
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Iterable, Optional

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.app_clock import app_today
from app.core.money import split_price
from app.models.account import Account
from app.models.transaction import Transaction
from app.providers.base import TransactionData
from app.services import account_service, category_service, transaction_service
from app.services.credit_card_service import apply_effective_date
from app.services.fx_rate_service import stamp_primary_amount
from app.services.purchase_question_service import bought_on, later_installments
from app.services.recurring_transaction_service import _advance_date
from app.services.text_similarity import token_overlap

#: Key of the mark in `raw_data`. It stays once the charge joined, so the
#: same charge is not offered for another purchase.
TOLD_KEY = "securo_told_purchase"

_DAYS_APART = timedelta(days=3)

#: How much more than the price told a card may charge: a wallet paid by card
#: adds its fee, larger when it is paid in installments.
_FEE_AT_ONCE = Decimal("0.10")
_FEE_IN_INSTALLMENTS = Decimal("0.25")


class NotFoundError(LookupError):
    pass


@dataclass(frozen=True)
class Told:
    rows: list[Transaction] = field(default_factory=list)
    #: Charges that may be this purchase. When there are any, nothing was stored.
    already_there: list[Transaction] = field(default_factory=list)


async def tell(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    account_id: uuid.UUID,
    category_id: uuid.UUID,
    description: str,
    amount: Decimal,
    installments: int = 1,
    on: Optional[date] = None,
    transaction_id: Optional[uuid.UUID] = None,
    is_new: bool = False,
) -> Told:
    """Record a purchase, `amount` being its whole price.

    When the bank already brought a charge that may be it, the person decides:
    nothing is stored until they pick one (`transaction_id`) or say it is
    another purchase (`is_new`)."""
    on = on or app_today()
    account = await account_service.get_account(session, account_id, workspace_id)
    if account is None or account.is_closed:
        raise NotFoundError("Account not found")
    if await category_service.get_category(session, category_id, workspace_id) is None:
        raise NotFoundError("Category not found")
    parts = split_price(amount, installments)

    if transaction_id is not None or not is_new:
        found = await _charges_there(session, workspace_id, account, parts, on)
        if transaction_id is None and found:
            return Told(already_there=found)
        if transaction_id is not None:
            charge = next((row for row in found if row.id == transaction_id), None)
            if charge is None:
                raise NotFoundError("Charge not found")
            return Told(rows=await _name(session, workspace_id, charge, description, category_id))

    rows = []
    day = on
    for number, part in enumerate(parts, start=1):
        row = Transaction(
            user_id=user_id, workspace_id=workspace_id, account_id=account.id, category_id=category_id,
            description=description, amount=part, currency=account.currency, date=day, type="debit", source="manual",
            status="posted" if number == 1 else "pending", raw_data={TOLD_KEY: True},
        )
        if installments > 1:
            row.installment_number = number
            row.total_installments = installments
            row.installment_total_amount = amount
            row.installment_purchase_date = on
        apply_effective_date(row, account)
        await stamp_primary_amount(session, user_id, row)
        rows.append(row)
        day = _advance_date(day, "monthly", intended_day=on.day)
    session.add_all(rows)
    if installments > 1:
        series = uuid.uuid4()
        for row in rows:
            row.installment_series_id = series
    await session.commit()
    return Told(rows=rows)


async def waiting(session: AsyncSession, workspace_id: uuid.UUID) -> list[Transaction]:
    """Purchases told on a connected account whose charge has not come, newest
    first. One in installments is listed once, by its first installment."""
    rows = await session.execute(
        select(Transaction)
        .join(Account, Account.id == Transaction.account_id)
        .where(
            Transaction.workspace_id == workspace_id,
            Account.connection_id.is_not(None),
            Account.is_closed.is_(False),
            func.coalesce(Transaction.installment_number, 1) == 1,
            *_unclaimed(),
        )
        .order_by(Transaction.date.desc(), Transaction.created_at.desc())
    )
    return list(rows.scalars())


async def find_for_charge(
    session: AsyncSession, account: Account, charge: TransactionData, batch: Iterable[TransactionData]
) -> Optional[Transaction]:
    """The told purchase this charge is, if any.

    Two told alike are worth the same, so either's will do for the totals; the
    text only picks between them. A charge a fee above the price is taken when
    the charges of the exact price arriving with it leave one for it."""
    charged = _charged(charge, account.currency)
    if charge.type != "debit" or charged is None:
        return None
    rows = await session.execute(
        select(Transaction).where(
            Transaction.account_id == account.id,
            func.coalesce(Transaction.installment_number, 1) == (charge.installment_number or 1),
            func.coalesce(Transaction.total_installments, 1) == (charge.total_installments or 1),
            *_unclaimed(),
        )
    )
    waiting_rows = list(rows.scalars())
    begun = await _series_begun(session, waiting_rows, charge)
    near = [row for row in waiting_rows if row.installment_series_id in begun or _agrees(row, charge)]
    near.sort(key=lambda row, charged=charged: (
        abs(charged - row.amount),
        -token_overlap(row.description, charge.description),
        abs((row.date - charge.date).days),
        row.created_at,
    ))
    for row in near:
        if _is_price(row.amount, charged, charge.total_installments):
            return row
        if _has_fee(account, row.amount, charged, charge.total_installments):
            alike = sum(other.amount == row.amount for other in near)
            if alike > await _exact_charges_coming(session, account, row, batch):
                return row
    return None


def _unclaimed():
    return (
        Transaction.source == "manual",
        Transaction.external_id.is_(None),
        Transaction.type == "debit",
        Transaction.is_ignored.is_(False),
        Transaction.raw_data[TOLD_KEY].as_boolean().is_(True),
    )


def _charged(charge: TransactionData, currency: str) -> Optional[Decimal]:
    """What the charge took from an account in `currency`, if the bank said."""
    if charge.currency is None or charge.currency == currency:
        return charge.amount
    return charge.amount_in_account_currency


async def _series_begun(
    session: AsyncSession, rows: list[Transaction], charge: TransactionData
) -> set[Optional[uuid.UUID]]:
    """The series of `rows` already joined by a charge from the same store.
    Their next installments are recognised on any day: banks move them."""
    series = {row.installment_series_id for row in rows if row.installment_series_id is not None}
    if not series:
        return set()
    joined = await session.execute(
        select(Transaction.installment_series_id, Transaction.original_description).where(
            Transaction.installment_series_id.in_(series), Transaction.external_id.is_not(None)
        )
    )
    return {found for found, text in joined if _store(text) == _store(charge.description)}


def _store(text: Optional[str]) -> str:
    """The bank's text without the installment number it ends with."""
    return " ".join(re.sub(r"\d+", " ", text or "").casefold().split())


def _agrees(row: Transaction, charge: TransactionData) -> bool:
    """Whether the days say so. A bank dates an installment on its own day or
    on the purchase's, and some give its own day as the purchase's too."""
    apart = [abs(row.date - charge.date), abs(bought_on(row) - charge.date)]
    if charge.installment_purchase_date is not None:
        apart.append(abs(bought_on(row) - charge.installment_purchase_date))
    return min(apart) <= _DAYS_APART


def _is_price(told: Decimal, charged: Decimal, installments: Optional[int]) -> bool:
    """The same price; an installment may hold the cents left from the division."""
    spare = Decimal(installments or 1) / 100 if (installments or 1) > 1 else Decimal(0)
    return abs(charged - told) <= spare


def _has_fee(account: Account, told: Decimal, charged: Decimal, installments: Optional[int]) -> bool:
    if account.type != "credit_card":
        return False
    most = _FEE_IN_INSTALLMENTS if (installments or 1) > 1 else _FEE_AT_ONCE
    return told < charged <= told * (1 + most)


async def _exact_charges_coming(
    session: AsyncSession, account: Account, row: Transaction, batch: Iterable[TransactionData]
) -> int:
    """How many charges of the exact price are still to be stored."""
    same = {
        charge.external_id
        for charge in batch
        if charge.type == "debit"
        and (charged := _charged(charge, row.currency)) is not None
        and (charge.installment_number or 1, charge.total_installments or 1)
        == (row.installment_number or 1, row.total_installments or 1)
        and _agrees(row, charge)
        and _is_price(row.amount, charged, charge.total_installments)
    }
    if not same:
        return 0
    stored = await session.execute(
        select(Transaction.external_id).where(
            Transaction.account_id == account.id, Transaction.external_id.in_(same)
        )
    )
    return len(same - set(stored.scalars()))


async def _charges_there(
    session: AsyncSession, workspace_id: uuid.UUID, account: Account, parts: list[Decimal], on: date
) -> list[Transaction]:
    window = (on - _DAYS_APART, on + _DAYS_APART)
    rows = await session.execute(
        select(Transaction).where(
            Transaction.workspace_id == workspace_id,
            Transaction.account_id == account.id,
            Transaction.type == "debit",
            Transaction.is_ignored.is_(False),
            Transaction.transfer_pair_id.is_(None),
            # From a bank or a statement file.
            or_(Transaction.external_id.is_not(None), Transaction.import_id.is_not(None)),
            func.coalesce(Transaction.installment_number, 1) == 1,
            func.coalesce(Transaction.total_installments, 1) == len(parts),
            func.coalesce(Transaction.installment_purchase_date, Transaction.date).between(*window),
        )
    )
    found = []
    for row in rows.scalars():
        charged = row.amount if row.currency == account.currency else row.amount_account
        if charged is None or (isinstance(row.raw_data, dict) and row.raw_data.get(TOLD_KEY)):
            continue
        if _is_price(parts[0], charged, len(parts)) or _has_fee(account, parts[0], charged, len(parts)):
            found.append((abs(charged - parts[0]), abs(bought_on(row) - on), row))
    return [row for _, _, row in sorted(found, key=lambda each: each[:2])]


async def _name(
    session: AsyncSession, workspace_id: uuid.UUID, charge: Transaction, description: str, category_id: uuid.UUID
) -> list[Transaction]:
    rows = [charge, *await later_installments(session, workspace_id, charge)]
    await transaction_service.bulk_update_category(
        session, workspace_id, [row.id for row in rows], category_id, commit=False
    )
    for row in rows:
        row.description = description
        row.description_is_rule_managed = False
        row.is_read = True
        row.raw_data = {**(row.raw_data or {}), TOLD_KEY: True}
    await session.commit()
    return rows
