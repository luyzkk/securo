"""Can I buy this? (ADR 9003): what a purchase would leave in each month."""
import uuid
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_session
from app.core.workspace_context import WorkspaceContext, current_workspace
from app.schemas.purchase_preview import PurchasePreviewMonth, PurchasePreviewRead
from app.services import purchase_preview_service

router = APIRouter(prefix="/api/purchase-preview", tags=["purchase-preview"])


@router.get("", response_model=PurchasePreviewRead)
async def get_purchase_preview(
    amount: Decimal = Query(gt=0, max_digits=15, decimal_places=2),
    installments: int = Query(1, ge=1, le=360),
    account_id: Optional[uuid.UUID] = Query(None, description="The card it goes on; without one it is paid today."),
    ctx: WorkspaceContext = Depends(current_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    try:
        found = await purchase_preview_service.preview(
            session, ctx.workspace.id, ctx.user_id, amount, installments, account_id
        )
    except purchase_preview_service.AccountNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return PurchasePreviewRead(
        currency=found.currency,
        months=[
            PurchasePreviewMonth(
                month=item.before.month,
                before=item.before.leftover,
                cost=item.cost,
                after=item.after,
                has_income=item.before.income > 0,
            )
            for item in found.months
        ],
        last_month=found.last_month,
        later_cost=found.later_cost,
    )
