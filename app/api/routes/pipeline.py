from datetime import date
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text

from app.api.deps import get_current_manager
from app.db.models import (
    Manager,
    MorningNote,
    MorningNoteStatus,
    Portfolio,
    PortfolioHolding,
)
from app.db.session import SessionLocal
from app.schemas.pipeline import TriggerRequest, TriggerResponse
from app.services.pipeline import _PIPELINE_REGISTRY, run_pipeline_for_portfolio

router = APIRouter(prefix="/pipeline", tags=["pipeline"])


@router.post("/trigger", status_code=status.HTTP_202_ACCEPTED)
async def trigger_pipeline(
    payload: TriggerRequest,
    background: BackgroundTasks,
    manager: Annotated[Manager, Depends(get_current_manager)],
) -> JSONResponse:
    """Trigger a multi-ticker pipeline run for a portfolio.

    Validates portfolio ownership, creates (or reuses today's) morning
    note row so the returned ``morning_note_id`` is the canonical integer
    id used by ``GET /morning-notes/{id}`` and the SSE stream, and
    dispatches the pipeline to the Celery worker via background task.
    A second trigger on the same day returns the existing note without
    dispatching a duplicate run.

    Args:
        payload: TriggerRequest with manager_id and portfolio_id.
        background: FastAPI BackgroundTasks for async dispatch.
        manager: Authenticated manager from JWT (dependency).

    Returns:
        JSONResponse with pipeline_run_id, morning_note_id (int),
        portfolio_id, tickers_count, and status="pending".

    Raises:
        HTTPException: 404 if portfolio not found or not owned by manager.
    """

    async with SessionLocal() as session:
        await session.execute(text(f"SET LOCAL app.manager_id = {manager.id}"))

        result = await session.execute(
            select(Portfolio).where(
                Portfolio.id == payload.portfolio_id,
                Portfolio.manager_id == manager.id
            )
        )
        portfolio = result.scalar_one_or_none()
        if not portfolio:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Portfolio not found"
            )

        ticker_count = await session.execute(
            select(func.count(PortfolioHolding.id)).where(
                PortfolioHolding.portfolio_id == payload.portfolio_id
            )
        )
        tickers_count = ticker_count.scalar() or 0

        # Fetch manager's telegram_chat_id for per-manager Telegram routing
        result = await session.execute(
            select(Manager.telegram_chat_id).where(Manager.id == manager.id)
        )
        manager_chat_id = result.scalar_one_or_none()

        # Reuse today's in-flight/completed note instead of dispatching a
        # duplicate run (same rule the worker applied before #204).
        existing = await session.execute(
            select(MorningNote).where(
                MorningNote.manager_id == manager.id,
                MorningNote.portfolio_id == payload.portfolio_id,
                func.date(MorningNote.generated_at) == date.today(),
                MorningNote.status.in_(
                    [MorningNoteStatus.GENERATING, MorningNoteStatus.COMPLETED]
                ),
            )
        )
        note = existing.scalar_one_or_none()
        already_running = note is not None

        if note is None:
            note = MorningNote(
                manager_id=manager.id,
                portfolio_id=payload.portfolio_id,
                company_id=None,
                pipeline_run_id=str(uuid4()),
                status=MorningNoteStatus.GENERATING,
                note_text="",
                recommendations={},
                confidence_scores={},
                data_freshness={},
                flags=[],
            )
            session.add(note)
            await session.flush()
        # Normalize the run id: older rows may carry a non-UUID value.
        try:
            pipeline_run_id = str(UUID(note.pipeline_run_id or ""))
        except ValueError:
            pipeline_run_id = str(uuid4())
            note.pipeline_run_id = pipeline_run_id
        await session.commit()

        note_id = note.id

    response = TriggerResponse(
        pipeline_run_id=UUID(pipeline_run_id),
        morning_note_id=note_id,
        portfolio_id=payload.portfolio_id,
        tickers_count=tickers_count,
    )

    # Let the SSE stream endpoint find the active run for this note.
    _PIPELINE_REGISTRY[str(note_id)] = pipeline_run_id

    if not already_running:
        background.add_task(
            run_pipeline_for_portfolio,
            manager_id=manager.id,
            portfolio_id=payload.portfolio_id,
            pipeline_run_id=pipeline_run_id,
            morning_note_id=note_id,
            manager_chat_id=manager_chat_id
        )

    return JSONResponse(
        content=response.model_dump(mode="json"),
        status_code=status.HTTP_202_ACCEPTED,
        headers={"X-Pipeline-Run-Id": pipeline_run_id},
    )
