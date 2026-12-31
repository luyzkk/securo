"""A WhatsApp group as a way in and out (ADR 9008): off unless switched on, a
signed webhook, a purchase told by message, and the leftover sent on a schedule.

The test process sets WHATSAPP_ENABLED (see conftest), so the route is mounted
here; the app without it is imported in a subprocess.
"""
import hashlib
import hmac
import json
import os
import subprocess
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.access_token_scopes import required_scope
from app.core.app_clock import app_today
from app.core.config import get_settings
from app.models.account import Account
from app.models.category import Category
from app.models.transaction import TOLD_KEY, Transaction
from app.models.user import User
from app.models.workspace import Workspace
from app.services import card_bills_service
from app.services import whatsapp_gateway as gateway
from app.services import whatsapp_service
from app.tasks import whatsapp_tasks

URL = "/api/webhooks/whatsapp"
KEY = "synthetic-webhook-key"
GROUP = "120000000000000001@g.us"


@pytest.fixture
def group(test_workspace: Workspace):
    """The instance speaks to one group for one workspace."""
    settings = get_settings()
    names = ("whatsapp_webhook_key", "whatsapp_group_id", "whatsapp_workspace_id", "whatsapp_gateway_url",
             "whatsapp_gateway_api_key", "whatsapp_session", "whatsapp_digest_hours")
    before = {name: getattr(settings, name) for name in names}
    settings.whatsapp_webhook_key = SecretStr(KEY)
    settings.whatsapp_group_id = GROUP
    settings.whatsapp_workspace_id = str(test_workspace.id)
    settings.whatsapp_gateway_url = "http://gateway.test:3000"
    settings.whatsapp_gateway_api_key = SecretStr("synthetic-gateway-key")
    settings.whatsapp_session = "default"
    settings.whatsapp_digest_hours = "8,20"
    yield settings
    for name, value in before.items():
        setattr(settings, name, value)


@pytest_asyncio.fixture
async def card(session: AsyncSession, test_user: User, test_workspace: Workspace) -> Account:
    account = Account(
        user_id=test_user.id, workspace_id=test_workspace.id, name="CARD 1234", display_name="Azul",
        type="credit_card", currency="BRL", balance=Decimal("0"),
    )
    session.add(account)
    await session.commit()
    return account


@pytest_asyncio.fixture
async def market(session: AsyncSession, test_user: User, test_workspace: Workspace) -> Category:
    category = Category(user_id=test_user.id, workspace_id=test_workspace.id, name="Mercado")
    session.add(category)
    await session.commit()
    return category


def _event(text: str = "comprei 50 mercado azul padaria", **changes) -> bytes:
    payload = {
        "id": f"false_{GROUP}_{uuid.uuid4().hex.upper()}", "timestamp": 1900000000, "from": GROUP,
        "fromMe": False, "source": "app", "to": "5500000000000@c.us", "participant": "100000000000001@lid",
        "body": text, "hasMedia": False,
    }
    payload.update(changes.pop("payload", {}))
    event = {"id": "evt_1", "event": "message.any", "session": "default", "payload": payload}
    event.update(changes)
    return json.dumps(event).encode()


def _sign(body: bytes, key: str = KEY) -> str:
    return hmac.new(key.encode(), body, hashlib.sha512).hexdigest()


async def _post(client, body: bytes, signature: str | None = None):
    headers = {"Content-Type": "application/json"}
    if signature is not None:
        headers[gateway.SIGNATURE_HEADER] = signature
    return await client.post(URL, content=body, headers=headers)


async def _told(session: AsyncSession) -> list[Transaction]:
    rows = (await session.execute(select(Transaction).order_by(Transaction.date))).scalars().all()
    return [row for row in rows if isinstance(row.raw_data, dict) and row.raw_data.get(TOLD_KEY)]


# --- The switch --------------------------------------------------------------

_ROUTES_SCRIPT = """
import sys
from app.main import app
from app.worker import celery_app
print(
    "/api/webhooks/whatsapp" in app.openapi()["paths"],
    "app.api.whatsapp_webhook" in sys.modules,
    "whatsapp-leftover-digest" in celery_app.conf.beat_schedule,
)
"""


@pytest.mark.parametrize("flag,on", [("false", False), ("true", True)])
def test_nothing_of_it_exists_unless_switched_on(flag, on):
    """Off, no route, no import and no job (ADR 0004)."""
    result = subprocess.run(
        [sys.executable, "-c", _ROUTES_SCRIPT],
        env={**os.environ, "WHATSAPP_ENABLED": flag},
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split()[-3:] == [str(on)] * 3


def test_no_access_token_opens_the_route():
    assert required_scope("POST", URL) is None


# --- What the gateway sends --------------------------------------------------

def test_the_signature_is_checked_over_the_exact_bytes():
    body = _event()

    assert gateway.signature_is_valid(body, _sign(body), KEY)
    assert not gateway.signature_is_valid(body + b" ", _sign(body), KEY)
    assert not gateway.signature_is_valid(body, _sign(body, "another-key"), KEY)
    assert not gateway.signature_is_valid(body, None, KEY)
    assert not gateway.signature_is_valid(body, "não é uma assinatura", KEY)


def test_an_instance_without_a_key_trusts_no_one():
    body = _event()

    assert not gateway.signature_is_valid(body, _sign(body, ""), "")


def test_reads_a_message_someone_wrote_in_the_group(group):
    got = gateway.parse(_event("comprei 10 mercado azul"), group)

    assert got is not None
    assert got.text == "comprei 10 mercado azul"
    assert got.id.startswith("false_")


def test_reads_what_the_owner_of_the_number_typed_on_the_phone(group):
    assert gateway.parse(_event(payload={"fromMe": True, "source": "app"}), group) is not None


@pytest.mark.parametrize(
    "changes",
    [
        {"payload": {"source": "api", "fromMe": True}},  # What Securo itself sent.
        {"payload": {"body": f"{gateway.MARK} Anotado"}},
        {"payload": {"from": "120000000000000002@g.us"}},  # Another group.
        {"payload": {"from": "5500000000001@c.us"}},  # A private conversation.
        {"payload": {"body": ""}},
        {"payload": {"body": None, "hasMedia": True}},
        {"session": "another"},
        {"event": "message.ack"},
    ],
)
def test_leaves_everything_else_alone(group, changes):
    assert gateway.parse(_event(**changes), group) is None


def test_reads_nothing_until_the_workspace_is_set(group):
    group.whatsapp_workspace_id = ""

    assert gateway.parse(_event(), group) is None


def test_leaves_alone_what_is_not_an_event(group):
    assert gateway.parse(b"not json", group) is None
    assert gateway.parse(b"[]", group) is None


# --- A purchase told by message ----------------------------------------------

@pytest.mark.asyncio
async def test_records_the_purchase_and_says_what_it_understood(session, group, card, market):
    reply = await whatsapp_service.answer(session, "comprei 50 mercado azul padaria")

    [row] = await _told(session)
    assert (row.amount, row.description, row.account_id, row.category_id, row.date) == (
        Decimal("50.00"), "padaria", card.id, market.id, app_today(),
    )
    assert reply is not None and reply.startswith(gateway.MARK)
    assert "padaria" in reply and "R$ 50,00" in reply and "Azul" in reply and "Mercado" in reply


@pytest.mark.asyncio
async def test_records_each_installment(session, group, card, market):
    reply = await whatsapp_service.answer(session, "comprei 300 em 3x mercado azul")

    rows = await _told(session)
    assert [row.amount for row in rows] == [Decimal("100.00")] * 3
    assert reply is not None and "3x" in reply and "R$ 300,00" in reply


@pytest.mark.asyncio
async def test_asks_again_when_something_is_missing_and_stores_nothing(session, group, card, market):
    reply = await whatsapp_service.answer(session, "comprei 50 padaria")

    assert await _told(session) == []
    assert reply is not None and "Azul" in reply and "Mercado" in reply


@pytest.mark.asyncio
async def test_says_which_two_categories_it_read_instead_of_that_none_was_said(
    session, group, card, market, test_user, test_workspace
):
    session.add(Category(user_id=test_user.id, workspace_id=test_workspace.id, name="Lazer"))
    await session.commit()

    reply = await whatsapp_service.answer(session, "comprei 50 lazer mercado azul")

    assert await _told(session) == []
    assert reply is not None and "Lazer e Mercado" in reply
    assert "Faltou dizer a categoria" not in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "comprei 50 mercado azul 31/02", "comprei 3x 100 mercado azul", "comprei 2 pizzas 80 mercado azul",
])
async def test_stores_nothing_when_the_day_or_the_price_cannot_be_read(session, group, card, market, text):
    reply = await whatsapp_service.answer(session, text)

    assert reply is not None and reply.startswith(gateway.MARK)
    assert await _told(session) == []


@pytest.mark.asyncio
async def test_does_not_offer_what_cannot_take_a_purchase(session, group, card, market, test_user, test_workspace):
    session.add_all([
        Account(user_id=test_user.id, workspace_id=test_workspace.id, name="Fechada", type="credit_card",
                currency="BRL", balance=Decimal("0"), is_closed=True),
        Account(user_id=test_user.id, workspace_id=test_workspace.id, name="Financiamento", type="loan",
                currency="BRL", balance=Decimal("0")),
        Category(user_id=test_user.id, workspace_id=test_workspace.id, name="Entre contas", treat_as_transfer=True),
        Category(user_id=test_user.id, workspace_id=test_workspace.id, name="Escondida", is_hidden=True),
    ])
    await session.commit()

    reply = await whatsapp_service.answer(session, "comprei 50")

    assert reply is not None
    for name in ("Fechada", "Financiamento", "Entre contas", "Escondida"):
        assert name not in reply


def _charge(test_user, test_workspace, card, number: int = 1) -> Transaction:
    return Transaction(
        user_id=test_user.id, workspace_id=test_workspace.id, account_id=card.id, description=f"STORE {number}",
        amount=Decimal("50.00"), currency="BRL", date=app_today(), type="debit", source="sync",
        external_id=f"bank-{number}", status="posted",
    )


async def _descriptions(session) -> list[str]:
    session.expire_all()
    return sorted(row.description for row in (await session.execute(select(Transaction))).scalars())


@pytest.mark.asyncio
async def test_asks_before_naming_a_charge_the_bank_already_brought(
    session, group, card, market, test_user, test_workspace
):
    session.add(_charge(test_user, test_workspace, card))
    await session.commit()

    reply = await whatsapp_service.answer(session, "comprei 50 mercado azul padaria")

    # Nothing is renamed and nothing is stored until the person says which it is.
    assert await _descriptions(session) == ["STORE 1"]
    assert reply is not None and "STORE 1" in reply and "1" in reply


@pytest.mark.asyncio
async def test_names_the_charge_the_person_picks_instead_of_counting_twice(
    session, group, card, market, test_user, test_workspace
):
    session.add_all([_charge(test_user, test_workspace, card, 1), _charge(test_user, test_workspace, card, 2)])
    await session.commit()
    market_id = market.id
    asked = await whatsapp_service.answer(session, "comprei 50 mercado azul padaria")
    assert asked is not None
    # The charge the question lists second, whichever it is.
    second = next(line for line in asked.splitlines() if line.startswith("2)"))[-1]

    reply = await whatsapp_service.answer(session, "2")

    kept = "STORE 1" if second == "2" else "STORE 2"
    assert await _descriptions(session) == [kept, "padaria"]
    named = (await session.execute(select(Transaction).where(Transaction.description == "padaria"))).scalar_one()
    assert (named.external_id, named.category_id) == (f"bank-{second}", market_id)
    assert reply is not None and "padaria" in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("word", ["outra", "Nova", "another"])
async def test_records_another_purchase_when_the_person_says_it_is_not_that_charge(
    session, group, card, market, test_user, test_workspace, word
):
    session.add(_charge(test_user, test_workspace, card))
    await session.commit()
    await whatsapp_service.answer(session, "comprei 50 mercado azul padaria")

    reply = await whatsapp_service.answer(session, word)

    assert await _descriptions(session) == ["STORE 1", "padaria"]
    assert reply is not None and "padaria" in reply


@pytest.mark.asyncio
async def test_says_how_to_go_on_when_the_charge_picked_is_no_longer_there(
    session, group, card, market, test_user, test_workspace
):
    charge = _charge(test_user, test_workspace, card)
    session.add(charge)
    await session.commit()
    await whatsapp_service.answer(session, "comprei 50 mercado azul padaria")
    # Set aside on the screen meanwhile.
    charge.is_ignored = True
    await session.commit()

    reply = await whatsapp_service.answer(session, "1")

    assert reply is not None and reply != whatsapp_service.failed("pt") and "outra" in reply
    # The question stays open, to be answered with what it says.
    assert await whatsapp_service.answer(session, "outra") is not None
    assert await _descriptions(session) == ["STORE 1", "padaria"]


@pytest.mark.asyncio
async def test_a_message_delivered_late_counts_on_the_day_it_was_written(session, group, card, market):
    written = datetime.now(timezone.utc) - timedelta(days=3)

    await whatsapp_service.answer(session, "comprei 50 mercado azul padaria", at=written)

    [row] = await _told(session)
    assert row.date == written.astimezone(ZoneInfo("America/Sao_Paulo")).date() or row.date == written.date()
    assert row.date < app_today()


@pytest.mark.asyncio
@pytest.mark.parametrize("off", [timedelta(days=-2), timedelta(days=400)])
async def test_a_time_that_cannot_be_when_it_was_written_is_not_used(session, group, card, market, off):
    await whatsapp_service.answer(
        session, "comprei 50 mercado azul padaria", at=datetime.now(timezone.utc) - off,
    )

    [row] = await _told(session)
    assert row.date == app_today()


def _written(group, stamp) -> datetime | None:
    incoming = gateway.parse(_event(payload={"timestamp": stamp}), group)
    assert incoming is not None
    return incoming.at


def test_reads_when_the_message_was_written(group):
    at = datetime(2030, 3, 17, 17, 46, 40, tzinfo=timezone.utc)

    assert _written(group, 1900000000) == at
    assert _written(group, 1900000000000) == at
    for missing in (None, "soon", -5, True):
        assert _written(group, missing) is None


@pytest.mark.asyncio
async def test_a_choice_is_answered_once(session, group, card, market, test_user, test_workspace):
    session.add(_charge(test_user, test_workspace, card))
    await session.commit()
    await whatsapp_service.answer(session, "comprei 50 mercado azul padaria")
    await whatsapp_service.answer(session, "outra")

    assert await whatsapp_service.answer(session, "outra") is None
    assert await whatsapp_service.answer(session, "1") is None
    assert await _descriptions(session) == ["STORE 1", "padaria"]


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["3", "0", "sim", "1 e 2"])
async def test_does_not_take_as_a_choice_what_is_not_one(
    session, group, card, market, test_user, test_workspace, text
):
    session.add_all([_charge(test_user, test_workspace, card, 1), _charge(test_user, test_workspace, card, 2)])
    await session.commit()
    await whatsapp_service.answer(session, "comprei 50 mercado azul padaria")

    assert await whatsapp_service.answer(session, text) is None
    assert await _descriptions(session) == ["STORE 1", "STORE 2"]


@pytest.mark.asyncio
async def test_a_choice_left_unanswered_expires(session, group, card, market, test_user, test_workspace):
    session.add(_charge(test_user, test_workspace, card))
    await session.commit()
    await whatsapp_service.answer(session, "comprei 50 mercado azul padaria")

    later = datetime.now(timezone.utc) + whatsapp_service.CHOICE_LASTS + whatsapp_service.CHOICE_LASTS
    with patch.object(whatsapp_service, "_now", return_value=later):
        assert await whatsapp_service.answer(session, "outra") is None
    assert await _descriptions(session) == ["STORE 1"]


@pytest.mark.asyncio
async def test_a_number_with_no_choice_waiting_is_not_for_it(session, group, card, market):
    assert await whatsapp_service.answer(session, "1") is None
    assert await whatsapp_service.answer(session, "outra") is None


@pytest.mark.asyncio
async def test_says_it_recorded_even_when_the_leftover_cannot_be_read(session, group, card, market):
    with patch.object(
        whatsapp_service.month_leftover_service, "month_leftover", AsyncMock(side_effect=RuntimeError("synthetic"))
    ):
        reply = await whatsapp_service.answer(session, "comprei 50 mercado azul padaria")

    # The purchase is stored: saying it failed would have the person tell it again.
    assert await _descriptions(session) == ["padaria"]
    assert reply is not None and reply != whatsapp_service.failed("pt") and "padaria" in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["bom dia", "quem pagou a luz?", ""])
async def test_says_nothing_to_a_message_that_is_not_for_it(session, group, card, market, text):
    assert await whatsapp_service.answer(session, text) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["sobra", "Saldo", "sobra?"])
async def test_tells_the_leftover_when_asked(session, group, card, market, text):
    reply = await whatsapp_service.answer(session, text)

    assert reply is not None and reply.startswith(gateway.MARK)
    assert whatsapp_service.month_name(app_today(), "pt-BR").capitalize() in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["faturas", "Fatura", "faturas?"])
async def test_tells_each_cards_bills_when_asked(session, group, card, market, text):
    card.statement_close_day, card.payment_due_day = 3, 10
    await session.commit()
    [listed] = await card_bills_service.card_bills(session, card.workspace_id)
    first = listed.bills[0]
    session.add(Transaction(
        user_id=card.user_id, workspace_id=card.workspace_id, account_id=card.id, description="Shop",
        amount=Decimal("80"), currency="BRL", date=app_today() - timedelta(days=1), effective_date=first.due,
        type="debit", source="sync",
    ))
    await session.commit()

    reply = await whatsapp_service.answer(session, text)

    assert reply is not None and reply.startswith(gateway.MARK)
    lines = reply.splitlines()
    assert "Azul" in lines
    assert any(first.due.strftime("%d/%m") in line and "R$ 80,00" in line for line in lines)
    assert any(line.endswith((app_today() - timedelta(days=1)).strftime("%d/%m")) for line in lines)
    assert "pagamento antecipado" in lines[-1]
    assert len([line for line in lines if "R$" in line]) == len(listed.bills)


@pytest.mark.asyncio
async def test_the_bills_say_what_the_bank_published_beside_what_is_counted(session, group, card, market):
    from app.models.credit_card_bill import CreditCardBill

    card.statement_close_day, card.payment_due_day = 3, 10
    await session.commit()
    [listed] = await card_bills_service.card_bills(session, card.workspace_id)
    session.add(CreditCardBill(
        user_id=card.user_id, workspace_id=card.workspace_id, account_id=card.id, external_id="bill-1",
        due_date=listed.bills[0].due, total_amount=Decimal("85.50"), currency="BRL",
    ))
    await session.commit()

    reply = await whatsapp_service.answer(session, "faturas")

    assert reply is not None and "R$ 85,50" in reply


@pytest.mark.asyncio
async def test_the_bills_say_when_the_bank_was_last_read_in_the_workspaces_time(session, group, card, market):
    from app.models.bank_connection import BankConnection

    connection = BankConnection(
        user_id=card.user_id, workspace_id=card.workspace_id, provider="test", external_id="conn-1",
        institution_name="Bank", status="active", last_sync_at=datetime(2031, 12, 30, 22, 15, tzinfo=timezone.utc),
    )
    session.add(connection)
    await session.flush()
    card.connection_id, card.statement_close_day, card.payment_due_day = connection.id, 3, 10
    await session.commit()

    with patch.object(whatsapp_service, "get_workspace_timezone", AsyncMock(return_value=ZoneInfo("America/Sao_Paulo"))):
        reply = await whatsapp_service.answer(session, "faturas")

    assert reply is not None and "30/12 19:15" in reply


@pytest.mark.asyncio
async def test_the_bills_ask_for_the_days_of_a_card_without_them_and_say_when_there_is_no_card(
    session, group, card, market,
):
    without_days = await whatsapp_service.answer(session, "faturas")
    card.is_closed = True
    await session.commit()
    without_cards = await whatsapp_service.answer(session, "faturas")

    assert without_days is not None and "Azul" in without_days and "R$" not in without_days
    assert without_cards is not None and "Azul" not in without_cards
    assert without_days != without_cards


@pytest.mark.asyncio
async def test_the_leftover_counts_a_purchase_just_told(session, group, card, market):
    before = await whatsapp_service.digest(session)

    await whatsapp_service.answer(session, "comprei 50 mercado azul")

    assert await whatsapp_service.digest(session) != before


@pytest.mark.asyncio
async def test_explains_itself(session, group, card, market):
    reply = await whatsapp_service.answer(session, "ajuda")

    assert reply is not None and "comprei" in reply


def test_writes_money_and_months_in_the_persons_language():
    assert whatsapp_service.money(Decimal("1234.5"), "BRL", "pt-BR") == "R$ 1.234,50"
    assert whatsapp_service.money(Decimal("-1234.5"), "BRL", "pt-BR") == "-R$ 1.234,50"
    assert whatsapp_service.money(Decimal("1234.5"), "USD", "en") == "USD 1,234.50"
    assert whatsapp_service.month_name(date(2031, 3, 1), "pt-BR") == "março"
    assert whatsapp_service.month_name(date(2031, 3, 1), "en") == "March"


# --- The webhook -------------------------------------------------------------

@pytest.mark.asyncio
async def test_refuses_a_message_that_is_not_signed(client, group):
    body = _event()

    assert (await _post(client, body)).status_code == 401
    assert (await _post(client, body, _sign(body, "another-key"))).status_code == 401


@pytest.mark.asyncio
async def test_records_and_answers_in_the_group(client, session, group, card, market):
    body = _event("comprei 50 mercado azul padaria")
    with patch.object(gateway, "send_text", AsyncMock()) as send:
        response = await _post(client, body, _sign(body))

    assert response.status_code == 200
    assert len(await _told(session)) == 1
    [call] = send.await_args_list
    assert "padaria" in call.args[0]
    assert call.kwargs["reply_to"] == json.loads(body)["payload"]["id"]


@pytest.mark.asyncio
async def test_a_message_delivered_twice_is_recorded_once(client, session, group, card, market):
    body = _event("comprei 50 mercado azul padaria")
    with patch.object(gateway, "send_text", AsyncMock()) as send:
        await _post(client, body, _sign(body))
        again = await _post(client, body, _sign(body))

    assert again.status_code == 200
    assert len(await _told(session)) == 1
    assert send.await_count == 1


@pytest.mark.asyncio
async def test_answers_nothing_to_other_events(client, session, group, card, market):
    body = _event("bom dia")
    with patch.object(gateway, "send_text", AsyncMock()) as send:
        response = await _post(client, body, _sign(body))

    assert response.status_code == 200
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_says_so_in_the_group_when_it_could_not_record(client, session, group, card, market, caplog):
    body = _event("comprei 50 mercado azul padaria")
    with (
        patch.object(gateway, "send_text", AsyncMock()) as send,
        patch.object(
            whatsapp_service, "answer", AsyncMock(side_effect=RuntimeError("carries what was said: padaria"))
        ),
    ):
        response = await _post(client, body, _sign(body))

    # An error may carry what was written: only its kind goes to the log.
    assert "RuntimeError" in caplog.text and "padaria" not in caplog.text

    # Answered, so the gateway does not send it again and record it twice.
    assert response.status_code == 200
    [call] = send.await_args_list
    assert call.args[0].startswith(gateway.MARK)
    assert await _told(session) == []


@pytest.mark.asyncio
async def test_a_reply_that_could_not_be_sent_does_not_undo_the_purchase(client, session, group, card, market):
    body = _event("comprei 50 mercado azul padaria")
    with patch.object(gateway, "send_text", AsyncMock(side_effect=gateway.GatewayError("down"))):
        response = await _post(client, body, _sign(body))

    assert response.status_code == 200
    assert len(await _told(session)) == 1


# --- Sending -----------------------------------------------------------------

@pytest.mark.asyncio
async def test_sends_to_the_group_through_the_gateway(group):
    sent = {}

    class _Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, *, headers, json):
            sent.update(url=url, headers=headers, json=json)

            class _Response:
                status_code = 201

            return _Response()

    with patch.object(gateway.httpx, "AsyncClient", _Client):
        await gateway.send_text(f"{gateway.MARK} oi", reply_to="false_x_Y")

    assert sent["url"] == "http://gateway.test:3000/api/sendText"
    assert sent["headers"]["X-Api-Key"] == "synthetic-gateway-key"
    assert sent["json"] == {"session": "default", "chatId": GROUP, "text": f"{gateway.MARK} oi", "reply_to": "false_x_Y"}


# --- The leftover on a schedule ----------------------------------------------

SAO_PAULO = ZoneInfo("America/Sao_Paulo")


@pytest.mark.parametrize(
    ("hours", "at", "slot"),
    [
        ("8,20", datetime(2031, 5, 20, 8, 0, tzinfo=SAO_PAULO), "2031-05-20T08"),
        ("8,20", datetime(2031, 5, 20, 8, 59, tzinfo=SAO_PAULO), "2031-05-20T08"),
        ("8,20", datetime(2031, 5, 20, 20, 5, tzinfo=SAO_PAULO), "2031-05-20T20"),
        ("8,20", datetime(2031, 5, 20, 9, 0, tzinfo=SAO_PAULO), None),
        (" 7 , x, 31", datetime(2031, 5, 20, 7, 0, tzinfo=SAO_PAULO), "2031-05-20T07"),
        ("", datetime(2031, 5, 20, 8, 0, tzinfo=SAO_PAULO), None),
    ],
)
def test_knows_the_hours_it_is_due(hours, at, slot):
    assert whatsapp_tasks.slot_due(hours, at) == slot


@pytest.mark.asyncio
async def test_sends_the_leftover_once_for_each_hour_it_is_due(session, group, card, market):
    at = datetime(2031, 5, 20, 11, 0, tzinfo=timezone.utc)  # 08:00 in São Paulo.
    with (
        patch.object(gateway, "send_text", AsyncMock()) as send,
        patch.object(whatsapp_tasks, "_local_now", AsyncMock(return_value=at.astimezone(SAO_PAULO))),
    ):
        assert await whatsapp_tasks.send_digest_if_due(session) is True
        assert await whatsapp_tasks.send_digest_if_due(session) is False

    assert send.await_count == 1
    assert send.await_args is not None
    assert send.await_args.args[0].startswith(gateway.MARK)


@pytest.mark.asyncio
async def test_sends_nothing_outside_those_hours(session, group, card, market):
    at = datetime(2031, 5, 20, 9, 0, tzinfo=SAO_PAULO)
    with (
        patch.object(gateway, "send_text", AsyncMock()) as send,
        patch.object(whatsapp_tasks, "_local_now", AsyncMock(return_value=at)),
    ):
        assert await whatsapp_tasks.send_digest_if_due(session) is False

    send.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("unset", ["whatsapp_workspace_id", "whatsapp_group_id"])
async def test_does_nothing_until_the_group_and_the_workspace_are_set(group, unset):
    setattr(group, unset, "")

    with patch.object(whatsapp_tasks, "create_async_engine", side_effect=AssertionError("not reached")):
        assert await whatsapp_tasks._run() is False


@pytest.mark.asyncio
async def test_tries_again_the_same_hour_when_the_gateway_was_down(session, group, card, market):
    at = datetime(2031, 5, 20, 8, 0, tzinfo=SAO_PAULO)
    with patch.object(whatsapp_tasks, "_local_now", AsyncMock(return_value=at)):
        with patch.object(gateway, "send_text", AsyncMock(side_effect=gateway.GatewayError("down"))):
            with pytest.raises(gateway.GatewayError):
                await whatsapp_tasks.send_digest_if_due(session)
        with patch.object(gateway, "send_text", AsyncMock()) as send:
            assert await whatsapp_tasks.send_digest_if_due(session) is True

    assert send.await_count == 1


