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
#: A category whose name begins with the name of a way of paying.
PENDING = Named(uuid.uuid4(), "Fintech a identificar")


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
    "comprei 3 x de 100 mercado azul", "comprei 300 em 3 x mercado azul",
    "comprei 3 prestações de 100 mercado azul", "comprei 300 parcelado em 3 mercado azul",
    "comprei 300 parcelado em 3 vezes mercado azul", "comprei 300 dividido em 3x mercado azul",
    "comprei 300 em três vezes mercado azul", "comprei 300 em tres parcelas mercado azul",
    "comprei 300 parcelado em três mercado azul", "comprei três vezes de 100 mercado azul",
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
     ("hoje", date(2031, 5, 20)), ("dia 12 de maio", date(2031, 5, 12)), ("12 de maio", date(2031, 5, 12)),
     ("3 de março", date(2031, 3, 3)), ("dia 30 de abril", date(2031, 4, 30)), ("12 May", date(2031, 5, 12))],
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
        (TODAY, "dia 28 de novembro"),  # Half a year back.
        (TODAY, "25 de maio"),  # Ahead.
        (TODAY, "31 de abril"),
    ],
)
def test_does_not_date_a_purchase_by_a_day_it_cannot_read(today, said):
    got = read(f"comprei 10 mercado azul {said}", accounts=ACCOUNTS, categories=CATEGORIES, today=today)

    assert got == Unclear(("day",))


def test_does_not_choose_between_two_cards_named_in_one_message():
    assert _read("comprei 50 transporte posto azul verde") == Unclear(("accounts",), {"accounts": ("Azul", "Verde")})


def test_does_not_choose_between_two_categories_named_in_one_message():
    assert _read("comprei 50 mercado loja alimentacao azul") == Unclear(
        ("categories",), {"categories": ("Mercado", "Alimentação")}
    )


def test_takes_the_category_said_alone_between_commas_over_one_in_the_name_of_the_place():
    got = _read("comprei 22,5 mercado exemplo, alimentação, azul")

    assert isinstance(got, Purchase)
    assert (got.amount, got.category_id, got.description) == (Decimal("22.50"), FOOD.id, "mercado exemplo")


def test_does_not_choose_between_a_category_alone_with_the_verb_and_one_alone_later():
    assert _read("comprei 50 mercado, alimentação, azul") == Unclear(
        ("categories",), {"categories": ("Mercado", "Alimentação")}
    )


@pytest.mark.parametrize("text", [
    "comprei 50 no mercado, alimentação no azul", "comprei 50 no mercado, alimentação no cartão azul",
    "comprei 50 mercado, alimentação azul",
])
def test_a_category_beside_the_card_is_as_alone_as_one_beside_the_verb(text):
    assert _read(text) == Unclear(("categories",), {"categories": ("Mercado", "Alimentação")})


@pytest.mark.parametrize("text,description", [
    ("comprei 80 alimentação, azul, pela fintech", "fintech"),
    ("comprei 80 alimentação, azul, transp", "transp"),
])
def test_a_word_that_only_begins_a_category_does_not_outrank_one_named_in_full_alone(text, description):
    got = read(text, accounts=ACCOUNTS, categories=CATEGORIES + [PENDING], today=TODAY)

    assert isinstance(got, Purchase)
    assert (got.category_id, got.description) == (FOOD.id, description)


@pytest.mark.parametrize("text,heard", [
    ("comprei 50 mercado exemplo, azul, pela fintech", ("Mercado", "Fintech a identificar")),
    ("comprei 50 mercado exemplo, azul, com a fintech", ("Mercado", "Fintech a identificar")),
    ("comprei 50 mercado exemplo, transp, azul", ("Mercado", "Transporte")),
])
def test_a_word_that_only_begins_a_category_does_not_outrank_one_in_the_name_of_the_place(text, heard):
    got = read(text, accounts=ACCOUNTS, categories=CATEGORIES + [PENDING], today=TODAY)

    assert got == Unclear(("categories",), {"categories": heard})


@pytest.mark.parametrize("text,category", [
    ("comprei 50 na padaria usando o azul em alimentação", FOOD),
    ("comprei 50 usando o cartão azul na categoria mercado", MARKET),
    ("comprei 50 usando fintech mercado azul", MARKET),
])
def test_a_category_named_in_full_after_how_it_was_paid_is_still_the_category(text, category):
    got = read(text, accounts=ACCOUNTS, categories=CATEGORIES + [PENDING], today=TODAY)

    assert isinstance(got, Purchase) and got.category_id == category.id


@pytest.mark.parametrize("text", [
    "comprei 50 no mercado, azul, categoria alimentação", "comprei 50 no mercado, azul, alimentação mesmo",
])
def test_a_category_alone_with_the_verb_does_not_win_over_one_said_later_among_other_words(text):
    assert _read(text) == Unclear(("categories",), {"categories": ("Mercado", "Alimentação")})


def test_a_category_said_after_the_comma_is_the_one_whatever_stands_beside_it():
    got = read(
        "comprei 50 mercado exemplo, alimentação usando fintech, azul", accounts=ACCOUNTS,
        categories=CATEGORIES + [PENDING], today=TODAY,
    )

    assert isinstance(got, Purchase)
    assert (got.category_id, got.description) == (FOOD.id, "mercado exemplo usando fintech")


def test_takes_the_category_said_alone_when_it_is_also_said_among_other_words():
    got = _read("comprei 50 farmácia, coisa de transporte urgente, transporte, azul")

    assert isinstance(got, Purchase)
    assert (got.category_id, got.description) == (TRANSPORT.id, "farmácia coisa de transporte urgente")


def test_keeps_the_word_of_the_card_in_the_name_of_the_place():
    got = _read("comprei 50 posto azul, transporte, azul")

    assert isinstance(got, Purchase)
    assert (got.account_id, got.category_id, got.description) == (BLUE.id, TRANSPORT.id, "posto azul")


def test_an_account_and_a_category_of_one_name_are_each_read_once():
    food_card = Named(uuid.uuid4(), "Alimentação", is_card=True)

    got = read("comprei 50 padaria, alimentação, alimentação", accounts=ACCOUNTS + [food_card], categories=CATEGORIES, today=TODAY)
    two = read("comprei 50 mercado, alimentação, alimentação", accounts=ACCOUNTS + [food_card], categories=CATEGORIES, today=TODAY)

    assert isinstance(got, Purchase)
    assert (got.account_id, got.category_id, got.description) == (food_card.id, FOOD.id, "padaria")
    assert two == Unclear(("categories",), {"categories": ("Mercado", "Alimentação")})


def test_keeps_the_word_of_the_category_in_the_name_of_the_place_when_it_is_also_said_alone():
    got = _read("comprei 22,5 mercado exemplo, mercado, azul")

    assert isinstance(got, Purchase)
    assert (got.category_id, got.description) == (MARKET.id, "mercado exemplo")


def test_does_not_choose_between_two_categories_each_alone_between_commas():
    assert _read("comprei 50 loja, mercado, alimentação, azul") == Unclear(
        ("categories",), {"categories": ("Mercado", "Alimentação")}
    )


@pytest.mark.parametrize("through", ["usando", "usando a", "usando a carteira", "using"])
def test_does_not_take_how_it_was_paid_for_the_category(through):
    categories = CATEGORIES + [PENDING]

    named = read(f"comprei 22,5 mercado exemplo, azul {through} fintech", accounts=ACCOUNTS, categories=categories, today=TODAY)
    alone = read(f"comprei 22,5 mercado exemplo, alimentação, azul {through} fintech", accounts=ACCOUNTS, categories=categories, today=TODAY)
    none = read(f"comprei 22,5 exemplo, azul {through} fintech", accounts=ACCOUNTS, categories=categories, today=TODAY)

    assert isinstance(named, Purchase) and named.category_id == MARKET.id
    assert isinstance(alone, Purchase) and alone.category_id == FOOD.id
    assert alone.description.startswith("mercado exemplo")
    assert none == Unclear(("category",))


@pytest.mark.parametrize("text", [
    "comprei 50 mercado exemplo usando o cartão, alimentação, azul",
    "comprei 50 mercado exemplo, azul usando o cartão, alimentação",
    "comprei 50 mercado exemplo, azul, usando cartão, alimentação",
])
def test_how_it_was_paid_ends_at_the_comma(text):
    got = _read(text)

    assert isinstance(got, Purchase)
    assert (got.category_id, got.description) == (FOOD.id, "mercado exemplo")


def test_keeps_a_place_named_via_something():
    got = _read("comprei 30 Via Sul, transporte, azul")

    assert isinstance(got, Purchase)
    assert (got.category_id, got.description) == (TRANSPORT.id, "Via Sul")


def test_takes_a_category_named_by_how_it_begins_when_it_is_not_how_it_was_paid():
    got = read("comprei 22,5 exemplo, fintech, azul", accounts=ACCOUNTS, categories=CATEGORIES + [PENDING], today=TODAY)

    assert isinstance(got, Purchase)
    assert (got.category_id, got.description) == (PENDING.id, "exemplo")


def test_names_the_purchase_by_how_it_was_paid_when_nothing_else_does():
    got = read(
        "comprei 22,5 alimentação, azul usando fintech", accounts=ACCOUNTS, categories=CATEGORIES + [PENDING],
        today=TODAY,
    )

    assert isinstance(got, Purchase)
    assert (got.category_id, got.description) == (FOOD.id, "fintech")


@pytest.mark.parametrize("text", [
    "comprei 2 pizzas 80 mercado azul",
    "comprei 50 mercado azul loja 7",
    "comprei 2k mercado azul",
    "comprei 1/2 kg de carne 30 mercado azul",
])
def test_does_not_choose_which_number_is_the_price(text):
    got = _read(text)

    assert isinstance(got, Unclear) and set(got.missing) <= {"amount", "numbers", "day"}


@pytest.mark.parametrize("text", [
    "comprei tv por mil e 500 mercado azul",
    "comprei 2 mil e quinhentos na loja mercado azul",
    "gastei 50 reais e noventa centavos mercado azul",
    "comprei uma tv de mil e 200 mercado azul",
    "comprei 2 camisas por cinquenta reais mercado azul",
    "comprei 300 parcelado na loja mercado azul",
    "comprei 300 em vinte vezes mercado azul",
    "comprei 300 em algumas parcelas mercado azul",
    "comprei 10 e meio mercado azul",
])
def test_stores_nothing_when_a_number_is_said_in_words_it_does_not_read(text):
    got = _read(text)

    assert isinstance(got, Unclear) and "numbers" in got.missing or got == Unclear(("amount",))


@pytest.mark.parametrize("said", [
    "semana passada", "na sexta", "sábado", "amanhã", "dia 28 do mês passado", "mês passado", "tomorrow",
    "last friday",
])
def test_stores_nothing_when_a_day_is_said_in_words_it_does_not_read(said):
    assert _read(f"comprei 45 mercado azul {said}") == Unclear(("day",))


@pytest.mark.parametrize(("said", "day"), [
    ("dia 1º", date(2031, 5, 1)), ("dia primeiro", date(2031, 5, 1)), ("1º de maio", date(2031, 5, 1)),
])
def test_reads_the_first_of_the_month_as_it_is_written(said, day):
    got = _read(f"comprei 45 mercado azul {said}")

    assert isinstance(got, Purchase) and got.on == day


def test_an_article_is_not_a_number():
    got = _read("comprei uma pizza 30 mercado azul")

    assert isinstance(got, Purchase)
    assert (got.amount, got.description) == (Decimal("30.00"), "pizza")


@pytest.mark.parametrize(("text", "amount"), [
    ("comprei 1,5 mil mercado azul", "1500.00"), ("comprei 2 mil reais mercado azul", "2000.00"),
])
def test_reads_thousands_said_in_a_word(text, amount):
    got = _read(text)

    assert isinstance(got, Purchase)
    assert (got.amount, got.description) == (Decimal(amount), "Mercado")


def test_a_number_in_an_accounts_name_is_not_the_price():
    plain, numbered = Named(uuid.uuid4(), "Roxo", is_card=True), Named(uuid.uuid4(), "Roxo 4321", is_card=True)

    got = read("comprei mercado roxo 4321 50", accounts=[plain, numbered], categories=CATEGORIES, today=TODAY)

    assert isinstance(got, Purchase)
    assert (got.amount, got.account_id) == (Decimal("50.00"), numbered.id)


def test_does_not_choose_between_two_categories_named_by_how_they_begin():
    assert _read("comprei 50 azul transp alimen") == Unclear(
        ("categories",), {"categories": ("Transporte", "Alimentação")}
    )
    assert _read("comprei 50 azul mercado transp") == Unclear(
        ("categories",), {"categories": ("Mercado", "Transporte")}
    )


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

    assert got == Unclear(("categories",), {"categories": ("Transporte", "Transferências")})


def test_does_not_guess_between_two_categories_with_the_same_name():
    twin = Named(uuid.uuid4(), "Mercado")

    got = read("comprei 10 mercado azul", accounts=ACCOUNTS, categories=CATEGORIES + [twin], today=TODAY)

    assert got == Unclear(("category",))


def test_refuses_a_price_of_zero_and_more_installments_than_cents():
    assert _read("comprei 0 mercado azul") == Unclear(("amount",))
    assert _read("comprei 0,02 em 3x mercado azul") == Unclear(("amount",))
