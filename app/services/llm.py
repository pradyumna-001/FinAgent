import asyncio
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


def _extract_usage_from_response(resp) -> tuple[int | None, int | None, int | None]:
    """Extract (prompt_tokens, completion_tokens, total_tokens) from an NIM
    response, preferring usage.total_tokens when present.

    Returns (None, None, None) if usage is absent.
    """
    usage = getattr(resp, "usage", None)
    if usage is None:
        return (None, None, None)
    prompt = getattr(usage, "prompt_tokens", None)
    completion = getattr(usage, "completion_tokens", None)
    total = getattr(usage, "total_tokens", None)
    return (prompt, completion, total)


def _extract_request_id_from_exception(exc: BaseException) -> str | None:
    """Best-effort: pull a request_id from an SDK exception's response
    headers/body when present. Returns None if not available."""
    response = getattr(exc, "response", None)
    if response is not None:
        # httpx-style headers
        headers = getattr(response, "headers", None) or {}
        for key in ("x-request-id", "X-Request-Id", "request_id"):
            val = headers.get(key) if hasattr(headers, "get") else None
            if val:
                return str(val)
        # NIM may echo request_id in the JSON body
        try:
            body = response.json()
        except Exception:
            body = None
        if isinstance(body, dict):
            for key in ("request_id", "id", "error"):
                val = body.get(key)
                if isinstance(val, str) and val:
                    return val
                if isinstance(val, dict):
                    rid = val.get("request_id") or val.get("id")
                    if isinstance(rid, str) and rid:
                        return str(rid)
    return None


async def _create_and_track(
    model: str,
    messages: list[dict[str, str]],
    service: str = "nvidia_nim",
):
    """Call NIM chat completions and record one cost ledger line.

    The ledger line is recorded on success (with frozen cost) and on error
    (with cost=None). Both recordings delegate to ``record_cost_line``, which
    is best-effort: a ledger DB failure is counted, logged, and swallowed so
    it can neither block note generation nor mask the original LLM exception
    / disable the fallback.

    CancelledError is not recorded: a cancelled call has no deterministic
    outcome and recording a partial ledger line could fabricate attribution.
    The cancellation propagates untouched.
    """
    ctx = _cost_context()
    start = time.monotonic()
    try:
        resp = await client.chat.completions.create(model=model, messages=messages)  # type: ignore[arg-type]
    except asyncio.CancelledError:
        # Do not record a partial ledger line for a cancelled call; propagate.
        raise
    except BaseException as exc:
        latency_ms = int((time.monotonic() - start) * 1000)
        request_id = _extract_request_id_from_exception(exc)
        # Error lines carry no confirmed charge: cost is NULL (never fabricated).
        await record_cost_line(
            service=service,
            model=model,
            input_tokens=None,
            output_tokens=None,
            status="error",
            latency_ms=latency_ms,
            request_id=request_id,
            pipeline_run_id=ctx["pipeline_run_id"],
            morning_note_id=ctx["morning_note_id"],
            ticker=ctx["ticker"],
            agent=ctx["agent"],
        )
        raise
    latency_ms = int((time.monotonic() - start) * 1000)
    prompt_tokens, completion_tokens, total_tokens = _extract_usage_from_response(resp)
    request_id = getattr(resp, "id", None)
    # Best-effort: ledger failures are swallowed inside record_cost_line.
    await record_cost_line(
        service=service,
        model=model,
        input_tokens=prompt_tokens,
        output_tokens=completion_tokens,
        total_tokens=total_tokens,
        status="success",
        latency_ms=latency_ms,
        request_id=request_id,
        pipeline_run_id=ctx["pipeline_run_id"],
        morning_note_id=ctx["morning_note_id"],
        ticker=ctx["ticker"],
        agent=ctx["agent"],
    )
    return resp, (prompt_tokens, completion_tokens, total_tokens)


async def summarize(system: str, user: str) -> str | None:
    infra_errors = (APIConnectionError, APITimeoutError, RateLimitError)
    messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": user}
    ]

    try:
        resp, _usage = await _create_and_track(NVIDIA_MODEL, messages)
        return resp.choices[0].message.content

    except infra_errors:
        try:
            resp, _usage = await _create_and_track(NVIDIA_FALLBACK_MODEL, messages)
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
        resp, _usage = await _create_and_track(NEMOTRON_MODEL, messages)
        return resp.choices[0].message.content

    except infra_errors as e:
        logger.warning(f"llm summarize failed: {e.__class__.__name__}", exc_info=True)
        return None
