"""I bought this (ADR 9004): purchases told before the bank brings them."""
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_session
from app.core.workspace_context import WorkspaceContext, current_workspace, current_writable_workspace
from app.models.transaction import Transaction
from app.schemas.told_purchase import PurchaseRowRead, ToldPurchaseCreate, ToldPurchaseResult, WaitingPurchaseRead
from app.services import told_purchase_service
from app.services.purchase_question_service import bought_on

router = APIRouter(prefix="/api/told-purchases", tags=["told-purchases"])


def _read(row: Transaction) -> PurchaseRowRead:
    installments = row.total_installments or 1
    whole = row.installment_total_amount if installments > 1 else None
    return PurchaseRowRead(
        transaction_id=row.id,
        account_id=row.account_id,
        category_id=row.category_id,
        description=row.description,
        date=bought_on(row),
        amount=whole or row.amount * installments,
        currency=row.currency,
        installments=installments,
    )


def _read_waiting(left: list[Transaction]) -> WaitingPurchaseRead:
    return WaitingPurchaseRead.model_validate({
        **_read(left[0]).model_dump(),
        "amount": sum(row.amount for row in left),
        "installments": len(left),
        "transaction_ids": [row.id for row in left],
    })


@router.get("", response_model=list[WaitingPurchaseRead])
async def list_waiting(
    ctx: WorkspaceContext = Depends(current_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    return [_read_waiting(left) for left in await told_purchase_service.waiting(session, ctx.workspace.id)]


@router.post("", response_model=ToldPurchaseResult)
async def tell_purchase(
    data: ToldPurchaseCreate,
    ctx: WorkspaceContext = Depends(current_writable_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    try:
        told = await told_purchase_service.tell(
            session, ctx.workspace.id, ctx.user_id,
            account_id=data.account_id, category_id=data.category_id, description=data.description,
            amount=data.amount, installments=data.installments, on=data.date,
            transaction_id=data.transaction_id, is_new=data.is_new,
        )
    except told_purchase_service.NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return ToldPurchaseResult(recorded=not told.already_there, already_there=[_read(row) for row in told.already_there])
