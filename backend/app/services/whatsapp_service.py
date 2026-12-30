"""What Securo says in the WhatsApp group, and what it does with what is said
there (ADR 9008).

The group speaks for one workspace, as its owner. A message that begins like a
purchase is told to Securo the way the screen tells one (ADR 9004); one that
asks for the leftover gets it (ADR 9001); any other is not for Securo and gets
no answer.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.app_clock import app_today, use_timezone
from app.core.config import get_settings
from app.core.row_security import bound
from app.models.account import Account
from app.models.app_settings import AppSetting
from app.models.category import Category
from app.models.user import User
from app.models.workspace import WorkspaceMember
from app.services import month_leftover_service, purchase_question_service, told_purchase_service
from app.services.month_leftover_service import MonthLeftover
from app.services.whatsapp_gateway import MARK
from app.services.whatsapp_purchase_text import Named, Purchase, Unclear, is_purchase, read

#: As on the screen, where these take no purchase.
_NOT_FOR_PURCHASES = ("loan", "investment")
_ASKS_LEFTOVER = {"sobra", "saldo", "resumo", "leftover", "balance"}
_ASKS_HELP = {"ajuda", "help"}
#: The messages already handled, the newest last.
_HANDLED_KEY = "whatsapp_handled"
_REMEMBERED = 500

_MONTHS = {
    "pt": ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
           "novembro", "dezembro"),
    "en": ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"),
}

_TEXTS = {
    "pt": {
        "digest": "Sobra do mês",
        "left": "{month}: sobram {amount}",
        "short": "{month}: faltam {amount}",
        "waiting_one": "1 compra esperando você dizer o que foi.",
        "waiting_many": "{count} compras esperando você dizer o que foram.",
        "recorded": "Anotado: {description}, {price} no {account}, em {category}{day}.",
        "named": "O banco já tinha trazido essa cobrança. Ela ficou como {description}, em {category}.",
        "several": "O banco já trouxe {count} cobranças parecidas com essa. Abra o Securo e escolha qual é em "
                   "\"Comprei isso\".",
        "in_parts": "{amount} em {installments}x",
        "on_day": ", no dia {day}",
        "unclear": "Não anotei. Faltou dizer {missing}.",
        "amount": "o valor",
        "account": "como pagou ({names})",
        "category": "a categoria ({names})",
        "and": " e ",
        "example": "Exemplo: comprei 87,40 na padaria, {category}, {account}",
        "help": "Para anotar uma compra: comprei 87,40 na padaria, {category}, {account}\n"
                "Parcelada: comprei 300 em 3x na loja, {category}, {account}\n"
                "De outro dia: acrescente ontem, dia 28 ou 28/12\n"
                "Para ver a sobra: sobra",
        "failed": "Não consegui anotar essa. Tente de novo ou anote pelo Securo.",
    },
    "en": {
        "digest": "Month leftover",
        "left": "{month}: {amount} left",
        "short": "{month}: {amount} short",
        "waiting_one": "1 purchase is waiting for you to say what it was.",
        "waiting_many": "{count} purchases are waiting for you to say what they were.",
        "recorded": "Recorded: {description}, {price} on {account}, in {category}{day}.",
        "named": "The bank had already brought this charge. It is now {description}, in {category}.",
        "several": "The bank already brought {count} charges like this one. Open Securo and pick which it is in "
                   "\"I bought this\".",
        "in_parts": "{amount} in {installments}x",
        "on_day": ", on {day}",
        "unclear": "Not recorded. It did not say {missing}.",
        "amount": "the price",
        "account": "how it was paid ({names})",
        "category": "the category ({names})",
        "and": " and ",
        "example": "Example: bought 87.40 at the bakery, {category}, {account}",
        "help": "To record a purchase: bought 87.40 at the bakery, {category}, {account}\n"
                "In installments: bought 300 3x at the store, {category}, {account}\n"
                "On another day: add yesterday, day 28 or 28/12\n"
                "To see the leftover: leftover",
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
    missing = [texts[part].format(names=names.get(part, "")) for part in unclear.missing]
    return "\n".join([
        f"{MARK} {texts['unclear'].format(missing=texts['and'].join(missing))}",
        _example("example", speaker, accounts, categories),
    ])


async def _tell(
    session: AsyncSession, speaker: _Speaker, purchase: Purchase, accounts: list[Named], categories: list[Named]
) -> str:
    texts = _TEXTS[speaker.locale]
    told = await told_purchase_service.tell(
        session, speaker.workspace_id, speaker.user_id,
        account_id=purchase.account_id, category_id=purchase.category_id, description=purchase.description,
        amount=purchase.amount, installments=purchase.installments, on=purchase.on,
    )
    category = next(choice.name for choice in categories if choice.id == purchase.category_id)
    account = next(choice.name for choice in accounts if choice.id == purchase.account_id)
    if len(told.already_there) > 1:
        # Which one it is, the person says on the screen: nothing is guessed.
        return f"{MARK} {texts['several'].format(count=len(told.already_there))}"
    if told.already_there:
        told = await told_purchase_service.tell(
            session, speaker.workspace_id, speaker.user_id,
            account_id=purchase.account_id, category_id=purchase.category_id, description=purchase.description,
            amount=purchase.amount, installments=purchase.installments, on=purchase.on,
            transaction_id=told.already_there[0].id,
        )
        said = texts["named"].format(description=purchase.description, category=category)
    else:
        first = told.rows[0]
        await session.refresh(first)
        price = money(purchase.amount, first.currency, speaker.locale)
        if purchase.installments > 1:
            price = texts["in_parts"].format(amount=price, installments=purchase.installments)
        day = "" if purchase.on == app_today() else texts["on_day"].format(day=purchase.on.strftime("%d/%m"))
        said = texts["recorded"].format(
            description=purchase.description, price=price, account=account, category=category, day=day,
        )
    first = told.rows[0]
    await session.refresh(first)
    month = await month_leftover_service.month_leftover(
        session, speaker.workspace_id, speaker.user_id, first.effective_date
    )
    return f"{MARK} {said}\n{_line(month, speaker)}"


async def answer(session: AsyncSession, text: str) -> Optional[str]:
    """What to say back to a message written in the group, or nothing."""
    first = text.strip().split(maxsplit=1)[0].strip("?!.").lower() if text.strip() else ""
    asks_help = first in _ASKS_HELP or text.strip() == "?"
    if not (is_purchase(text) or first in _ASKS_LEFTOVER or asks_help):
        return None
    if first in _ASKS_LEFTOVER:
        return await digest(session)

    speaker = await _speaker(session)
    async with bound(session, speaker.workspace_id), use_timezone(session, speaker.workspace_id):
        accounts = await _accounts(session, speaker.workspace_id)
        categories = await _categories(session, speaker.workspace_id)
        if asks_help:
            return f"{MARK} {_example('help', speaker, accounts, categories)}"
        purchase = read(text, accounts=accounts, categories=categories, today=app_today())
        if isinstance(purchase, Unclear):
            return _unclear(purchase, speaker, accounts, categories)
        return await _tell(session, speaker, purchase, accounts, categories)
