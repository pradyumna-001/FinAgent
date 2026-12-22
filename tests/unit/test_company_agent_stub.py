"""Stub tests covering the agent-side propagation of TinySearchService errors
that originate from bad response shapes (the contract handoff from the
old inline parse-block guard to the new service-level guard).
"""
from unittest.mock import AsyncMock, patch

import pytest

from app.agents.company import company_agent_node
from app.graph.state import DataFlag, create_initial_state
from app.services.tinysearch import TinySearchResult
from app.utils.flags import Severity


def make_state():
    state = create_initial_state(
        manager_id=1,
        company_tickers=["PETR4"],
        pipeline_run_id="run",
        morning_note_id="note"
    )
    state["current_ticker"] = "PETR4"
    return state


@pytest.mark.asyncio
async def test_company_agent_propagates_service_fatal_for_null_fields():
    """Service detects null title/content and returns a FATAL DataFlag.
    The agent must propagate it (not swallow, not re-validate), set
    company_events to empty, and return early.
    """
    error = DataFlag(
        source="tinysearch",
        severity=Severity.FATAL,
        message="TinySearch returned articles with null title/content for query 'PETR4 news Brazil' - schema may have changed",
    )
    result = TinySearchResult(articles=[], error=error)

    with patch("app.agents.company.TinySearchService") as MockService:
        MockService.return_value.search = AsyncMock(return_value=result)
        state = make_state()
        res = await company_agent_node(state)

    assert res["company_events"]["PETR4"] == []
    assert len(res["flags"]) == 1
    flag = res["flags"][0]
    assert isinstance(flag, DataFlag)
    assert flag.source == "tinysearch"
    assert flag.severity == Severity.FATAL
    assert "PETR4 news Brazil" in flag.message
