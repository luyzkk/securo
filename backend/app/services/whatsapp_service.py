"""What Securo says in the WhatsApp group, and what it does with what is said
there (ADR 9008).

The group speaks for one workspace, as its owner. A message that begins like a
purchase is told to Securo the way the screen tells one (ADR 9004); one that
asks for the leftover gets it (ADR 9001), one that asks for the cards' bills
gets them (ADR 9009); any other is not for Securo and gets no answer.
"""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.app_clock import app_today, get_workspace_timezone, use_timezone
from app.core.config import get_settings
from app.core.row_security import bound
from app.models.account import Account
from app.models.app_settings import AppSetting
from app.models.category import Category
from app.models.transaction import Transaction
from app.models.user import User
from app.models.workspace import WorkspaceMember
from app.services import (
    card_bills_service,
    month_leftover_service,
    purchase_question_service,
    told_purchase_service,
)
from app.services.card_bills_service import CardBills
from app.services.month_leftover_service import MonthLeftover
from app.services.whatsapp_gateway import MARK
from app.services.whatsapp_purchase_text import Named, Purchase, Unclear, is_purchase, read

#: As on the screen, where these take no purchase.
_NOT_FOR_PURCHASES = ("loan", "investment")
_ASKS_LEFTOVER = {"sobra", "saldo", "resumo", "leftover", "balance"}
_ASKS_BILLS = {"faturas", "fatura", "bills", "bill"}
_ASKS_HELP = {"ajuda", "help"}
#: The messages already handled, the newest last.
_HANDLED_KEY = "whatsapp_handled"
_REMEMBERED = 500
#: The purchase waiting for the person to say which charge it is, one at a time.
_CHOICE_KEY = "whatsapp_choice"
#: How long that question stays open.
CHOICE_LASTS = timedelta(hours=1)
_ANOTHER = {"outra", "nova", "another", "new"}
#: A message may arrive after it was written, when Securo or the gateway was
#: down: up to this long ago, the day it was written is the day it counts on.
_LATE = timedelta(days=30)

logger = logging.getLogger(__name__)

_MONTHS = {
    "pt": ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
           "novembro", "dezembro"),
    "en": ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"),
}

_TEXTS = {
    "pt": {
        "digest": "Sobra do mês",
        "bills": "Faturas",
        "bill": "{state}, vence {due}: {amount}",
        "bill_bank": " (no banco: {amount})",
        "closed": "Fechada",
        "open": "Aberta",
        "upcoming": "Futura",
        "newest": "Última compra vinda do banco: {day}",
        "synced": "Banco lido em {when}",
        "bills_note": "Cada valor soma as compras da fatura; pagamento antecipado não é descontado.",
        "no_cycle": "Faltam os dias de fechamento e vencimento, no Securo.",
        "no_cards": "Nenhum cartão de crédito aberto.",
        "left": "{month}: sobram {amount}",
        "short": "{month}: faltam {amount}",
        "waiting_one": "1 compra esperando você dizer o que foi.",
        "waiting_many": "{count} compras esperando você dizer o que foram.",
        "recorded": "Anotado: {description}, {price} no {account}, em {category}{day}.",
        "recorded_only": "Anotado: {description}. Não consegui calcular a sobra agora.",
        "named": "Essa cobrança ficou como {description}, em {category}.",
        "there_one": "Ainda não anotei. O banco já trouxe uma cobrança parecida:",
        "there_many": "Ainda não anotei. O banco já trouxe cobranças parecidas:",
        "charge": "{number}) {amount} em {day}, {description}",
        "choose_one": "Responda 1 se for essa, ou outra se for uma compra nova.",
        "choose_many": "Responda o número da que for, ou outra se for uma compra nova.",
        "in_parts": "{amount} em {installments}x",
        "on_day": ", no dia {day}",
        "unclear": "Não anotei. Faltou dizer {missing}.",
        "amount": "o valor",
        "day": "o dia de um jeito que eu entenda (ontem, dia 28 ou 28/12, nunca no futuro)",
        "numbers": "qual dos números é o valor (deixe na mensagem só o valor, as parcelas e o dia)",
        "gone": "Essa cobrança não está mais esperando um nome. Responda outra para anotar como compra nova.",
        "account": "como pagou ({names})",
        "category": "a categoria ({names})",
        "accounts": "uma forma de pagamento só (entendi {heard})",
        "categories": "uma categoria só (entendi {heard}). Escreva a categoria sozinha entre vírgulas "
                      "e o lugar com o nome dele, como padaria tal",
        "and": " e ",
        "example": "Exemplo: comprei 87,40 na padaria, {category}, {account}",
        "help": "Para anotar uma compra: comprei 87,40 na padaria, {category}, {account}\n"
                "Parcelada: comprei 300 em 3x na loja, {category}, {account}\n"
                "De outro dia: acrescente ontem, dia 28 ou 28/12\n"
                "Para ver a sobra: sobra\n"
                "Para ver as faturas: faturas",
        "failed": "Não consegui anotar essa. Tente de novo ou anote pelo Securo.",
    },
    "en": {
        "digest": "Month leftover",
        "bills": "Card bills",
        "bill": "{state}, due {due}: {amount}",
        "bill_bank": " (bank says {amount})",
        "closed": "Closed",
        "open": "Open",
        "upcoming": "Upcoming",
        "newest": "Newest purchase from the bank: {day}",
        "synced": "Bank read on {when}",
        "bills_note": "Each total is the bill's purchases; payments made ahead are not taken off.",
        "no_cycle": "Its closing and due days are missing, in Securo.",
        "no_cards": "No open credit cards.",
        "left": "{month}: {amount} left",
        "short": "{month}: {amount} short",
        "waiting_one": "1 purchase is waiting for you to say what it was.",
        "waiting_many": "{count} purchases are waiting for you to say what they were.",
        "recorded": "Recorded: {description}, {price} on {account}, in {category}{day}.",
        "recorded_only": "Recorded: {description}. I could not work out the leftover now.",
        "named": "That charge is now {description}, in {category}.",
        "there_one": "Not recorded yet. The bank already brought a charge like it:",
        "there_many": "Not recorded yet. The bank already brought charges like it:",
        "charge": "{number}) {amount} on {day}, {description}",
        "choose_one": "Answer 1 if it is that one, or another if it is a new purchase.",
        "choose_many": "Answer with the number of the one it is, or another if it is a new purchase.",
        "in_parts": "{amount} in {installments}x",
        "on_day": ", on {day}",
        "unclear": "Not recorded. It did not say {missing}.",
        "amount": "the price",
        "day": "the day in a way I can read (yesterday, day 28 or 28/12, never ahead)",
        "numbers": "which of the numbers is the price (leave only the price, the installments and the day)",
        "gone": "That charge is no longer waiting for a name. Answer another to record it as a new purchase.",
        "account": "how it was paid ({names})",
        "category": "the category ({names})",
        "accounts": "one way of paying only (I read {heard})",
        "categories": "one category only (I read {heard}). Write the category alone between commas "
                      "and the place by its name, as in such bakery",
        "and": " and ",
        "example": "Example: bought 87.40 at the bakery, {category}, {account}",
        "help": "To record a purchase: bought 87.40 at the bakery, {category}, {account}\n"
                "In installments: bought 300 3x at the store, {category}, {account}\n"
                "On another day: add yesterday, day 28 or 28/12\n"
                "To see the leftover: leftover\n"
                "To see the card bills: bills",
        "failed": "I could not record this one. Try again or record it in Securo.",
    },
}


@dataclass(frozen=True)
class _Speaker:
    workspace_id: uuid.UUID
    user_id: uuid.UUID
    locale: str  # "pt" or "en".


def _language(locale: Optional[str]) -> str:
    return "pt" if (locale or "").lower().startswith("pt") else "en"


def month_name(day: date, locale: Optional[str]) -> str:
    return _MONTHS[_language(locale)][day.month - 1]


def money(amount: Decimal, currency: str, locale: Optional[str]) -> str:
    whole, cents = f"{abs(amount):,.2f}".split(".")
    sign = "-" if amount < 0 else ""
    if _language(locale) == "pt":
        symbol = "R$" if currency == "BRL" else currency
        return f"{sign}{symbol} {whole.replace(',', '.')},{cents}"
    return f"{sign}{currency} {whole}.{cents}"


async def _speaker(session: AsyncSession) -> _Speaker:
    """The workspace the group speaks for, and its owner."""
    workspace_id = uuid.UUID(get_settings().whatsapp_workspace_id)
    owner = (
        await session.execute(
            select(User)
            .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
            .where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.role == "owner")
            .order_by(WorkspaceMember.joined_at)
            .limit(1)
        )
    ).scalar_one_or_none()
    if owner is None:
        raise LookupError("The workspace of the WhatsApp group has no owner")
    return _Speaker(workspace_id, owner.id, _language((owner.preferences or {}).get("language")))


async def first_time(session: AsyncSession, message_id: str) -> bool:
    """Whether this message is seen now for the first time, remembering it.

    Remembered before it is handled: a message that fails is told so in the
    group, not handled again when the gateway sends it once more."""
    setting = await session.get(AppSetting, _HANDLED_KEY, populate_existing=True, with_for_update=True)
    handled: list[str] = json.loads(setting.value) if setting is not None else []
    if message_id in handled:
        return False
    value = json.dumps([*handled, message_id][-_REMEMBERED:])
    if setting is None:
        session.add(AppSetting(key=_HANDLED_KEY, value=value))
    else:
        setting.value = value
    await session.commit()
    return True


def failed(locale: Optional[str] = None) -> str:
    return f"{MARK} {_TEXTS[_language(locale)]['failed']}"


async def failed_for_the_group(session: AsyncSession) -> str:
    """What to say when a message could not be handled, in the owner's language if it can be read."""
    try:
        return failed((await _speaker(session)).locale)
    except Exception:
        return failed()


def _line(found: MonthLeftover, speaker: _Speaker) -> str:
    texts = _TEXTS[speaker.locale]
    template = texts["left"] if found.leftover >= 0 else texts["short"]
    return template.format(
        month=month_name(found.month, speaker.locale).capitalize(),
        amount=money(abs(found.leftover), found.currency, speaker.locale),
    )


async def digest(session: AsyncSession) -> str:
    """The leftover of this month and the ones a purchase made today may fall in."""
    speaker = await _speaker(session)
    texts = _TEXTS[speaker.locale]
    async with bound(session, speaker.workspace_id), use_timezone(session, speaker.workspace_id):
        months = await month_leftover_service.upcoming(session, speaker.workspace_id, speaker.user_id)
        waiting = len(await purchase_question_service.waiting(session, speaker.workspace_id))
    lines = [f"{MARK} {texts['digest']}", *[_line(found, speaker) for found in months]]
    if waiting == 1:
        lines.append(texts["waiting_one"])
    elif waiting > 1:
        lines.append(texts["waiting_many"].format(count=waiting))
    return "\n".join(lines)


def _card_lines(card: CardBills, speaker: _Speaker, zone: ZoneInfo) -> list[str]:
    texts = _TEXTS[speaker.locale]
    lines = [card.name]
    if not card.has_cycle:
        return [*lines, texts["no_cycle"]]
    for bill in card.bills:
        line = texts["bill"].format(
            state=texts[bill.state], due=bill.due.strftime("%d/%m"),
            amount=money(bill.total, card.currency, speaker.locale),
        )
        if bill.bank_total is not None:
            line += texts["bill_bank"].format(amount=money(bill.bank_total, card.currency, speaker.locale))
        lines.append(line)
    if card.newest_purchase:
        lines.append(texts["newest"].format(day=card.newest_purchase.strftime("%d/%m")))
    if card.synced_at:
        # Stored in UTC, with or without saying so.
        read = card.synced_at if card.synced_at.tzinfo else card.synced_at.replace(tzinfo=timezone.utc)
        lines.append(texts["synced"].format(when=read.astimezone(zone).strftime("%d/%m %H:%M")))
    return lines


async def bills(session: AsyncSession) -> str:
    """Each card's next bills, to check against the bank's app."""
    speaker = await _speaker(session)
    texts = _TEXTS[speaker.locale]
    async with bound(session, speaker.workspace_id), use_timezone(session, speaker.workspace_id):
        cards = await card_bills_service.card_bills(session, speaker.workspace_id)
        zone = await get_workspace_timezone(session, speaker.workspace_id)
    if not cards:
        return f"{MARK} {texts['no_cards']}"
    return "\n\n".join([
        f"{MARK} {texts['bills']}",
        *["\n".join(_card_lines(card, speaker, zone)) for card in cards],
        texts["bills_note"],
    ])


async def _accounts(session: AsyncSession, workspace_id: uuid.UUID) -> list[Named]:
    rows = await session.execute(
        select(Account)
        .where(
            Account.workspace_id == workspace_id,
            Account.is_closed.is_(False),
            Account.type.not_in(_NOT_FOR_PURCHASES),
        )
        .order_by(Account.type != "credit_card", Account.name)
    )
    return [
        Named(account.id, account.display_name or account.name, is_card=account.type == "credit_card")
        for account in rows.scalars()
    ]


async def _categories(session: AsyncSession, workspace_id: uuid.UUID) -> list[Named]:
    """The ones a purchase counts in: not hidden, and neither a transfer nor ignored."""
    rows = await session.execute(
        select(Category)
        .where(
            Category.workspace_id == workspace_id,
            Category.is_hidden.is_(False),
            Category.treat_as_transfer.is_(False),
            Category.is_ignored.is_(False),
        )
        .order_by(Category.name)
    )
    return [Named(category.id, category.name) for category in rows.scalars()]


def _names(choices: list[Named]) -> str:
    seen: list[str] = []
    for choice in choices:
        if choice.name not in seen:
            seen.append(choice.name)
    return ", ".join(seen)


def _example(key: str, speaker: _Speaker, accounts: list[Named], categories: list[Named]) -> str:
    return _TEXTS[speaker.locale][key].format(
        account=(accounts[0].name if accounts else "…").lower(),
        category=(categories[0].name if categories else "…").lower(),
    )


def _unclear(
    unclear: Unclear, speaker: _Speaker, accounts: list[Named], categories: list[Named]
) -> str:
    texts = _TEXTS[speaker.locale]
    names = {"account": _names(accounts), "category": _names(categories)}
    missing = [
        texts[part].format(names=names.get(part, ""), heard=texts["and"].join(unclear.heard.get(part, ())))
        for part in unclear.missing
    ]
    return "\n".join([
        f"{MARK} {texts['unclear'].format(missing=texts['and'].join(missing))}",
        _example("example", speaker, accounts, categories),
    ])


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _ask_which(
    session: AsyncSession, speaker: _Speaker, purchase: Purchase, charges: list[Transaction]
) -> str:
    """Keep the purchase until the person says which charge it is, or that it is none of them."""
    waiting = json.dumps({
        "asked": _now().isoformat(),
        "charges": [str(charge.id) for charge in charges],
        "purchase": {
            "amount": str(purchase.amount), "installments": purchase.installments,
            "account_id": str(purchase.account_id), "category_id": str(purchase.category_id),
            "description": purchase.description, "on": purchase.on.isoformat(),
        },
    })
    setting = await session.get(AppSetting, _CHOICE_KEY, populate_existing=True)
    if setting is None:
        session.add(AppSetting(key=_CHOICE_KEY, value=waiting))
    else:
        setting.value = waiting
    texts = _TEXTS[speaker.locale]
    lines = [
        texts["charge"].format(
            number=number, amount=money(charge.amount, charge.currency, speaker.locale),
            day=charge.date.strftime("%d/%m"), description=charge.description,
        )
        for number, charge in enumerate(charges, start=1)
    ]
    await session.commit()
    several = len(charges) > 1
    return "\n".join([
        f"{MARK} {texts['there_many' if several else 'there_one']}", *lines,
        texts["choose_many" if several else "choose_one"],
    ])


async def _choice(session: AsyncSession, text: str) -> Optional[tuple[Purchase, Optional[uuid.UUID]]]:
    """The purchase that was waiting and the charge the message picks for it
    (none: it is another purchase), when the message answers that question.
    The question is closed by its answer."""
    said = text.strip().strip(".!").lower()
    if said not in _ANOTHER and not said.isdigit():
        return None
    setting = await session.get(AppSetting, _CHOICE_KEY, populate_existing=True, with_for_update=True)
    if setting is None:
        return None
    waiting = json.loads(setting.value)
    if _now() - datetime.fromisoformat(waiting["asked"]) > CHOICE_LASTS:
        await session.delete(setting)
        await session.commit()
        return None
    charges = [uuid.UUID(charge) for charge in waiting["charges"]]
    if said.isdigit() and not 1 <= int(said) <= len(charges):
        return None
    kept = waiting["purchase"]
    purchase = Purchase(
        amount=Decimal(kept["amount"]), installments=kept["installments"],
        account_id=uuid.UUID(kept["account_id"]), category_id=uuid.UUID(kept["category_id"]),
        description=kept["description"], on=date.fromisoformat(kept["on"]),
    )
    # Deleted with what the answer stores, in the one commit: a failure leaves it to be answered again.
    await session.delete(setting)
    return purchase, (charges[int(said) - 1] if said.isdigit() else None)


async def _tell(
    session: AsyncSession, speaker: _Speaker, purchase: Purchase, accounts: list[Named], categories: list[Named],
    *, charge_id: Optional[uuid.UUID] = None, is_new: bool = False,
) -> str:
    texts = _TEXTS[speaker.locale]
    try:
        told = await told_purchase_service.tell(
            session, speaker.workspace_id, speaker.user_id,
            account_id=purchase.account_id, category_id=purchase.category_id, description=purchase.description,
            amount=purchase.amount, installments=purchase.installments, on=purchase.on,
            transaction_id=charge_id, is_new=is_new,
        )
    except told_purchase_service.NotFoundError:
        if charge_id is None:
            raise
        # Named or set aside on the screen meanwhile. Nothing was stored, and
        # the question stays open for the other answer.
        await session.rollback()
        return f"{MARK} {texts['gone']}"
    if told.already_there:
        # Which one it is, or that it is none, the person says: nothing is guessed.
        return await _ask_which(session, speaker, purchase, told.already_there)
    # Stored from here on: whatever fails below, the person is not told to write it again.
    try:
        return await _said(session, speaker, purchase, told.rows[0], accounts, categories, named=charge_id is not None)
    except Exception as exc:
        logger.warning("A purchase told in the WhatsApp group was recorded, its answer failed (%s)", type(exc).__name__)
        await session.rollback()
        return f"{MARK} {texts['recorded_only'].format(description=purchase.description)}"


async def _said(
    session: AsyncSession, speaker: _Speaker, purchase: Purchase, first: Transaction,
    accounts: list[Named], categories: list[Named], *, named: bool,
) -> str:
    texts = _TEXTS[speaker.locale]
    category = next((choice.name for choice in categories if choice.id == purchase.category_id), "")
    account = next((choice.name for choice in accounts if choice.id == purchase.account_id), "")
    await session.refresh(first)
    if named:
        said = texts["named"].format(description=purchase.description, category=category)
    else:
        price = money(purchase.amount, first.currency, speaker.locale)
        if purchase.installments > 1:
            price = texts["in_parts"].format(amount=price, installments=purchase.installments)
        day = "" if purchase.on == app_today() else texts["on_day"].format(day=purchase.on.strftime("%d/%m"))
        said = texts["recorded"].format(
            description=purchase.description, price=price, account=account, category=category, day=day,
        )
    month = await month_leftover_service.month_leftover(
        session, speaker.workspace_id, speaker.user_id, first.effective_date
    )
    return f"{MARK} {said}\n{_line(month, speaker)}"


async def _written_on(session: AsyncSession, workspace_id: uuid.UUID, at: Optional[datetime]) -> date:
    """The day a message was written, where its workspace is: today, unless it arrived late."""
    today = app_today()
    if at is None:
        return today
    written = at.astimezone(await get_workspace_timezone(session, workspace_id)).date()
    return written if today - _LATE <= written <= today else today


async def answer(session: AsyncSession, text: str, *, at: Optional[datetime] = None) -> Optional[str]:
    """What to say back to a message written in the group at `at`, or nothing."""
    first = text.strip().split(maxsplit=1)[0].strip("?!.").lower() if text.strip() else ""
    asks_help = first in _ASKS_HELP or text.strip() == "?"
    if first in _ASKS_LEFTOVER:
        return await digest(session)
    if first in _ASKS_BILLS:
        return await bills(session)
    chosen = None if is_purchase(text) or asks_help else await _choice(session, text)
    if not (is_purchase(text) or asks_help or chosen):
        return None

    speaker = await _speaker(session)
    async with bound(session, speaker.workspace_id), use_timezone(session, speaker.workspace_id):
        accounts = await _accounts(session, speaker.workspace_id)
        categories = await _categories(session, speaker.workspace_id)
        if chosen:
            purchase, charge_id = chosen
            return await _tell(
                session, speaker, purchase, accounts, categories, charge_id=charge_id, is_new=charge_id is None,
            )
        if asks_help:
            return f"{MARK} {_example('help', speaker, accounts, categories)}"
        today = await _written_on(session, speaker.workspace_id, at)
        purchase = read(text, accounts=accounts, categories=categories, today=today)
        if isinstance(purchase, Unclear):
            return _unclear(purchase, speaker, accounts, categories)
        return await _tell(session, speaker, purchase, accounts, categories)
