"""A purchase the person tells Securo about before the bank does (ADR 9004).

It is an ordinary manual entry with a mark: the sync joins the bank's charge
to a marked one by card, day and amount, without needing the texts to agree,
because the point of telling is that the bank's text will not say it.
"""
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
            Transaction.is_ignored.is_(False),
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
    no charge of the exact price is arriving with it."""
    if charge.type != "debit":
        return None
    rows = await session.execute(
        select(Transaction).where(
            Transaction.account_id == account.id,
            func.coalesce(Transaction.installment_number, 1) == (charge.installment_number or 1),
            func.coalesce(Transaction.total_installments, 1) == (charge.total_installments or 1),
            *_unclaimed(),
        )
    )
    near = [row for row in rows.scalars() if _agrees(row, charge)]
    exact = [row for row in near if _is_price(row.amount, charge.amount, charge.total_installments)]
    if exact:
        return min(exact, key=lambda row: (
            -token_overlap(row.description, charge.description),
            abs((row.date - charge.date).days),
            row.created_at,
        ))
    for row in sorted(near, key=lambda row: charge.amount - row.amount):
        if _has_fee(account, row.amount, charge.amount, charge.total_installments) and not await _has_own_charge(
            session, account, row, batch
        ):
            return row
    return None


def _unclaimed():
    return (
        Transaction.source == "manual",
        Transaction.external_id.is_(None),
        Transaction.type == "debit",
        Transaction.raw_data[TOLD_KEY].as_boolean().is_(True),
    )


def _agrees(row: Transaction, charge: TransactionData) -> bool:
    if charge.currency is not None and charge.currency != row.currency:
        return False
    if (charge.total_installments or 1) > 1 and charge.installment_purchase_date is not None:
        return abs(bought_on(row) - charge.installment_purchase_date) <= _DAYS_APART
    # Without the purchase day, a bank dates every installment on it or a month apart.
    return min(abs(row.date - charge.date), abs(bought_on(row) - charge.date)) <= _DAYS_APART


def _is_price(told: Decimal, charged: Decimal, installments: Optional[int]) -> bool:
    """The same price; an installment may hold the cents left from the division."""
    spare = Decimal(installments or 1) / 100 if (installments or 1) > 1 else Decimal(0)
    return abs(charged - told) <= spare


def _has_fee(account: Account, told: Decimal, charged: Decimal, installments: Optional[int]) -> bool:
    if account.type != "credit_card":
        return False
    most = _FEE_IN_INSTALLMENTS if (installments or 1) > 1 else _FEE_AT_ONCE
    return told < charged <= told * (1 + most)


async def _has_own_charge(
    session: AsyncSession, account: Account, row: Transaction, batch: Iterable[TransactionData]
) -> bool:
    """Whether a charge of the exact price is among those still to be stored."""
    same = {
        charge.external_id
        for charge in batch
        if charge.type == "debit"
        and (charge.installment_number or 1, charge.total_installments or 1)
        == (row.installment_number or 1, row.total_installments or 1)
        and _agrees(row, charge)
        and _is_price(row.amount, charge.amount, charge.total_installments)
    }
    if not same:
        return False
    stored = await session.execute(
        select(Transaction.external_id).where(
            Transaction.account_id == account.id, Transaction.external_id.in_(same)
        )
    )
    return bool(same - set(stored.scalars()))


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
    found = [
        row
        for row in rows.scalars()
        if not (isinstance(row.raw_data, dict) and row.raw_data.get(TOLD_KEY))
        and (_is_price(parts[0], row.amount, len(parts)) or _has_fee(account, parts[0], row.amount, len(parts)))
    ]
    return sorted(found, key=lambda row: (abs(row.amount - parts[0]), abs(bought_on(row) - on)))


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
