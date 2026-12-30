"""Reading a purchase out of a chat message (ADR 9008)."""
import uuid
from datetime import date
from decimal import Decimal

import pytest

from app.services.whatsapp_purchase_text import Named, Purchase, Unclear, is_purchase, read

TODAY = date(2031, 5, 20)

BLUE = Named(uuid.uuid4(), "Azul", is_card=True)
GREEN = Named(uuid.uuid4(), "Verde", is_card=True)
GREEN_ACCOUNT = Named(uuid.uuid4(), "verde", is_card=False)
WALLET = Named(uuid.uuid4(), "Conta Corrente", is_card=False)
ACCOUNTS = [BLUE, GREEN, GREEN_ACCOUNT, WALLET]

MARKET = Named(uuid.uuid4(), "Mercado")
FOOD = Named(uuid.uuid4(), "Alimentação")
TRANSPORT = Named(uuid.uuid4(), "Transporte")
CARE = Named(uuid.uuid4(), "Cuidados Pessoais")
CATEGORIES = [MARKET, FOOD, TRANSPORT, CARE]


def _read(text: str):
    return read(text, accounts=ACCOUNTS, categories=CATEGORIES, today=TODAY)


@pytest.mark.parametrize("text", ["comprei 10 mercado azul", "Gastei 10", "  PAGUEI 10 no azul", "bought 10"])
def test_recognises_a_purchase_by_its_first_word(text):
    assert is_purchase(text)


@pytest.mark.parametrize("text", ["bom dia", "quanto sobra?", "eu comprei ontem", ""])
def test_leaves_other_messages_alone(text):
    assert not is_purchase(text)


def test_reads_price_place_category_and_card():
    got = _read("comprei 87,40 na Maria Exemplo, mercado, azul")

    assert got == Purchase(
        amount=Decimal("87.40"), installments=1, account_id=BLUE.id, category_id=MARKET.id,
        description="Maria Exemplo", on=TODAY,
    )


@pytest.mark.parametrize(
    ("written", "amount"),
    [
        ("30", "30.00"), ("R$ 30", "30.00"), ("r$30,5", "30.50"), ("29.90", "29.90"),
        ("1.234,56", "1234.56"), ("1.234", "1234.00"), ("45 reais", "45.00"),
    ],
)
def test_reads_money_the_way_people_write_it(written, amount):
    got = _read(f"comprei {written} mercado azul")

    assert isinstance(got, Purchase)
    assert got.amount == Decimal(amount)


@pytest.mark.parametrize("text", [
    "comprei 300 em 3x mercado azul", "comprei 300 3 vezes mercado azul", "comprei 300 em 3 parcelas mercado azul",
    "comprei 3x de 100 mercado azul", "comprei 3 vezes de 100 mercado azul",
    "comprei em 3 parcelas de 100 mercado azul", "comprei 3x de 100 reais mercado azul",
    "comprei 300 em 3x de 100 mercado azul",
])
def test_reads_installments_and_keeps_the_whole_price(text):
    got = _read(text)

    assert isinstance(got, Purchase)
    assert (got.amount, got.installments, got.description) == (Decimal("300.00"), 3, "Mercado")


@pytest.mark.parametrize("text", [
    "comprei 3x 100 mercado azul",  # Each, or the whole?
    "comprei 3 vezes 100 mercado azul",
    "comprei 500 em 3x de 100 mercado azul",  # The two prices disagree.
])
def test_does_not_guess_which_price_is_the_whole(text):
    assert _read(text) == Unclear(("amount",))


def test_ignores_accents_and_case():
    got = _read("COMPREI 20 ALIMENTACAO AZUL lanche")

    assert isinstance(got, Purchase)
    assert (got.category_id, got.description) == (FOOD.id, "lanche")


def test_takes_the_start_of_a_category_name_when_only_one_begins_so():
    got = _read("comprei 50 gasolina transp verde")

    assert isinstance(got, Purchase)
    assert (got.category_id, got.description) == (TRANSPORT.id, "gasolina")


def test_prefers_the_card_when_a_card_and_an_account_share_a_name():
    got = _read("comprei 50 mercado verde")

    assert isinstance(got, Purchase)
    assert got.account_id == GREEN.id


def test_reads_an_account_named_with_two_words():
    got = _read("paguei 50 mercado conta corrente")

    assert isinstance(got, Purchase)
    assert got.account_id == WALLET.id


def test_names_the_purchase_after_its_category_when_nothing_else_is_said():
    got = _read("comprei 12 mercado azul")

    assert isinstance(got, Purchase)
    assert got.description == "Mercado"


def test_drops_the_small_words_around_the_place():
    got = _read("gastei 60 de gasolina no posto, transporte, no cartão azul")

    assert isinstance(got, Purchase)
    assert got.description == "gasolina no posto"


@pytest.mark.parametrize(
    ("said", "day"),
    [("ontem", date(2031, 5, 19)), ("anteontem", date(2031, 5, 18)), ("dia 3", date(2031, 5, 3)),
     ("dia 28", date(2031, 4, 28)), ("12/05", date(2031, 5, 12)), ("30/04", date(2031, 4, 30)),
     ("dia 12/05", date(2031, 5, 12)), ("12/05/2031", date(2031, 5, 12)), ("12/05/31", date(2031, 5, 12)),
     ("hoje", date(2031, 5, 20))],
)
def test_reads_the_day_and_never_dates_a_purchase_ahead(said, day):
    got = _read(f"comprei 10 mercado azul {said}")

    assert isinstance(got, Purchase)
    assert got.on == day
    assert got.description == "Mercado"


@pytest.mark.parametrize(
    ("today", "said"),
    [
        (date(2031, 12, 30), "dia 31"),  # The month before has no 31.
        (date(2031, 12, 30), "31/12"),  # Tomorrow, or a year ago.
        (TODAY, "21/05/2031"),  # Ahead.
        (TODAY, "10/01"),  # Too long ago to be meant.
        (TODAY, "31/02"),
    ],
)
def test_does_not_date_a_purchase_by_a_day_it_cannot_read(today, said):
    got = read(f"comprei 10 mercado azul {said}", accounts=ACCOUNTS, categories=CATEGORIES, today=today)

    assert got == Unclear(("day",))


def test_does_not_choose_between_two_cards_named_in_one_message():
    assert _read("comprei 50 transporte posto azul verde") == Unclear(("account",))


def test_does_not_choose_between_two_categories_named_in_one_message():
    assert _read("comprei 50 mercado loja alimentacao azul") == Unclear(("category",))


def test_says_what_is_missing():
    assert _read("comprei mercado azul") == Unclear(("amount",))
    assert _read("comprei 10 mercado") == Unclear(("account",))
    assert _read("comprei 10 azul") == Unclear(("category",))
    assert _read("comprei 10") == Unclear(("account", "category"))


def test_does_not_guess_between_two_cards_with_the_same_name():
    twin = Named(uuid.uuid4(), "Azul", is_card=True)

    got = read("comprei 10 mercado azul", accounts=[BLUE, twin], categories=CATEGORIES, today=TODAY)

    assert got == Unclear(("account",))


def test_does_not_guess_between_two_categories_that_begin_alike():
    got = read(
        "comprei 10 trans azul", accounts=ACCOUNTS,
        categories=[TRANSPORT, Named(uuid.uuid4(), "Transferências")], today=TODAY,
    )

    assert got == Unclear(("category",))


def test_refuses_a_price_of_zero_and_more_installments_than_cents():
    assert _read("comprei 0 mercado azul") == Unclear(("amount",))
    assert _read("comprei 0,02 em 3x mercado azul") == Unclear(("amount",))
