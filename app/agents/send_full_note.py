import logging
import re
from datetime import UTC, datetime

from app.graph.state import AgentState
from app.services.channels.factory import build_telegram_channel
from app.services.sse import sse_service
from app.utils.flags import DataFlag, Severity

logger = logging.getLogger(__name__)

_TELEGRAM_MESSAGE_LIMIT = 4096


def _find_split_point(text: str, max_len: int) -> int:
    """Choose a split boundary, preferring paragraphs, lines, then sentences."""
    if max_len <= 0:
        raise ValueError("max_len must be positive")
    if len(text) <= max_len:
        return len(text)

    paragraph = text.rfind("\n\n", 0, max_len - 1)
    if paragraph >= 0:
        return paragraph + 2

    line = text.rfind("\n", 0, max_len)
    if line >= 0:
        return line + 1

    sentence_boundaries = list(
        re.finditer(r"(?<=[.!?])\s+", text[:max_len])
    )
    if sentence_boundaries:
        return sentence_boundaries[-1].end()

    return max_len


def _split_message(text: str) -> list[str]:
    """Split text into Telegram-sized messages at readable boundaries."""
    if not text:
        return []

    chunks = []
    remaining = text
    while len(remaining) > _TELEGRAM_MESSAGE_LIMIT:
        split_point = _find_split_point(remaining, _TELEGRAM_MESSAGE_LIMIT)
        chunks.append(remaining[:split_point])
        remaining = remaining[split_point:]
    if remaining:
        chunks.append(remaining)
    return chunks


async def send_full_note_node(state: AgentState) -> dict:
    """Send the complete morning note to the manager after approval."""
    decision = state.get("manager_decision")
    pipeline_run_id = state.get("pipeline_run_id")
    if decision != "approved":
        logger.info(
            "send_full_note: skipping (decision not approved)",
            extra={
                "pipeline_run_id": pipeline_run_id,
                "manager_decision": decision,
            },
        )
        return {"data_freshness": {"send_full_note": datetime.now(UTC)}}

    await sse_service.emit_event(
        pipeline_run_id,
        {
            "event_type": "agent_started",
            "agent_name": "send_full_note",
            "timestamp": datetime.now(UTC).isoformat(),
        },
    )

    new_flags = []
    try:
        morning_note = state.get("morning_note")
        if not morning_note:
            new_flags.append(
                DataFlag(
                    source="send_full_note_node",
                    severity=Severity.FATAL,
                    message="morning_note is missing or empty",
                )
            )
            return {
                "flags": new_flags,
                "data_freshness": {"send_full_note": datetime.now(UTC)},
            }

        manager_chat_id = state.get("manager_chat_id")
        if manager_chat_id is None:
            new_flags.append(
                DataFlag(
                    source="send_full_note_node",
                    severity=Severity.WARNING,
                    message="manager has no Telegram chat configured",
                )
            )
            return {
                "flags": new_flags,
                "data_freshness": {"send_full_note": datetime.now(UTC)},
            }

        telegram_channel = build_telegram_channel(chat_id=manager_chat_id)
        if telegram_channel is None:
            new_flags.append(
                DataFlag(
                    source="send_full_note_node",
                    severity=Severity.FATAL,
                    message="telegram channel is unavailable",
                )
            )
            return {
                "flags": new_flags,
                "data_freshness": {"send_full_note": datetime.now(UTC)},
            }

        for message in _split_message(morning_note):
            await telegram_channel._bot.send_message(
                chat_id=manager_chat_id,
                text=message,
                parse_mode="Markdown",
            )
    except Exception as exc:
        logger.exception(
            "send_full_note: failed to send morning note",
            extra={"pipeline_run_id": pipeline_run_id},
        )
        new_flags.append(
            DataFlag(
                source="send_full_note_node",
                severity=Severity.FATAL,
                message=f"Failed to send morning note: {exc}",
            )
        )
    finally:
        await sse_service.emit_event(
            pipeline_run_id,
            {
                "event_type": "agent_completed",
                "agent_name": "send_full_note",
                "timestamp": datetime.now(UTC).isoformat(),
            },
        )

    return {
        "flags": new_flags,
        "data_freshness": {"send_full_note": datetime.now(UTC)},
    }
