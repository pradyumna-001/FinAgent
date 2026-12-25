import logging
import time

from openai import (
    APIConnectionError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    RateLimitError,
)

from app.core.config import settings
from app.core.context import (
    current_agent,
    current_morning_note_id,
    current_pipeline_run_id,
    current_ticker,
)
from app.services.cost import record_cost_line

logger = logging.getLogger(__name__)


NVIDIA_API_KEY = settings.NVIDIA_API_KEY
NVIDIA_BASE_URL = settings.NVIDIA_BASE_URL
NVIDIA_MODEL = settings.NVIDIA_MODEL
NVIDIA_FALLBACK_MODEL = settings.NVIDIA_FALLBACK_MODEL
NEMOTRON_MODEL = settings.NVIDIA_NEMOTRON_MODEL


client = AsyncOpenAI(
    api_key=NVIDIA_API_KEY,
    base_url=NVIDIA_BASE_URL,
)


def _cost_context() -> dict[str, str | None]:
    """Read the propagated cost-attribution context (run, note, ticker, agent)."""
    return {
        "pipeline_run_id": current_pipeline_run_id.get(),
        "morning_note_id": current_morning_note_id.get(),
        "ticker": current_ticker.get(),
        "agent": current_agent.get(),
    }


async def _create_and_track(
    model: str,
    messages: list[dict[str, str]],
    service: str = "nvidia_nim",
):
    """Call NIM chat completions and record one cost ledger line.

    The ledger line is recorded on success (with frozen cost) and on error
    (with cost=None). Both recordings delegate to ``record_cost_line``, which is
    best-effort: a ledger DB failure is logged and swallowed so it can neither
    block note generation nor mask the original LLM exception / disable the
    fallback.
    """
    ctx = _cost_context()
    start = time.monotonic()
    try:
        resp = await client.chat.completions.create(model=model, messages=messages)  # type: ignore[arg-type]
    except Exception:
        latency_ms = int((time.monotonic() - start) * 1000)
        # Best-effort: never masks the original exception, never blocks the fallback.
        await record_cost_line(
            service=service,
            model=model,
            input_tokens=None,
            output_tokens=None,
            status="error",
            latency_ms=latency_ms,
            request_id=None,
            **ctx,  # type: ignore[arg-type]
        )
        raise
    latency_ms = int((time.monotonic() - start) * 1000)
    usage = getattr(resp, "usage", None)
    input_tokens = getattr(usage, "prompt_tokens", None) if usage else None
    output_tokens = getattr(usage, "completion_tokens", None) if usage else None
    request_id = getattr(resp, "id", None)
    # Best-effort: ledger failures are swallowed inside record_cost_line.
    await record_cost_line(
        service=service,
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        status="success",
        latency_ms=latency_ms,
        request_id=request_id,
        **ctx,  # type: ignore[arg-type]
    )
    return resp


async def summarize(system: str, user: str) -> str | None:
    infra_errors = (APIConnectionError, APITimeoutError, RateLimitError)
    messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": user}
    ]

    try:
        resp = await _create_and_track(NVIDIA_MODEL, messages)
        return resp.choices[0].message.content

    except infra_errors:
        try:
            resp = await _create_and_track(NVIDIA_FALLBACK_MODEL, messages)
            return resp.choices[0].message.content
        except AuthenticationError:
            raise
        except Exception as e:
            logger.warning(f"llm summarize failed: {e.__class__.__name__}", exc_info=True)
            return None


async def summarize_nemotron(system: str, user: str) -> str | None:
    infra_errors = (APIConnectionError, APITimeoutError, RateLimitError)
    messages: list[dict[str, str]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": user}
    ]

    try:
        resp = await _create_and_track(NEMOTRON_MODEL, messages)
        return resp.choices[0].message.content

    except infra_errors as e:
        logger.warning(f"llm summarize failed: {e.__class__.__name__}", exc_info=True)
        return None
