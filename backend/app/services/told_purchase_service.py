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
from typing import Optional

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.app_clock import app_today
from app.core.money import split_price
from app.models.account import Account
from app.models.transaction import TOLD_KEY, Transaction
from app.providers.base import TransactionData
from app.services import account_service, category_service, transaction_service
from app.services.credit_card_service import apply_effective_date, compute_effective_date, unbilled_due_date
from app.services.fx_rate_service import stamp_primary_amount
from app.services.purchase_question_service import bought_on, later_installments
from app.services.recurring_transaction_service import _advance_date
from app.services.text_similarity import token_overlap

_DAYS_APART = timedelta(days=3)

#: How much more than the price told a card may charge: a wallet paid by card
#: adds its fee, larger when it is paid in installments, and larger still when
#: the bank puts it on a later bill.
_FEE_AT_ONCE = Decimal("0.10")
_FEE_IN_INSTALLMENTS = Decimal("0.25")
_FEE_POSTPONED = Decimal("0.40")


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


async def waiting(session: AsyncSession, workspace_id: uuid.UUID) -> list[list[Transaction]]:
    """Purchases told on a connected account whose charge has not come, newest
    first, each by the rows no charge joined. One in installments shows up when
    the day of any of those has come: the ones ahead are not late."""
    rows = await session.execute(
        select(Transaction)
        .join(Account, Account.id == Transaction.account_id)
        .where(
            Transaction.workspace_id == workspace_id,
            Account.connection_id.is_not(None),
            Account.is_closed.is_(False),
            *_unclaimed(),
        )
        .order_by(Transaction.date, Transaction.created_at)
    )
    purchases: dict[uuid.UUID, list[Transaction]] = {}
    for row in rows.scalars():
        purchases.setdefault(row.installment_series_id or row.id, []).append(row)
    due = [left for left in purchases.values() if left[0].date <= app_today()]
    return sorted(due, key=lambda left: (left[0].date, left[0].created_at), reverse=True)


async def in_joining_order(
    session: AsyncSession, account: Account, charges: list[TransactionData]
) -> list[TransactionData]:
    """`charges` with the ones that may be a told purchase last, by installment
    and then the exact price before one with a fee. By then the charges that are
    something else are taken, and an installment finds the one before it joined."""
    told = await _told_on(session, account)

    def turn(charge: TransactionData) -> tuple[int, bool]:
        charged = _charged(charge, account.currency)
        same = [row.amount for row in told if _same_part(row, charge)]
        if charged is None or charge.type != "debit":
            return (0, False)
        if any(_is_price(price, charged, charge.total_installments) for price in same):
            return (charge.installment_number or 1, False)
        if any(_has_fee(account, price, charged, charge) for price in same):
            return (charge.installment_number or 1, True)
        return (0, False)

    return sorted(charges, key=turn) if told else charges


async def find_for_charge(session: AsyncSession, account: Account, charge: TransactionData) -> Optional[Transaction]:
    """The told purchase this charge is, if any.

    Two told alike are worth the same, so either's will do for the totals; the
    text only picks between them."""
    charged = _charged(charge, account.currency)
    if charge.type != "debit" or charged is None:
        return None
    told = [row for row in await _told_on(session, account) if _same_part(row, charge)]
    begun = await _series_begun(session, account, told, charge)
    near = [
        row
        for row in told
        if (row.installment_series_id in begun or _agrees(row, charge))
        and (
            _is_price(row.amount, charged, charge.total_installments)
            or _has_fee(account, row.amount, charged, charge)
        )
    ]
    return min(near, default=None, key=lambda row: (
        abs(charged - row.amount),
        -token_overlap(row.description, charge.description),
        abs((row.date - charge.date).days),
        row.created_at,
    ))


async def _told_on(session: AsyncSession, account: Account) -> list[Transaction]:
    rows = await session.execute(select(Transaction).where(Transaction.account_id == account.id, *_unclaimed()))
    return list(rows.scalars())


def _same_part(row: Transaction, charge: TransactionData) -> bool:
    return (row.installment_number or 1, row.total_installments or 1) == (
        charge.installment_number or 1, charge.total_installments or 1
    )


def _unclaimed():
    return (
        Transaction.source == "manual",
        Transaction.external_id.is_(None),
        Transaction.type == "debit",
        Transaction.is_ignored.is_(False),
        Transaction.transfer_pair_id.is_(None),
        Transaction.raw_data[TOLD_KEY].as_boolean().is_(True),
    )


def _charged(charge: TransactionData, currency: str) -> Optional[Decimal]:
    """What the charge took from an account in `currency`, if the bank said."""
    if charge.currency is None or charge.currency == currency:
        return charge.amount
    return charge.amount_in_account_currency


async def _series_begun(
    session: AsyncSession, account: Account, rows: list[Transaction], charge: TransactionData
) -> set[Optional[uuid.UUID]]:
    """The series of `rows` already joined by a charge of the same store and
    price. Their next installments are recognised on any day: banks move them."""
    series = {row.installment_series_id for row in rows if row.installment_series_id is not None}
    if not series:
        return set()
    joined = await session.execute(
        select(Transaction).where(
            Transaction.installment_series_id.in_(series), Transaction.external_id.is_not(None)
        )
    )
    charged = _charged(charge, account.currency)
    return {
        row.installment_series_id
        for row in joined.scalars()
        if _store(row.original_description) == _store(charge.description)
        and (paid := _paid(row, account)) is not None
        and charged is not None
        and _is_price(paid, charged, charge.total_installments)
    }


def _paid(row: Transaction, account: Account) -> Optional[Decimal]:
    return row.amount if row.currency == account.currency else row.amount_account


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


def _has_fee(account: Account, told: Decimal, charged: Decimal, charge: TransactionData | Transaction) -> bool:
    if account.type != "credit_card":
        return False
    if _is_postponed(account, charge):
        most = _FEE_POSTPONED
    else:
        most = _FEE_IN_INSTALLMENTS if (charge.total_installments or 1) > 1 else _FEE_AT_ONCE
    return told < charged <= told * (1 + most)


def _is_postponed(account: Account, charge: TransactionData | Transaction) -> bool:
    days = (account.statement_close_day, account.payment_due_day)
    return unbilled_due_date(charge.date, *days, charge.raw_data) > compute_effective_date(charge.date, *days)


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
        charged = _paid(row, account)
        if charged is None or (isinstance(row.raw_data, dict) and row.raw_data.get(TOLD_KEY)):
            continue
        if _is_price(parts[0], charged, len(parts)) or _has_fee(account, parts[0], charged, row):
            found.append((abs(charged - parts[0]), abs(bought_on(row) - on), row))
    return [row for _, _, row in sorted(found, key=lambda each: each[:2])]


async def _name(
    session: AsyncSession, workspace_id: uuid.UUID, charge: Transaction, description: str, category_id: uuid.UUID
) -> list[Transaction]:
    rows = [charge, *await later_installments(
        session, workspace_id, charge, Transaction.type == "debit", Transaction.is_ignored.is_(False)
    )]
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
