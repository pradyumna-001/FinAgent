import logging
from datetime import UTC, datetime, timedelta

from app.core.config import settings
from app.core.context import current_agent, current_ticker
from app.graph.state import AgentState, MacroOutput
from app.prompts.macro import MACRO_PROMPTS
from app.services.llm import summarize
from app.services.sse import sse_service
from app.services.tinysearch import TinySearchConfigError, TinySearchService
from app.utils.flags import DataFlag, Severity

logger = logging.getLogger(__name__)


async def macro_agent_node(state: AgentState) -> dict:
    """Pull macro-news via TinySearchService, build a MacroOutput, and update
    AgentState in-place. Failures append a DataFlag and returns
    with macro_context=None - never raises.
    """
    logger.info(
        "macro_agent_start",
        extra={
            "pipeline_run_id": state["pipeline_run_id"],
            "morning_note_id": state["morning_note_id"],
            "manager_id": state["manager_id"]
        }
    )

    await sse_service.emit_event(
        state["pipeline_run_id"],
        {
            "event_type": "agent_started",
            "agent_name": "macro",
            "timestamp": datetime.now(UTC).isoformat()
        }
    )

    new_flags = []

    try:
        tinysearch = TinySearchService(api_key=settings.TINYSEARCH_API_KEY)
    except TinySearchConfigError as exc:
        new_flags.append(
            DataFlag(
                source="tinysearch",
                severity=Severity.FATAL,
                message=str(exc)
            )
        )
        confidence = state["confidence_scores"].get("macro", 1.0)
        await sse_service.emit_event(
            state["pipeline_run_id"],
            {
                "event_type": "agent_completed",
                "agent_name": "macro",
                "confidence_score": confidence,
                "timestamp": datetime.now(UTC).isoformat()
            }
        )
        return {
            "macro_context": {"global": None},
            "data_freshness": {"macro": datetime.now(UTC)},
            "flags": new_flags
        }

    after_date = (datetime.now(UTC) - timedelta(days=30)).strftime("%Y-%m-%d")
    result = await tinysearch.search(
        query="notícias macro economia Brasil",
        include_domains=[
            "bcb.gov.br",
            "ibge.gov.br",
            "exame.com",
            "infomoney.com.br",
            "moneytimes.com.br",
            "braziljournal.com",
        ],
        after_date=after_date
    )
    if result.error:
        confidence = state["confidence_scores"].get("macro", 1.0)
        await sse_service.emit_event(
            state["pipeline_run_id"],
            {
                "event_type": "agent_completed",
                "agent_name": "macro",
                "confidence_score": confidence,
                "timestamp": datetime.now(UTC).isoformat()
            }
        )
        new_flags.append(result.error)
        return {
            "macro_context": {"global": None},
            "data_freshness": {"macro": datetime.now(UTC)},
            "flags": new_flags
        }

    confidence = state["confidence_scores"].get("macro", 1.0)
    await sse_service.emit_event(
        state["pipeline_run_id"],
        {
            "event_type": "agent_completed",
            "agent_name": "macro",
            "confidence_score": confidence,
            "timestamp": datetime.now(UTC).isoformat()
        }
    )
    macro_output: MacroOutput | None = None
    if result.articles:
        top = result.articles[0]
        raw_text = f"{top.title or ''}\n\n{top.content or ''}\n{top.url or ''}"

        token_ticker = current_ticker.set(None)
        token_agent = current_agent.set("macro")
        try:
            summary = await summarize(
                system=MACRO_PROMPTS.system,
                user=MACRO_PROMPTS.build_user_prompt(raw_text=raw_text)
            )
        except Exception as exc:
            new_flags.append(
                DataFlag(
                    source="nvidia_nim",
                    severity=Severity.WARNING,
                    message=f"Summarization raised {exc.__class__.__name__}; using raw content"
                )
            )
            summary = top.content or ""
        finally:
            current_ticker.reset(token_ticker)
            current_agent.reset(token_agent)

        if summary is None:
            new_flags.append(
                DataFlag(
                    source="nvidia_nim",
                    severity=Severity.WARNING,
                    message="Summarization returned None; using raw content"
                )
            )
            summary = top.content or ""

        macro_output = MacroOutput(
            headline=top.title or "",
            summary=summary,
            sources=[top.url] if top.url else [],
            fetched_at=datetime.now(UTC).isoformat()
        )

    return {
        "macro_context": {"global": macro_output},
        "data_freshness": {"macro": datetime.now(UTC)},
        "flags": new_flags
    }
