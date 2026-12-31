"""Reading a purchase out of a chat message (ADR 9008).

"comprei 87,40 na padaria, mercado, azul" says the price, the place, the
category and the card. Nothing here guesses: what the message does not say, or
says in a way that fits two accounts or two categories, comes back as missing
and the person is asked to write it again. So does a message with a number
that nothing explains: the price is the one number left once the account, the
installments and the day are read. The rest of the words are the name the
purchase keeps.
"""
from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

_VERBS = {"comprei", "gastei", "paguei", "bought", "spent", "paid"}
#: Dropped from the ends of the name: "na padaria" is "padaria".
_SMALL = {
    "a", "o", "as", "os", "um", "uma", "no", "na", "nos", "nas", "em", "de", "do", "da", "dos", "das",
    "com", "pelo", "pela", "por", "pra", "para", "e", "at", "in", "on", "the", "with", "of",
    "cartao", "card", "credito", "credit", "usando", "using",
}
#: What comes after one of these, up to the comma, is how it was paid and never
#: what it was: "usando a carteira". Not "via", which also begins the name of a place.
_THROUGH = {"usando", "using"}
_COINS = {"reais", "real", "conto", "contos", "pila", "pilas"}
_THOUSANDS = {"mil", "thousand"}
_PARTS = {"x", "vezes", "parcelas", "prestacoes", "times", "installments"}
_IN_PARTS = {"parcelado", "parcelada", "dividido", "dividida"}
#: How many parts, in a word. Not "um" and "uma", which are also articles.
_COUNTS = {
    "dois": 2, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8, "nove": 9,
    "dez": 10, "onze": 11, "doze": 12,
    "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12,
}
#: Words that say a number. One of them left over is a number nothing explained.
_SAY_A_NUMBER = (
    set(_COUNTS) | _THOUSANDS | _PARTS | _IN_PARTS | (_COINS - {"real"}) | {
        "treze", "catorze", "quatorze", "quinze", "dezesseis", "dezessete", "dezoito", "dezenove", "vinte",
        "trinta", "quarenta", "cinquenta", "sessenta", "setenta", "oitenta", "noventa", "cem", "cento", "duzentos",
        "trezentos", "quatrocentos", "quinhentos", "seiscentos", "setecentos", "oitocentos", "novecentos",
        "milhao", "milhoes", "meio", "meia", "centavo", "centavos", "parcela", "prestacao",
        "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty", "thirty",
        "forty", "fifty", "sixty", "seventy", "eighty", "ninety", "hundred", "million", "half", "cent", "cents",
        "dollar", "dollars", "bucks", "installment",
    }
)
#: Words that say a day in a way this does not read.
_SAY_A_DAY = {
    "amanha", "semana", "mes", "passada", "passado", "retrasada", "retrasado", "segunda", "terca", "quarta",
    "quinta", "sexta", "sabado", "domingo", "primeiro", "dia",
    "tomorrow", "week", "month", "last", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
    "sunday", "day",
}
_ORDINAL = re.compile(r"^(\d{1,2})[oa°]$")
_MONTHS = {
    name: number
    for names in (
        ("janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
         "novembro", "dezembro"),
        ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
         "november", "december"),
    )
    for number, name in enumerate(names, start=1)
}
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
    be read: "amount", "account", "category", "day", "numbers" when it has a
    number that nothing explains, and "accounts" or "categories" when it
    names more than one, which `heard` then lists."""

    missing: tuple[str, ...]
    heard: dict[str, tuple[str, ...]] = field(default_factory=dict)


def _plain(text: str) -> str:
    """Lower case, no accents: "Alimentação" is "alimentacao"."""
    stripped = unicodedata.normalize("NFKD", text.lower())
    return "".join(char for char in stripped if not unicodedata.combining(char))


def _stretches(text: str) -> list[list[str]]:
    """The words of each stretch between commas."""
    spaced = re.sub(r"(?i)r\$\s+", "r$", text)
    # A comma between digits is the cents; any other one separates.
    stretches = (stretch.split() for stretch in re.split(r",(?!\d)|(?<!\d),", spaced))
    cleaned = ([word for word in (raw.strip(".;:!?()\"'") for raw in stretch) if word] for stretch in stretches)
    return [stretch for stretch in cleaned if stretch]


def _words(text: str) -> list[str]:
    return [word for stretch in _stretches(text) for word in stretch]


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
        stretches = _stretches(text)
        self.words = [word for stretch in stretches for word in stretch]
        #: Which stretch between commas each word is in.
        self.stretch = [number for number, stretch in enumerate(stretches) for _ in stretch]
        # "1º" is 1.
        self.plain = [_ORDINAL.sub(r"\1", _plain(word)) for word in self.words]
        self.left = [True] * len(self.words)
        #: Words read as the name of an account or a category.
        self.names: set[int] = set()
        #: The ones of them that name the account.
        self.paid_with: set[int] = set()
        #: Words of a name that turned out to be part of what was bought.
        self.kept: set[int] = set()

    def take(self, *positions: int) -> None:
        for position in positions:
            self.left[position] = False

    def name(self, *positions: int) -> None:
        self.take(*positions)
        self.names.update(positions)

    def give_back(self, *positions: int) -> None:
        """These words name the purchase after all: a number in them is still not the price."""
        for position in positions:
            self.left[position] = True
        self.names.difference_update(positions)
        self.kept.update(positions)

    def alone(self, positions: tuple[int, ...]) -> bool:
        """Nothing else is said of what was bought in the stretch between commas
        these words are in: how it was paid may stand beside them."""
        return all(
            other in positions or other in self.paid_with or self.plain[other] in _SMALL
            or (not self.left[other] and other not in self.names)
            for other in range(len(self.words))
            if self.stretch[other] == self.stretch[positions[0]]
        )

    def with_the_verb(self, position: int) -> bool:
        """The word is before the first comma, where what was bought is said."""
        return self.stretch[position] == 0

    def paid_through(self, position: int) -> bool:
        """The word comes after "usando", between the same commas."""
        return any(
            self.plain[before] in _THROUGH and self.stretch[before] == self.stretch[position]
            for before in range(position)
        )

    def open_at(self, position: int) -> bool:
        return 0 <= position < len(self.words) and self.left[position]

    def find(self, name: list[str]) -> list[int]:
        """Each place these words stand in a row, none of them understood yet."""
        found: list[int] = []
        for start in range(len(self.plain) - len(name) + 1):
            taken = found and start < found[-1] + len(name)
            if not taken and self.plain[start:start + len(name)] == name and all(self.left[start:start + len(name)]):
                found.append(start)
        return found

    def unread(self) -> list[str]:
        return [word for position, word in enumerate(self.plain) if self.left[position] and position not in self.kept]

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


def _count(message: _Message, position: int) -> Optional[tuple[int, int]]:
    """How many parts the words from here say, and where what they say ends."""
    word, after = message.plain[position], position + 1
    if times := _TIMES.match(word):
        return int(times.group(1)), after
    number = int(word) if _NUMBER.match(word) else _COUNTS.get(word)
    if number is not None and message.open_at(after) and message.plain[after] in _PARTS:
        return number, after + 1
    if word in _IN_PARTS:
        at = after + 1 if message.open_at(after) and message.plain[after] == "em" else after
        if not message.open_at(at):
            return None
        if said := _count(message, at):
            return said
        following = message.plain[at]
        if _NUMBER.match(following) or following in _COUNTS:
            return (int(following) if _NUMBER.match(following) else _COUNTS[following]), at + 1
    return None


def _installments(message: _Message) -> _Parts:
    for position in range(len(message.plain)):
        if not message.left[position]:
            continue
        said = _count(message, position)
        if said is None:
            continue
        count, after = said
        message.take(*range(position, after))
        said_each = message.open_at(after) and message.plain[after] in {"de", "of"}
        price_at = after + 1 if said_each else after
        price = _PRICE.match(message.plain[price_at]) if message.open_at(price_at) else None
        if price is None:
            return _Parts(count)
        message.take(*range(after, price_at + 1))
        each = _in_thousands(message, price_at + 1, _money(price.group(1)))
        return _Parts(count, each, unclear=not said_each)
    return _Parts()


def _in_thousands(message: _Message, after: int, amount: Decimal) -> Decimal:
    """The price with the word that follows it: "2 mil", "50 reais"."""
    if message.open_at(after) and message.plain[after] in _THOUSANDS:
        message.take(after)
        amount, after = amount * 1000, after + 1
    if message.open_at(after) and message.plain[after] in _COINS:
        message.take(after)
    return amount


def _month(message: _Message, at: int) -> Optional[tuple[int, list[int]]]:
    """The month named from here ("de maio", "maio"), and the words that name it."""
    if message.open_at(at) and message.plain[at] in {"de", "of"} and message.open_at(at + 1):
        if message.plain[at + 1] in _MONTHS:
            return _MONTHS[message.plain[at + 1]], [at, at + 1]
    if message.open_at(at) and message.plain[at] in _MONTHS:
        return _MONTHS[message.plain[at]], [at]
    return None


def _day(message: _Message, today: date) -> Optional[date]:
    """The day the message says, today when it says none, nothing when it says one that cannot be read."""
    for position, word in enumerate(message.plain):
        if not message.left[position]:
            continue
        if word in _DAYS_BACK:
            message.take(position)
            return today - timedelta(days=_DAYS_BACK[word])
        said_day = word in {"dia", "day"} and message.open_at(position + 1)
        at = position + 1 if said_day else position
        number = message.plain[at]
        if _DAY.match(number) and (month := _month(message, at + 1)):
            message.take(position, at, *month[1])
            return _near(today, _in_year(today, int(number), month[0]))
        if said_day and number == "primeiro":
            number = "1"
        if said_day and _DAY.match(number):
            message.take(position, at)
            return _near(today, _last(today, int(number)))
        if written := _DATE.match(number):
            message.take(position, at)
            return _near(today, _written(today, written))
    return today


def _in_year(today: date, day: int, month: int) -> Optional[date]:
    """The last time it was this day of this month."""
    try:
        found = date(today.year, month, day)
        return found.replace(year=today.year - 1) if found > today else found
    except ValueError:
        return None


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
        return _in_year(today, day, month)
    except ValueError:
        return None


def _near(today: date, found: Optional[date]) -> Optional[date]:
    """A purchase is never ahead, and one from long ago was mistyped."""
    return found if found is not None and today - _FAR <= found <= today else None


def _price(message: _Message) -> Optional[Decimal]:
    for position, word in enumerate(message.plain):
        if message.left[position] and (price := _PRICE.match(word)):
            message.take(position)
            return _in_thousands(message, position + 1, _money(price.group(1)))
    return None


def _same(first: Named, second: Named) -> bool:
    return _plain(first.name) == _plain(second.name)


@dataclass(frozen=True)
class _Found:
    choice: Named
    at: tuple[int, ...]
    #: By the whole name, not by how it begins.
    in_full: bool = True


def _by_name(message: _Message, choices: list[Named]) -> list[_Found]:
    """The ones the message names in full, each time it does. A longer name
    is looked for before a shorter, and a card stands for an account of the
    same name; two of one name that no card settles are both given back."""
    found: list[_Found] = []
    for choice in sorted(choices, key=lambda choice: -len(_words(choice.name))):
        name = [_plain(word) for word in _words(choice.name)]
        alike = [other for other in choices if _same(other, choice)]
        cards = [other for other in alike if other.is_card]
        for start in message.find(name) if name else []:
            at = tuple(range(start, start + len(name)))
            message.name(*at)
            found.extend(_Found(other, at) for other in (cards if len(cards) == 1 else alike))
    return found


def _by_start(message: _Message, choices: list[Named]) -> list[_Found]:
    """The ones a word of the message begins the name of."""
    found: list[_Found] = []
    for position, word in enumerate(message.plain):
        if not message.left[position] or len(word) < _PREFIX:
            continue
        begun = [choice for choice in choices if _plain(choice.name).startswith(word)]
        if begun:
            message.name(position)
            found.extend(_Found(choice, (position,), in_full=False) for choice in begun)
    return found


def _in_order(found: list[_Found]) -> list[_Found]:
    """As the message says them, each choice once."""
    seen: list[_Found] = []
    for one in sorted(found, key=lambda one: one.at):
        if all(one.choice is not other.choice for other in seen):
            seen.append(one)
    return seen


def _once(message: _Message, found: list[_Found]) -> list[_Found]:
    """Each choice where the message says it alone between commas, or else
    wherever it says it: said a second time, it is a word of something else."""
    alone = [one for one in found if message.alone(one.at)]
    return [
        one for one in found
        if one in alone or all(other.choice is not one.choice for other in alone)
    ]


def _heard(found: list[_Found]) -> tuple[str, ...]:
    """The names of more than one, for the person to be told which; none when
    they all share a name, which telling would not settle."""
    names = tuple(dict.fromkeys(one.choice.name for one in found))
    return names if len(names) > 1 else ()


def _category(message: _Message, found: list[_Found]) -> list[_Found]:
    """Which of the categories the message names is the purchase's.

    A place may have the word of a category in its name ("mercado exemplo,
    lazer"): one named in full among other words before the first comma,
    where what was bought is said, gives way to one named in full alone or
    after that comma. So does a word that only begins the name of one, which
    after "usando", up to the comma, is not one at all: that is how it was
    paid. Without one to give way to, it is whichever the message names. Two
    left at the end of this are both given back, to be asked about.
    """
    named = [one for one in found if one.in_full or not message.paid_through(one.at[0])]
    clear = [
        one for one in named
        if one.in_full and (message.alone(one.at) or not message.with_the_verb(one.at[0]))
    ]
    chosen = _in_order(_once(message, clear or named))
    for one in found:
        # Any other, the same category said a second time too, is a word of
        # what was bought or of how it was paid.
        if len(chosen) != 1 or one is not chosen[0]:
            message.give_back(*one.at)
    return chosen


def read(text: str, *, accounts: list[Named], categories: list[Named], today: date) -> Purchase | Unclear:
    message = _Message(text)
    if message.words and message.plain[0] in _VERBS:
        message.take(0)

    # Names first: a number in one is not the price.
    said = _by_name(message, accounts)
    paid_with = _in_order(_once(message, said))
    for one in said:
        # The account said a second time is a word of something else.
        if all(one.at != kept.at for kept in paid_with):
            message.give_back(*one.at)
    account = paid_with[0].choice if len(paid_with) == 1 else None
    message.paid_with.update(message.names)
    named = _by_name(message, categories)
    parts = _installments(message)
    on = _day(message, today)
    amount = _price(message)
    if parts.each is not None:
        whole = parts.each * parts.count
        # A whole price said too has to agree with the parts.
        amount = whole if not parts.unclear and amount in (None, whole) else None
    counted_in = _category(message, named + _by_start(message, categories))
    category = counted_in[0].choice if len(counted_in) == 1 else None

    missing = []
    heard = {}
    # Each part is at least a cent, as when it is told on the screen.
    if amount is None or amount <= 0 or parts.count < 1 or amount * 100 < parts.count:
        missing.append("amount")
    elif any(any(char.isdigit() for char in word) or word in _SAY_A_NUMBER for word in message.unread()):
        # A number nothing explained, in digits or in words: which one is the price is not chosen.
        missing.append("numbers")
    if account is None:
        # More than one is said by name, for the person to leave one.
        heard["accounts"] = _heard(paid_with)
        missing.append("accounts" if heard["accounts"] else "account")
    if category is None:
        heard["categories"] = _heard(counted_in)
        missing.append("categories" if heard["categories"] else "category")
    if on is None or any(word in _SAY_A_DAY for word in message.unread()):
        # A day said in a way that was not read is not taken for today.
        missing.append("day")
        on = None
    if missing or amount is None or account is None or category is None or on is None:
        return Unclear(tuple(missing), {key: names for key, names in heard.items() if names})

    return Purchase(
        amount=amount.quantize(Decimal("0.01")),
        installments=parts.count,
        account_id=account.id,
        category_id=category.id,
        description=message.rest() or category.name,
        on=on,
    )
