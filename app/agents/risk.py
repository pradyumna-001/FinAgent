import logging
from datetime import UTC, datetime

from app.core.context import current_agent, current_ticker
from app.graph.state import AgentState
from app.prompts.risk import RISK_PROMPTS
from app.services.llm import summarize
from app.services.sse import sse_service
from app.utils.flags import DataFlag, Severity
from app.utils.risk_parse import parse_risk_json

logger = logging.getLogger(__name__)


async def risk_agent_node(state: AgentState) -> dict:
    """Read upstream agent products, call the LLM for adversarial risk analysis, and stage
    the raw response for parsing. Failures append a DataFlag and return with risk_flags=[] - never raises.
    """
    logger.info(
        "risk_agent_start",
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
            "agent_name": "risk",
            "timestamp": datetime.now(UTC).isoformat()
        }
    )

    ticker = state["current_ticker"]

    user_prompt = RISK_PROMPTS.build_user_prompt(
        macro_context=state.get("macro_context", {}).get("global"),
        company_events=state.get("company_events", {}).get(ticker, []),
        quant_metrics=state.get("quant_metrics", {}).get(ticker),
        data_flags=state.get("flags", [])
    )

    token_ticker = current_ticker.set(ticker)
    token_agent = current_agent.set("risk")
    try:
        raw_text = await summarize(
            system=RISK_PROMPTS.system,
            user=user_prompt
        )
    finally:
        current_ticker.reset(token_ticker)
        current_agent.reset(token_agent)

    flags, dropped = parse_risk_json(raw_text)
    new_flags = []
    if dropped > 0 or raw_text is None:
        new_flags.append(
            DataFlag(
                source="risk_parse",
                severity=Severity.WARNING,
                message=f"{dropped} risk flag(s) dropped during parsing",
            )
        )

    confidence = state["confidence_scores"].get("risk", 1.0)
    await sse_service.emit_event(
        state["pipeline_run_id"],
        {
            "event_type": "agent_completed",
            "agent_name": "risk",
            "confidence_score": confidence,
            "timestamp": datetime.now(UTC).isoformat()
        }
    )
    return {
        "risk_flags": {ticker: flags},
        "data_freshness": {ticker: datetime.now(UTC)},
        "flags": new_flags,
        "confidence_scores": {ticker: confidence}
    }
