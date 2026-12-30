"""Cost tracking at the LLM client edge.

Records one ledger line per LLM/service call (run, note, ticker, agent,
model, tokens, cost, status, latency, request_id). Cost is computed from the
configurable price table and frozen on the line at call time so history keeps
the price of its era. Ledger writes are best-effort: a ledger DB failure is
logged, counted, and swallowed so it can neither block note generation nor
mask the original LLM exception / disable the fallback. Nothing disappears
silently: every failed ledger write increments ``COST_LEDGER_WRITE_FAILURES``
and is emitted as a structured error log that the pipeline can monitor.
"""

from __future__ import annotations

import asyncio
import logging
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CostLedger, ModelPricing
from app.db.session import SessionLocal

logger = logging.getLogger(__name__)

# Services that are free or report no per-call usage; still recorded for
# call count + latency + request_id, with cost = 0 (free) or NULL (unknown).
FREE_SERVICES = {"feeds", "infomoney"}

# Maximum time (seconds) to wait for a ledger write before giving up. A hung
# DB must never delay the note or the LLM fallback. The write is awaited
# serially, including on the error path before the fallback, so this bound
# protects both.
LEDGER_WRITE_TIMEOUT_S = 5.0

# Module-level counter for failed ledger writes. Observable loss: nothing
# disappears silently. Incremented (and logged) on every record_cost_line
# failure so the pipeline/operator can detect ledger degradation.
COST_LEDGER_WRITE_FAILURES: int = 0


async def compute_cost(
    session: AsyncSession,
    service: str,
    model: str | None,
    input_tokens: int | None,
    output_tokens: int | None,
) -> Decimal | None:
    """Compute the cost for a call from the active price card.

    Returns a Decimal cost, or None when the cost cannot be determined
    (no price card, no usage, or a free service that reports no per-call
    cost). Never returns a fabricated number.

    Only price cards with effective_from <= now() apply, so a future-dated
    active price cannot bleed into current calls.
    """
    from datetime import UTC, datetime

    if service in FREE_SERVICES:
        return Decimal("0")
    if model is None:
        return None
    now = datetime.now(UTC)
    result = await session.execute(
        select(ModelPricing).where(
            ModelPricing.service == service,
            ModelPricing.model == model,
            ModelPricing.active.is_(True),  # noqa: E712
            ModelPricing.effective_from <= now,
        ).order_by(ModelPricing.effective_from.desc())
    )
    pricing: ModelPricing | None = result.scalars().first()
    if pricing is None:
        return None
    if pricing.price_per_call is not None:
        return Decimal(str(pricing.price_per_call))
    if (
        input_tokens is not None
        and output_tokens is not None
        and pricing.price_per_input_token is not None
        and pricing.price_per_output_token is not None
    ):
        return (
            Decimal(input_tokens) * Decimal(str(pricing.price_per_input_token))
            + Decimal(output_tokens) * Decimal(str(pricing.price_per_output_token))
        ).quantize(Decimal("0.0000000001"), rounding=ROUND_HALF_UP)
    return None


async def record_llm_call(
    session: AsyncSession,
    *,
    pipeline_run_id: str | None,
    morning_note_id: str | None,
    ticker: str | None,
    agent: str | None,
    service: str,
    model: str | None,
    input_tokens: int | None,
    output_tokens: int | None,
    total_tokens: int | None = None,
    cost: Decimal | None,
    status: str,
    latency_ms: int | None,
    request_id: str | None,
) -> None:
    """Insert one CostLedger line (caller is responsible for commit).

    `total_tokens` is passed through from the caller (e.g. NIM's reported
    usage.total_tokens) when available; otherwise it is derived as
    input_tokens + output_tokens.
    """
    if total_tokens is None and input_tokens is not None and output_tokens is not None:
        total_tokens = input_tokens + output_tokens
    session.add(
        CostLedger(
            pipeline_run_id=pipeline_run_id,
            morning_note_id=morning_note_id,
            ticker=ticker,
            agent=agent,
            service=service,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            cost=cost,
            status=status,
            latency_ms=latency_ms,
            request_id=request_id,
        )
    )
    await session.flush()


async def record_cost_line(
    *,
    service: str,
    model: str | None,
    input_tokens: int | None,
    output_tokens: int | None,
    total_tokens: int | None = None,
    status: str,
    latency_ms: int | None,
    request_id: str | None,
    pipeline_run_id: str | None = None,
    morning_note_id: str | None = None,
    ticker: str | None = None,
    agent: str | None = None,
) -> None:
    """Best-effort: open a session, compute + freeze cost, insert ledger line,
    commit.

    Any failure is counted (COST_LEDGER_WRITE_FAILURES), logged with full
    context, and swallowed so callers are never blocked. A short timeout
    (LEDGER_WRITE_TIMEOUT_S) bounds the write so a hung DB cannot delay the
    note or the LLM fallback.
    """
    global COST_LEDGER_WRITE_FAILURES
    try:
        async def _write() -> None:
            async with SessionLocal() as session:
                cost = await compute_cost(
                    session, service, model, input_tokens, output_tokens
                )
                await record_llm_call(
                    session,
                    pipeline_run_id=pipeline_run_id,
                    morning_note_id=morning_note_id,
                    ticker=ticker,
                    agent=agent,
                    service=service,
                    model=model,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    total_tokens=total_tokens,
                    cost=cost,
                    status=status,
                    latency_ms=latency_ms,
                    request_id=request_id,
                )
                await session.commit()

        await asyncio.wait_for(_write(), timeout=LEDGER_WRITE_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - ledger must never break the caller
        COST_LEDGER_WRITE_FAILURES += 1
        logger.exception(
            "cost_ledger_write_failed",
            extra={
                "service": service,
                "model": model,
                "status": status,
                "pipeline_run_id": pipeline_run_id,
                "morning_note_id": morning_note_id,
                "ticker": ticker,
                "agent": agent,
                "error": exc.__class__.__name__,
                "failures_total": COST_LEDGER_WRITE_FAILURES,
            },
        )
