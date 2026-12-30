"""The gateway that holds the WhatsApp session (ADR 9008).

Securo never speaks WhatsApp: a self-hosted gateway (WAHA) does, on the same
private network. This is all Securo knows of it: the one request that sends a
text to the group, and how to tell that an event came from it and is a message
written in that group by a person.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from app.core.config import Settings, get_settings

#: The gateway signs the raw body with HMAC-SHA512, in hex.
SIGNATURE_HEADER = "X-Webhook-Hmac"
#: Opens every message Securo writes. With the person's own number the group
#: shows them as written by that person, and this is how to tell them apart.
MARK = "🤖"
_EVENTS = {"message", "message.any"}
_TIMEOUT = 20.0


class GatewayError(RuntimeError):
    """The gateway could not be reached or refused the message."""


@dataclass(frozen=True)
class Incoming:
    id: str
    text: str
    #: When it was written, as the gateway tells it.
    at: Optional[datetime] = None


def _written_at(stamp: Any) -> Optional[datetime]:
    """Seconds since 1970, or thousandths of them."""
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or stamp <= 0:
        return None
    try:
        return datetime.fromtimestamp(stamp / 1000 if stamp > 10**11 else stamp, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def signature_is_valid(raw_body: bytes, signature: Optional[str], key: str) -> bool:
    if not key or not signature:
        return False
    expected = hmac.new(key.encode(), raw_body, hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.strip().lower().encode())


def parse(raw_body: bytes, settings: Settings) -> Optional[Incoming]:
    """The message a person wrote in the group, or nothing.

    The owner of the number is a person too: what they type on the phone comes
    as their own message. What Securo sent comes back the same way, told apart
    by where it was sent from and by how it begins."""
    try:
        event: Any = json.loads(raw_body)
    except ValueError:
        return None
    if not isinstance(event, dict) or event.get("event") not in _EVENTS:
        return None
    if event.get("session") != settings.whatsapp_session:
        return None
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return None
    # Switched on before the group and its workspace are set: nothing is read yet.
    if not settings.whatsapp_group_id or not settings.whatsapp_workspace_id:
        return None
    if payload.get("from") != settings.whatsapp_group_id:
        return None
    if payload.get("source") == "api":
        return None
    message_id, text = payload.get("id"), payload.get("body")
    if not isinstance(message_id, str) or not message_id or not isinstance(text, str):
        return None
    text = text.strip()
    if not text or text.startswith(MARK):
        return None
    return Incoming(id=message_id, text=text, at=_written_at(payload.get("timestamp")))


async def send_text(text: str, *, reply_to: Optional[str] = None) -> None:
    """Write in the group. Raises `GatewayError` when it did not go."""
    settings = get_settings()
    body: dict[str, Any] = {
        "session": settings.whatsapp_session,
        "chatId": settings.whatsapp_group_id,
        "text": text,
    }
    if reply_to:
        body["reply_to"] = reply_to
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            response = await client.post(
                f"{settings.whatsapp_gateway_url.rstrip('/')}/api/sendText",
                headers={"X-Api-Key": settings.whatsapp_gateway_api_key.get_secret_value()},
                json=body,
            )
    except httpx.HTTPError as exc:
        raise GatewayError(type(exc).__name__) from exc
    if response.status_code >= 400:
        raise GatewayError(f"status {response.status_code}")
