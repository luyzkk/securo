"""The month's leftover in the WhatsApp group at the hours it is due (ADR 9008)."""
import asyncio
import logging
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.app_clock import get_workspace_timezone, use_timezone
from app.core.config import get_settings
from app.core.row_security import bound_to, workspace_makers
from app.models.app_settings import AppSetting
from app.services import whatsapp_gateway as gateway
from app.services import whatsapp_service
from app.worker import celery_app

logger = logging.getLogger(__name__)

#: The last hour the leftover went out for, so it goes once.
SLOT_KEY = "whatsapp_digest_slot"


def slot_due(hours: str, now: datetime) -> Optional[str]:
    """The hour `now` is in, if it is one of `hours` ("8,20"): what is not an hour of the day is skipped."""
    wanted = {int(hour) for hour in (part.strip() for part in hours.split(",")) if hour.isdigit() and int(hour) < 24}
    return now.strftime("%Y-%m-%dT%H") if now.hour in wanted else None


async def _local_now(session: AsyncSession) -> datetime:
    workspace_id = uuid.UUID(get_settings().whatsapp_workspace_id)
    async with use_timezone(session, fresh=True):
        return datetime.now(await get_workspace_timezone(session, workspace_id))


async def send_digest_if_due(session: AsyncSession) -> bool:
    slot = slot_due(get_settings().whatsapp_digest_hours, await _local_now(session))
    if slot is None:
        return False
    sent = await session.get(AppSetting, SLOT_KEY, populate_existing=True)
    if sent is not None and sent.value == slot:
        return False
    # Raises when the gateway is down: the hour stays due and the next run tries again.
    await gateway.send_text(await whatsapp_service.digest(session))
    if sent is None:
        session.add(AppSetting(key=SLOT_KEY, value=slot))
    else:
        sent.value = slot
    await session.commit()
    return True


async def _run() -> bool:
    settings = get_settings()
    # Switched on before the group and its workspace are set: nothing to send to yet.
    if not settings.whatsapp_group_id or not settings.whatsapp_workspace_id:
        return False
    workspace_id = uuid.UUID(settings.whatsapp_workspace_id)
    engine = create_async_engine(settings.database_url)
    session_maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        for maker in await workspace_makers(session_maker):
            async with maker() as session:
                # With row security on there is a maker for each workspace: the group's is the one.
                if bound_to(session) in (None, workspace_id):
                    return await send_digest_if_due(session)
        return False
    finally:
        await engine.dispose()


@celery_app.task(name="app.tasks.whatsapp_tasks.send_leftover_digest")
def send_leftover_digest() -> dict:
    """Celery task: send the leftover to the group if one of its hours has come."""
    try:
        return {"sent": asyncio.run(_run())}
    except gateway.GatewayError as exc:
        logger.warning("The leftover was not sent to the WhatsApp group (%s)", exc)
        return {"sent": False}
