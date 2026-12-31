"""Each card's next bills, to check against what the bank shows (ADR 9009)."""
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_session
from app.core.workspace_context import WorkspaceContext, current_workspace
from app.schemas.card_bills import CardBillRead, CardBillsRead
from app.services import card_bills_service

router = APIRouter(prefix="/api/card-bills", tags=["card-bills"])


@router.get("", response_model=list[CardBillsRead])
async def get_card_bills(
    ctx: WorkspaceContext = Depends(current_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    return [
        CardBillsRead(
            account_id=card.account_id,
            name=card.name,
            currency=card.currency,
            has_cycle=card.has_cycle,
            bills=[
                CardBillRead(
                    due=bill.due, closes=bill.closes, state=bill.state, total=bill.total, bank_total=bill.bank_total,
                )
                for bill in card.bills
            ],
            newest_purchase=card.newest_purchase,
            synced_at=card.synced_at,
        )
        for card in await card_bills_service.card_bills(session, ctx.workspace.id)
    ]
