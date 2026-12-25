import logging
from datetime import UTC, datetime, timedelta

from app.core.config import settings
from app.core.context import current_agent, current_ticker
from app.graph.state import AgentState, CompanyEvent
from app.prompts.company import COMPANY_PROMPTS
from app.services.llm import summarize
from app.services.sse import sse_service
from app.services.tinysearch import TinySearchConfigError, TinySearchService
from app.utils.flags import DataFlag, Severity

logger = logging.getLogger(__name__)

_COMPANY_NAMES = {
    "PETR4": "Petrobras",
    "VALE3": "Vale",
    "ITUB4": "Itaú",
}


def company_name(ticker: str) -> str:
    """Return the enriched company name for a ticker (spike-aligned query)."""
    return _COMPANY_NAMES.get(ticker, ticker)


async def company_agent_node(state: AgentState) -> dict:
    """Pull company news via TinySearchService for ticker in state, extract
    CompanyEvents via NVIDIA NIM, and update AgentState in-place.
    Failures append a DataFlag and return - never raises.
    """
    logger.info(
        "company_agent_start",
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
            "agent_name": "company",
            "timestamp": datetime.now(UTC).isoformat()
        }
    )

    new_flags = []

    ticker = state["current_ticker"]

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
        confidence = state["confidence_scores"].get("company", 1.0)
        await sse_service.emit_event(
            state["pipeline_run_id"],
            {
                "event_type": "agent_completed",
                "agent_name": "company",
                "confidence_score": confidence,
                "timestamp": datetime.now(UTC).isoformat()
            }
        )
        return {
            "company_events": {ticker: []},
            "data_freshness": {ticker: datetime.now(UTC)},
            "flags": new_flags,
            "confidence_scores": {ticker: confidence}
        }
    after_date = (datetime.now(UTC) - timedelta(days=30)).strftime("%Y-%m-%d")
    result = await tinysearch.search(
        query=f"{company_name(ticker)} {ticker}",
        include_domains=[
            "exame.com",
            "infomoney.com.br",
            "moneytimes.com.br",
            "seudinheiro.com",
            "braziljournal.com",
            "cnnbrasil.com.br",
        ],
        after_date=after_date
    )
    if result.error:
        new_flags.append(result.error)
        confidence = state["confidence_scores"].get("company", 1.0)
        await sse_service.emit_event(
            state["pipeline_run_id"],
            {
                "event_type": "agent_completed",
                "agent_name": "company",
                "confidence_score": confidence,
                "timestamp": datetime.now(UTC).isoformat()
            }
        )
        return {
            "company_events": {ticker: []},
            "data_freshness": {ticker: datetime.now(UTC)},
            "flags": new_flags,
            "confidence_scores": {ticker: confidence}
        }

    company_events: list[CompanyEvent] = []
    if result.articles:
        top = result.articles[0]
        raw_text = f"{top.title or ''}\n\n{top.content or ''}\n{top.url or ''}"

        token_ticker = current_ticker.set(ticker)
        token_agent = current_agent.set("company")
        try:
            summary = await summarize(
                system=COMPANY_PROMPTS.system,
                user=COMPANY_PROMPTS.build_user_prompt(raw_text=raw_text)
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

        company_events.append(
            CompanyEvent(
                title=top.title or "",
                date="",
                source=top.url or "",
                summary=summary
            )
        )

    confidence = state["confidence_scores"].get("company", 1.0)
    await sse_service.emit_event(
        state["pipeline_run_id"],
        {
            "event_type": "agent_completed",
            "agent_name": "company",
            "confidence_score": confidence,
            "timestamp": datetime.now(UTC).isoformat()
        }
    )
    return {
        "company_events": {ticker: company_events},
        "data_freshness": {ticker: datetime.now(UTC)},
        "flags": new_flags,
        "confidence_scores": {ticker: confidence}
    }
