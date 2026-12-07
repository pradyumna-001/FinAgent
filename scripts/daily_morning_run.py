#!/usr/bin/env python
"""Daily morning pipeline runner for FinAgent.

Runs the full morning pipeline for all managers and their portfolios
using local docker-compose PostgreSQL + Redis. Processes all managers
→ all portfolios → all tickers with full Telegram approval flow.

Usage:
    uv run python scripts/daily_morning_run.py           # All managers
    uv run python scripts/daily_morning_run.py --manager 1  # Single manager
"""

import argparse
import asyncio
import logging
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from uuid import uuid4

from dotenv import load_dotenv
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import select, text

load_dotenv()

from app.core.context import current_pipeline_run_id  # noqa: E402
from app.db.models import (  # noqa: E402
    Company,
    Manager,
    MorningNote,
    MorningNoteStatus,
    Portfolio,
    PortfolioHolding,
)
from app.db.session import SessionLocal, engine  # noqa: E402
from app.graph.pipeline import compile_graph  # noqa: E402
from app.graph.state import create_initial_state  # noqa: E402
from app.services.portfolio import get_portfolio_tickers  # noqa: E402

logger = logging.getLogger(__name__)

PortfolioRunResult = Literal["completed", "skipped", "failed"]


async def run_for_portfolio(
    graph, manager_id: int, portfolio_id: int, manager_chat_id: int | None
) -> PortfolioRunResult:
    """Run the morning pipeline for a single portfolio.

    Fetches tickers for the portfolio, checks for existing morning note
    for today (deduplication), creates initial state with manager_chat_id
    for Telegram delivery, compiles the graph with PostgresSaver, and
    runs the pipeline. Handles approval_gate pause with clear instructions.

    Args:
        graph: Compiled LangGraph with PostgresSaver checkpointer.
        manager_id: The manager owning the portfolio (RLS invariant).
        portfolio_id: The portfolio to process.
        manager_chat_id: Telegram chat ID for note delivery, or None.

    Returns:
        A portfolio run status: completed, skipped, or failed.
    """
    pipeline_run_id = str(uuid4())
    tickers = await get_portfolio_tickers(portfolio_id, manager_id)
    if not tickers:
        print(
            f"No tickers found for portfolio {portfolio_id} of manager {manager_id}. Skipping."
        )
        return "skipped"

    now = datetime.now(UTC)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)
    morning_note_id: str | None = None
    async with SessionLocal() as session:
        async with session.begin():
            await session.execute(text(f"SET LOCAL app.manager_id = {int(manager_id)}"))
            lock_key = f"morning-note:{manager_id}:{portfolio_id}:{day_start.date().isoformat()}"
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
                {"lock_key": lock_key},
            )
            existing = await session.execute(
                select(MorningNote.id).where(
                    MorningNote.manager_id == manager_id,
                    MorningNote.portfolio_id == portfolio_id,
                    MorningNote.generated_at >= day_start,
                    MorningNote.generated_at < day_end,
                    MorningNote.status.in_(
                        [
                            MorningNoteStatus.GENERATING,
                            MorningNoteStatus.COMPLETED,
                        ]
                    ),
                )
            )
            if existing.scalar_one_or_none() is not None:
                print(
                    f"Morning note already exists for portfolio {portfolio_id} "
                    f"of manager {manager_id}. Skipping."
                )
                return "skipped"

            company_id = await session.scalar(
                select(Company.id)
                .join(PortfolioHolding, PortfolioHolding.company_id == Company.id)
                .where(
                    PortfolioHolding.portfolio_id == portfolio_id,
                    Company.ticker.in_(tickers),
                )
                .order_by(PortfolioHolding.id)
                .limit(1)
            )
            if company_id is None:
                logger.error(
                    "No company record found for portfolio holdings",
                    extra={"manager_id": manager_id, "portfolio_id": portfolio_id},
                )
                return "failed"

            morning_note = MorningNote(
                manager_id=manager_id,
                portfolio_id=portfolio_id,
                company_id=company_id,
                pipeline_run_id=pipeline_run_id,
                status=MorningNoteStatus.GENERATING,
                note_text="",
                recommendations={},
                confidence_scores={},
                data_freshness={},
                flags=[],
            )
            session.add(morning_note)
            await session.flush()
            morning_note_id = str(morning_note.id)

    assert morning_note_id is not None
    initial = create_initial_state(
        manager_id=manager_id,
        company_tickers=tickers,
        pipeline_run_id=pipeline_run_id,
        morning_note_id=morning_note_id,
        manager_chat_id=manager_chat_id,
    )

    config = {"configurable": {"thread_id": pipeline_run_id}}
    token = current_pipeline_run_id.set(pipeline_run_id)

    try:
        print(
            f"Running morning pipeline for portfolio {portfolio_id} of manager {manager_id}. ({len(tickers)} tickers)"
        )
        result = await graph.ainvoke(initial, config=config)

        if "__interrupt__" in result:
            print(
                f"Pipeline interrupted for portfolio {portfolio_id} of manager {manager_id}."
            )
            print(f"Interrupt reason: {result['__interrupt__']}")
            print("Open Telegram, review the note, and click Approve/Reject.")
            print(
                "The pipeline is paused until Telegram approval is received "
                f"for chat_id={manager_chat_id}."
            )
        else:
            print(
                f"Pipeline completed for portfolio {portfolio_id} of manager {manager_id}."
            )
        return "completed"
    except Exception:
        logger.exception(
            "Morning pipeline failed",
            extra={
                "manager_id": manager_id,
                "portfolio_id": portfolio_id,
                "pipeline_run_id": pipeline_run_id,
                "morning_note_id": morning_note_id,
            },
        )
        async with SessionLocal() as session:
            async with session.begin():
                await session.execute(
                    text(f"SET LOCAL app.manager_id = {int(manager_id)}")
                )
                await session.execute(
                    text(
                        "UPDATE morning_notes SET status = :status "
                        "WHERE id = :morning_note_id"
                    ),
                    {
                        "status": MorningNoteStatus.FAILED.value,
                        "morning_note_id": int(morning_note_id),
                    },
                )
        return "failed"
    finally:
        current_pipeline_run_id.reset(token)


async def main(manager_id_filter: int | None = None) -> int:
    """Main entry: iterate all managers → portfolios → run pipeline.

    Connects to PostgreSQL for persistent checkpointer, loads all managers
    (or filters by manager_id), and for each manager loads their portfolios
    via RLS. Runs the pipeline for each portfolio via run_for_portfolio().

    Args:
        manager_id_filter: Optional manager ID to run for a single manager.

    Returns:
        Zero on success or skipped-only runs; one if any portfolio fails.
    """
    print("=" * 60)
    print("FinAgent Daily Morning Pipeline Run")
    print("=" * 60)

    counts = {"completed": 0, "skipped": 0, "failed": 0}

    dsn = str(engine().url).replace("postgresql+asyncpg://", "postgresql://")
    async with AsyncPostgresSaver.from_conn_string(dsn) as saver:
        await saver.setup()
        graph = compile_graph(saver)

        async with SessionLocal() as session:
            stmt = select(Manager.id, Manager.telegram_chat_id, Manager.name)
            if manager_id_filter:
                stmt = stmt.where(Manager.id == manager_id_filter)
            result = await session.execute(stmt)
            managers = result.all()

        if not managers:
            print("No managers found. Exiting.")
            return 0

        for manager_id, chat_id, name in managers:
            print(f"Processing manager {name} (ID: {manager_id})")

            if chat_id is None:
                print("Manager has no Telegram chat ID.")

            async with SessionLocal() as session:
                await session.execute(text(f"SET LOCAL app.manager_id = {manager_id}"))
                portfolios = await session.execute(
                    select(Portfolio.id).where(Portfolio.manager_id == manager_id)
                )
                portfolio_ids = [row[0] for row in portfolios.all()]

                if not portfolio_ids:
                    print(f"No portfolios found for manager {manager_id}. Skipping.")
                    continue

                for portfolio_id in portfolio_ids:
                    try:
                        result = await run_for_portfolio(
                            graph,
                            manager_id,
                            portfolio_id,
                            chat_id,
                        )
                    except Exception:
                        logger.exception(
                            "Unexpected morning portfolio runner failure",
                            extra={
                                "manager_id": manager_id,
                                "portfolio_id": portfolio_id,
                            },
                        )
                        result = "failed"
                    counts[result] += 1

    print("=" * 60)
    print(
        "Daily run complete: "
        f"{counts['completed']} completed, "
        f"{counts['skipped']} skipped, "
        f"{counts['failed']} failed."
    )
    print("=" * 60)
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    parser = argparse.ArgumentParser()
    parser.add_argument("--manager", type=int, help="Run only for specific manager_id")
    args = parser.parse_args()

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    raise SystemExit(asyncio.run(main(manager_id_filter=args.manager)))
