"""What the WhatsApp gateway sends, signed instead of signed in (ADR 9008).

Imported and mounted only with WHATSAPP_ENABLED (ADR 0004).
"""
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_async_session
from app.core.rate_limit import RateLimiter
from app.services import whatsapp_gateway as gateway
from app.services import whatsapp_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])

# The gateway sends every event of the account it holds, the group's or not:
# the ceiling is there for a flood, not for a busy day.
whatsapp_webhook_rate_limit = RateLimiter(
    max_requests=600, window_seconds=60, scope="whatsapp_webhook", unavailable_status=503
)


@router.post("/whatsapp", dependencies=[Depends(whatsapp_webhook_rate_limit)])
async def whatsapp_webhook(
    request: Request,
    session: AsyncSession = Depends(get_async_session),
) -> Response:
    # The signature covers the bytes as they arrived: nothing is parsed before
    # it is checked.
    raw_body = await request.body()
    settings = get_settings()
    if not gateway.signature_is_valid(
        raw_body,
        request.headers.get(gateway.SIGNATURE_HEADER),
        settings.whatsapp_webhook_key.get_secret_value(),
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid signature")

    incoming = gateway.parse(raw_body, settings)
    # A message is handled once: the gateway sends it again when an answer is slow.
    if incoming is None or not await whatsapp_service.first_time(session, incoming.id):
        return Response(status_code=status.HTTP_200_OK)

    try:
        reply = await whatsapp_service.answer(session, incoming.text, at=incoming.at)
    except Exception as exc:
        # Answered all the same, so it is not sent again and recorded twice:
        # the group is told instead. What the message said is never logged, and
        # an error may carry it, so only its kind is.
        logger.error("A WhatsApp message could not be handled (%s)", type(exc).__name__)
        await session.rollback()
        reply = await whatsapp_service.failed_for_the_group(session)

    if reply:
        try:
            await gateway.send_text(reply, reply_to=incoming.id)
        except gateway.GatewayError as exc:
            logger.warning("The answer to a WhatsApp message was not sent (%s)", exc)
    return Response(status_code=status.HTTP_200_OK)
