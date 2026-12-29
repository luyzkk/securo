"""What was this purchase? (ADR 9002): the category that asks, and the answers."""
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_session
from app.core.module_gate import require_module, require_module_write
from app.core.workspace_context import WorkspaceContext
from app.schemas.purchase_question import (
    PurchaseAnswer,
    PurchaseAnswerResult,
    PurchaseQuestionRead,
    PurchaseQuestionsRead,
    PurchaseQuestionsUpdate,
)
from app.services import notification_service
from app.services import purchase_question_service as questions
from app.services.module_service import ModuleId

router = APIRouter(prefix="/api/purchase-questions", tags=["purchase-questions"])


async def _read(session: AsyncSession, workspace_id: uuid.UUID) -> PurchaseQuestionsRead:
    chosen = await questions.asking(session, workspace_id)
    if chosen is None:
        return PurchaseQuestionsRead()
    return PurchaseQuestionsRead(
        category_id=chosen.category_id,
        since=chosen.since,
        items=[
            PurchaseQuestionRead(
                transaction_id=row.id,
                description=row.description,
                date=questions.bought_on(row),
                amount=row.amount,
                currency=row.currency,
                installments=row.total_installments or 1,
            )
            for row in await questions.waiting(session, workspace_id)
        ],
    )


@router.get("", response_model=PurchaseQuestionsRead)
async def get_purchase_questions(
    ctx: WorkspaceContext = Depends(require_module(ModuleId.RULES)),
    session: AsyncSession = Depends(get_async_session),
):
    return await _read(session, ctx.workspace.id)


@router.put("", response_model=PurchaseQuestionsRead)
async def choose_category(
    data: PurchaseQuestionsUpdate,
    ctx: WorkspaceContext = Depends(require_module_write(ModuleId.RULES)),
    session: AsyncSession = Depends(get_async_session),
):
    workspace_id = ctx.workspace.id
    try:
        await questions.choose(session, workspace_id, data.category_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    await notification_service.purchase_questions_changed(session, workspace_id)
    return await _read(session, workspace_id)


@router.post("/{transaction_id}/answer", response_model=PurchaseAnswerResult)
async def answer_purchase(
    transaction_id: uuid.UUID,
    data: PurchaseAnswer,
    ctx: WorkspaceContext = Depends(require_module_write(ModuleId.RULES)),
    session: AsyncSession = Depends(get_async_session),
):
    workspace_id = ctx.workspace.id
    try:
        changed = await questions.answer(session, workspace_id, transaction_id, data.category_id)
    except questions.NotWaitingError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    await notification_service.purchase_questions_changed(session, workspace_id)
    return PurchaseAnswerResult(changed=changed)
