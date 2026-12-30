"""Reading a purchase out of a chat message (ADR 9008).

"comprei 87,40 na padaria, mercado, azul" says the price, the place, the
category and the card. Nothing here guesses: what the message does not say, or
says in a way that fits two accounts or two categories, comes back as missing
and the person is asked to write it again. The rest of the words are the name
the purchase keeps.
"""
from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

_VERBS = {"comprei", "gastei", "paguei", "bought", "spent", "paid"}
#: Dropped from the ends of the name: "na padaria" is "padaria".
_SMALL = {
    "a", "o", "as", "os", "um", "uma", "no", "na", "nos", "nas", "em", "de", "do", "da", "dos", "das",
    "com", "pelo", "pela", "por", "pra", "para", "e", "at", "in", "on", "the", "with", "of",
    "cartao", "card", "credito", "credit",
}
_COINS = {"reais", "real", "conto", "contos", "pila", "pilas"}
_DAYS_BACK = {"hoje": 0, "today": 0, "ontem": 1, "yesterday": 1, "anteontem": 2}
#: A category is also found by how its name begins, from this many letters on.
_PREFIX = 4

_MONEY = r"(?:\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)"
_TIMES = re.compile(r"^(\d{1,3})x$")
_NUMBER = re.compile(r"^\d{1,3}$")
_DAY = re.compile(r"^\d{1,2}$")
_PRICE = re.compile(rf"^(?:r\$)?({_MONEY})$")
_DATE = re.compile(r"^(\d{1,2})/(\d{1,2})(?:/(\d{2}|\d{4}))?$")
#: A day further back than this was not meant: "31/12" written on the 30th is tomorrow, not a year ago.
_FAR = timedelta(days=90)


@dataclass(frozen=True)
class Named:
    """An account or a category the message may name."""

    id: uuid.UUID
    name: str
    is_card: bool = False


@dataclass(frozen=True)
class Purchase:
    amount: Decimal  # The whole price.
    installments: int
    account_id: uuid.UUID
    category_id: uuid.UUID
    description: str
    on: date


@dataclass(frozen=True)
class Unclear:
    """What the message has to say and does not, or says in a way that cannot
    be read: "amount", "account", "category", "day"."""

    missing: tuple[str, ...]


def _plain(text: str) -> str:
    """Lower case, no accents: "Alimentação" is "alimentacao"."""
    stripped = unicodedata.normalize("NFKD", text.lower())
    return "".join(char for char in stripped if not unicodedata.combining(char))


def _words(text: str) -> list[str]:
    spaced = re.sub(r"(?i)r\$\s+", "r$", text)
    # A comma between digits is the cents; any other one separates.
    parts = re.split(r"\s+|,(?!\d)|(?<!\d),", spaced)
    return [word for word in (part.strip(".;:!?()\"'") for part in parts if part) if word]


def is_purchase(text: str) -> bool:
    words = _words(text)
    return bool(words) and _plain(words[0]) in _VERBS


def _money(written: str) -> Decimal:
    if "," in written:
        return Decimal(written.replace(".", "").replace(",", "."))
    whole, dot, cents = written.rpartition(".")
    if dot and len(cents) == 3:
        return Decimal(written.replace(".", ""))  # 1.234 is a thousand and something.
    return Decimal(written)


class _Message:
    """The words of a message, crossed out as each one is understood."""

    def __init__(self, text: str):
        self.words = _words(text)
        self.plain = [_plain(word) for word in self.words]
        self.left = [True] * len(self.words)

    def take(self, *positions: int) -> None:
        for position in positions:
            self.left[position] = False

    def open_at(self, position: int) -> bool:
        return 0 <= position < len(self.words) and self.left[position]

    def find(self, name: list[str]) -> Optional[int]:
        """Where these words stand in a row, none of them understood yet."""
        for start in range(len(self.plain) - len(name) + 1):
            if self.plain[start:start + len(name)] == name and all(self.left[start:start + len(name)]):
                return start
        return None

    def rest(self) -> str:
        kept = [position for position, left in enumerate(self.left) if left]
        while kept and self.plain[kept[0]] in _SMALL:
            kept.pop(0)
        while kept and self.plain[kept[-1]] in _SMALL:
            kept.pop()
        return " ".join(self.words[position] for position in kept)


@dataclass(frozen=True)
class _Parts:
    count: int = 1
    #: The price of each, when the message says "3x de 100".
    each: Optional[Decimal] = None
    #: "3x 100": the price of each, or the whole? Not guessed.
    unclear: bool = False


def _installments(message: _Message) -> _Parts:
    for position, word in enumerate(message.plain):
        if not message.left[position]:
            continue
        after = position + 1
        if times := _TIMES.match(word):
            count = int(times.group(1))
        elif (
            _NUMBER.match(word) and message.open_at(after)
            and message.plain[after] in {"vezes", "parcelas", "times", "installments"}
        ):
            count = int(word)
            after += 1
        else:
            continue
        message.take(*range(position, after))
        said_each = message.open_at(after) and message.plain[after] in {"de", "of"}
        price_at = after + 1 if said_each else after
        price = _PRICE.match(message.plain[price_at]) if message.open_at(price_at) else None
        if price is None:
            return _Parts(count)
        message.take(*range(after, price_at + 1))
        if message.open_at(price_at + 1) and message.plain[price_at + 1] in _COINS:
            message.take(price_at + 1)
        return _Parts(count, _money(price.group(1)), unclear=not said_each)
    return _Parts()


def _day(message: _Message, today: date) -> Optional[date]:
    """The day the message says, today when it says none, nothing when it says one that cannot be read."""
    for position, word in enumerate(message.plain):
        if not message.left[position]:
            continue
        if word in _DAYS_BACK:
            message.take(position)
            return today - timedelta(days=_DAYS_BACK[word])
        if word in {"dia", "day"} and message.open_at(position + 1):
            following = message.plain[position + 1]
            if _DAY.match(following):
                message.take(position, position + 1)
                return _near(today, _last(today, int(following)))
            if written := _DATE.match(following):
                message.take(position, position + 1)
                return _near(today, _written(today, written))
        if written := _DATE.match(word):
            message.take(position)
            return _near(today, _written(today, written))
    return today


def _last(today: date, day: int) -> Optional[date]:
    """The last time it was this day of the month, today included."""
    month, year = today.month, today.year
    if day > today.day:
        month, year = (12, year - 1) if month == 1 else (month - 1, year)
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _written(today: date, written: re.Match[str]) -> Optional[date]:
    day, month, year = int(written.group(1)), int(written.group(2)), written.group(3)
    try:
        if year is not None:
            return date(int(year) + (2000 if len(year) == 2 else 0), month, day)
        found = date(today.year, month, day)
        return found.replace(year=today.year - 1) if found > today else found
    except ValueError:
        return None


def _near(today: date, found: Optional[date]) -> Optional[date]:
    """A purchase is never ahead, and one from long ago was mistyped."""
    return found if found is not None and today - _FAR <= found <= today else None


def _price(message: _Message) -> Optional[Decimal]:
    for position, word in enumerate(message.plain):
        if message.left[position] and (price := _PRICE.match(word)):
            message.take(position)
            if message.open_at(position + 1) and message.plain[position + 1] in _COINS:
                message.take(position + 1)
            return _money(price.group(1))
    return None


def _same(first: Named, second: Named) -> bool:
    return _plain(first.name) == _plain(second.name)


def _named(message: _Message, choices: list[Named], *, by_start: bool) -> Optional[Named]:
    """The one the message names. A longer name wins over a shorter, a card
    over an account of the same name; two that fit alike, or two named in the
    same message, are no answer."""
    for choice in sorted(choices, key=lambda choice: -len(_words(choice.name))):
        name = [_plain(word) for word in _words(choice.name)]
        start = message.find(name) if name else None
        if start is None:
            continue
        alike = [other for other in choices if _same(other, choice)]
        cards = [other for other in alike if other.is_card]
        if len(alike) > 1 and len(cards) != 1:
            return None
        message.take(*range(start, start + len(name)))
        for other in choices:
            if not _same(other, choice) and message.find([_plain(word) for word in _words(other.name)]) is not None:
                return None
        return cards[0] if len(alike) > 1 else choice
    if not by_start:
        return None
    for position, word in enumerate(message.plain):
        if not message.left[position] or len(word) < _PREFIX:
            continue
        begun = [choice for choice in choices if _plain(choice.name).startswith(word)]
        if len(begun) == 1:
            message.take(position)
            return begun[0]
        if begun:
            return None
    return None


def read(text: str, *, accounts: list[Named], categories: list[Named], today: date) -> Purchase | Unclear:
    message = _Message(text)
    if message.words and message.plain[0] in _VERBS:
        message.take(0)

    parts = _installments(message)
    on = _day(message, today)
    amount = _price(message)
    if parts.each is not None:
        whole = parts.each * parts.count
        # A whole price said too has to agree with the parts.
        amount = whole if not parts.unclear and amount in (None, whole) else None
    account = _named(message, accounts, by_start=False)
    category = _named(message, categories, by_start=True)

    missing = []
    # Each part is at least a cent, as when it is told on the screen.
    if amount is None or amount <= 0 or parts.count < 1 or amount * 100 < parts.count:
        missing.append("amount")
    if account is None:
        missing.append("account")
    if category is None:
        missing.append("category")
    if on is None:
        missing.append("day")
    if missing or amount is None or account is None or category is None or on is None:
        return Unclear(tuple(missing))

    return Purchase(
        amount=amount.quantize(Decimal("0.01")),
        installments=parts.count,
        account_id=account.id,
        category_id=category.id,
        description=message.rest() or category.name,
        on=on,
    )
