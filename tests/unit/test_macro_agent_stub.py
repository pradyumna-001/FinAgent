"""Stub test: when no source in the search chain serves macro news
(issue #202), the macro agent fails visible with macro_context=None and
the chain flags preserved."""
from unittest.mock import AsyncMock, patch

import pytest

from app.agents.macro import macro_agent_node
from app.graph.state import DataFlag, create_initial_state
from app.services.search_chain import SearchChainResult
from app.utils.flags import Severity


@pytest.mark.asyncio
async def test_macro_agent_chain_no_source():
    flags = [
        DataFlag(
            source="tinysearch",
            severity=Severity.WARNING,
            message="TinySearch unavailable (TINYSEARCH_API_KEY missing or empty); falling back to feeds",
        )
    ]
    error = DataFlag(
        source="search_chain",
        severity=Severity.WARNING,
        message="search_chain no source served ticker=None attempts=tinysearch=unavailable,feeds=0,infomoney=0",
    )
    result = SearchChainResult(articles=[], source=None, error=error, flags=flags)
    with patch("app.agents.macro.SearchChainService") as MockService:
        MockService.return_value.search = AsyncMock(return_value=result)
        state = create_initial_state(
            manager_id=1, company_tickers=["PETR4"],
            pipeline_run_id="run", morning_note_id="note"
        )
        res = await macro_agent_node(state)

    assert res["macro_context"]["global"] is None
    assert [f.source for f in res["flags"]] == ["tinysearch", "search_chain"]
