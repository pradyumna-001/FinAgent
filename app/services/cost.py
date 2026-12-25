"""Cost tracking at the LLM client edge.

Records one ledger line per LLM/service call (run, note, ticker, agent,
model, tokens, cost, status, latency, request_id). Cost is computed from the
configurable price table and frozen on the line at call time so history keeps
the price of its era. Ledger writes are best-effort: a ledger failure never
blocks note generation, and nothing disappears silently.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CostLedger, ModelPricing
from app.db.session import SessionLocal

logger = logging.getLogger(__name__)

# Services that are free or report no per-call usage; still recorded for
# call count + latency + request_id, with cost = 0 or unknown.
FREE_SERVICES = {"feeds", "infomoney"}


async def compute_cost(
    session: AsyncSession,
    service: str,
    model: str | None,
    input_tokens: int | None,
    output_tokens: int | None,
) -> float | None:
    """Compute the cost for a call from the active price card.

    Returns None when the cost cannot be determined (no price card, no usage,
    or a free service), i.e. "unknown" — never a fabricated number.
    """
    if service in FREE_SERVICES:
        return 0.0
    if model is None:
        return None
    result = await session.execute(
        select(ModelPricing).where(
            ModelPricing.service == service,
            ModelPricing.model == model,
            ModelPricing.active.is_(True),  # noqa: E712
        ).order_by(ModelPricing.effective_from.desc())
    )
    pricing: ModelPricing | None = result.scalars().first()
    if pricing is None:
        return None
    if pricing.price_per_call is not None:
        return float(pricing.price_per_call)
    if (
        input_tokens is not None
        and output_tokens is not None
        and pricing.price_per_input_token is not None
        and pricing.price_per_output_token is not None
    ):
        return (
            float(input_tokens) * float(pricing.price_per_input_token)
            + float(output_tokens) * float(pricing.price_per_output_token)
        )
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
    cost: float | None,
    status: str,
    latency_ms: int | None,
    request_id: str | None,
) -> None:
    """Insert one CostLedger line (caller is responsible for commit)."""
    total_tokens: int | None = None
    if input_tokens is not None and output_tokens is not None:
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
    status: str,
    latency_ms: int | None,
    request_id: str | None,
    pipeline_run_id: str | None = None,
    morning_note_id: str | None = None,
    ticker: str | None = None,
    agent: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Best-effort: open a session, compute + freeze cost, insert ledger line,
    commit. Any failure is logged and swallowed so callers are never blocked.

    `extra` is accepted for future call metadata; kept for signature stability.
    """
    try:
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
                cost=cost,
                status=status,
                latency_ms=latency_ms,
                request_id=request_id,
            )
            await session.commit()
    except Exception as exc:  # noqa: BLE001 - ledger must never break the caller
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
            },
        )
