"""Stub tests covering the agent-side propagation of search-chain errors
(issue #202): when no source serves, the agent must propagate the chain
flags and error (not swallow, not re-validate), set company_events to
empty, and return early.
"""
from unittest.mock import AsyncMock, patch

import pytest

from app.agents.company import company_agent_node
from app.graph.state import DataFlag, create_initial_state
from app.services.search_chain import SearchChainResult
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
async def test_company_agent_propagates_chain_error():
    flags = [
        DataFlag(
            source="tinysearch",
            severity=Severity.FATAL,
            message="TinySearch returned articles with null title/content for query 'PETR4 news Brazil' - schema may have changed",
        )
    ]
    error = DataFlag(
        source="search_chain",
        severity=Severity.WARNING,
        message="search_chain no source served ticker=PETR4 attempts=tinysearch=error,feeds=0,infomoney=0",
    )
    result = SearchChainResult(articles=[], source=None, error=error, flags=flags)

    with patch("app.agents.company.SearchChainService") as MockService:
        MockService.return_value.search = AsyncMock(return_value=result)
        state = make_state()
        res = await company_agent_node(state)

    assert res["company_events"]["PETR4"] == []
    assert len(res["flags"]) == 2
    flag = res["flags"][0]
    assert isinstance(flag, DataFlag)
    assert flag.source == "tinysearch"
    assert flag.severity == Severity.FATAL
    assert "PETR4 news Brazil" in flag.message
    assert res["flags"][1].source == "search_chain"
