#!/usr/bin/env python
"""Daily morning pipeline runner for FinAgent.

Runs the full morning pipeline for all managers and their portfolios
using local docker-compose PostgreSQL + Redis. Processes all managers
→ all portfolios → all tickers with full Telegram approval flow.

Usage:
    uv run python scripts/daily_morning_run.py           # All managers
    uv run python scripts/daily_morning_run.py --manager 1  # Single manager
"""
import sys
import argparse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import asyncio

from datetime import date
from uuid import uuid4
from sqlalchemy import select, func, text

from dotenv import load_dotenv

load_dotenv()

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from app.db.session import SessionLocal, engine
from app.db.models import Manager, Portfolio, MorningNote, MorningNoteStatus
from app.graph.pipeline import compile_graph
from app.graph.state import create_initial_state
from app.services.portfolio import get_portfolio_tickers
from app.core.context import current_pipeline_run_id


async def run_for_portfolio(
        graph,
        manager_id: int,
        portfolio_id: int,
        manager_chat_id: int | None
):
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
        None. Prints status and handles errors gracefully.
    """
    pipeline_run_id = str(uuid4())
    morning_note_id = str(uuid4())

    tickers = await get_portfolio_tickers(portfolio_id, manager_id)
    if not tickers:
        print(f"No tickers found for portfolio {portfolio_id} of manager {manager_id}. Skipping.")
        return

    async with SessionLocal() as session:
        await session.execute(text(f"SET LOCAL app.manager_id = {manager_id}"))
        existing = await session.execute(
            select(MorningNote.id).where(
                MorningNote.manager_id == manager_id,
                MorningNote.portfolio_id == portfolio_id,
                func.date(MorningNote.generated_at) == date.today(),
                MorningNote.status.in_([MorningNoteStatus.GENERATING, MorningNoteStatus.COMPLETED])
            )
        )
        if existing.scalar():
            print(f"Morning note already exists for portfolio {portfolio_id} of manager {manager_id}. Skipping.")
            return

    initial = create_initial_state(
        manager_id=manager_id,
        company_tickers=tickers,
        pipeline_run_id=pipeline_run_id,
        morning_note_id=morning_note_id,
        manager_chat_id=manager_chat_id
    )

    config = {"configurable": {"thread_id": pipeline_run_id}}
    token = current_pipeline_run_id.set(pipeline_run_id)

    try:
        print(f"Running morning pipeline for portfolio {portfolio_id} of manager {manager_id}. ({len(tickers)} tickers)")
        result = await graph.ainvoke(initial, config=config)

        if "__interrupt__" in result:
            print(f"Pipeline interrupted for portfolio {portfolio_id} of manager {manager_id}.")
            print(f"Interrupt reason: {result['__interrupt__']}")
            print(f"Open Telegram, review note, click Approve/Reject")
            print(f"Pipeline will auto-resume and send to chat_id={manager_chat_id}")
        else:
            print(f"Pipeline completed for portfolio {portfolio_id} of manager {manager_id}.")
    except Exception as e:
        print(f"Error occurred while running pipeline for portfolio {portfolio_id} of manager {manager_id}: {e}")
    finally:
        current_pipeline_run_id.reset(token)


async def main(manager_id_filter: int | None = None):
    """Main entry: iterate all managers → portfolios → run pipeline.

    Connects to PostgreSQL for persistent checkpointer, loads all managers
    (or filters by manager_id), and for each manager loads their portfolios
    via RLS. Runs the pipeline for each portfolio via run_for_portfolio().

    Args:
        manager_id_filter: Optional manager ID to run for a single manager.

    Returns:
        None. Prints progress and summary.
    """
    print("=" * 60)
    print("FinAgent Daily Morning Pipeline Run")
    print("=" * 60)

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
            return

        for manager_id, chat_id, name in managers:
            print(f"Processing manager {name} (ID: {manager_id})")

            if chat_id is None:
                print("Manager has no Telegram chat ID.")

            async with SessionLocal() as session:
                await session.execute(text(f"SET LOCAL app.manager_id = {manager_id}"))
                portfolios = await session.execute(
                    select(Portfolio.id).where(
                        Portfolio.manager_id == manager_id
                    )
                )
                portfolio_ids = [row[0] for row in portfolios.all()]

                if not portfolio_ids:
                    print(f"No portfolios found for manager {manager_id}. Skipping.")
                    continue

                for portfolio_id in portfolio_ids:
                    await run_for_portfolio(graph, manager_id, portfolio_id, chat_id)

    print("=" * 60)
    print("Daily run complete.")
    print("=" * 60)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--manager", type=int, help="Run only for specific manager_id")
    args = parser.parse_args()

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main(manager_id_filter=args.manager))
    