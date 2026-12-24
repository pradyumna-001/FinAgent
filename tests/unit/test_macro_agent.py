import logging
from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest

from app.agents.macro import macro_agent_node
from app.graph.state import DataFlag, create_initial_state
from app.services.search_chain import SearchArticle, SearchChainResult


def make_state():
    return create_initial_state(
        manager_id=1,
        company_tickers=["PETR4"],
        pipeline_run_id="run-1",
        morning_note_id="note-1"
    )


def _chain_result(articles=None, error=None, source="tinysearch", flags=None):
    return SearchChainResult(
        articles=articles or [], source=source, error=error, flags=flags or []
    )


@pytest.mark.asyncio
async def test_macro_agent_happy_path():
    article = SearchArticle(
        title="Brazil macro outlook",
        content="Inflation slowed to 3.2%…",
        url="https://example.com/macro",
    )
    result = _chain_result(articles=[article])

    with patch("app.agents.macro.SearchChainService") as MockService:
        MockService.return_value.search = AsyncMock(return_value=result)
        with patch("app.agents.macro.summarize", new=AsyncMock(return_value="Resumo macro de alta confiança.")):
            state = make_state()
            res = await macro_agent_node(state)

    macro = res["macro_context"]["global"]
    assert macro is not None
    assert macro["headline"] == "Brazil macro outlook"
    assert macro["summary"] == "Resumo macro de alta confiança."
    assert macro["sources"] == ["https://example.com/macro"]
    assert isinstance(res["data_freshness"]["macro"], datetime)
    assert res["flags"] == []


@pytest.mark.asyncio
async def test_macro_agent_chain_failure():
    from app.utils.flags import Severity
    error = DataFlag(source="search_chain", severity=Severity.WARNING, message="search_chain no source served ticker=None")
    result = _chain_result(error=error, source=None)

    with patch("app.agents.macro.SearchChainService") as MockService:
        MockService.return_value.search = AsyncMock(return_value=result)
        state = make_state()
        res = await macro_agent_node(state)

    assert res["macro_context"]["global"] is None
    flag = res["flags"][-1]
    assert isinstance(flag, DataFlag)
    assert flag.source == "search_chain"
    assert isinstance(res["data_freshness"]["macro"], datetime)


@pytest.mark.asyncio
async def test_macro_agent_chain_config_failure():
    from app.utils.flags import Severity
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
    result = _chain_result(error=error, source=None, flags=flags)
    with patch("app.agents.macro.SearchChainService") as MockService:
        MockService.return_value.search = AsyncMock(return_value=result)
        state = make_state()
        res = await macro_agent_node(state)

    assert res["macro_context"]["global"] is None
    assert [f.source for f in res["flags"]] == ["tinysearch", "search_chain"]


@pytest.mark.asyncio
async def test_macro_agent_llm_none():
    article = SearchArticle(
        title="Brazil macro outlook",
        content="Inflation slowed …",
        url="https://example.com/macro",
    )
    result = _chain_result(articles=[article])

    with patch("app.agents.macro.SearchChainService") as MockService:
        MockService.return_value.search = AsyncMock(return_value=result)
        with patch("app.agents.macro.summarize", new=AsyncMock(return_value=None)):
            state = make_state()
            res = await macro_agent_node(state)

    macro = res["macro_context"]["global"]
    assert macro["summary"] == "Inflation slowed …"
    flag = res["flags"][-1]
    assert isinstance(flag, DataFlag)
    assert flag.source == "nvidia_nim"


@pytest.mark.asyncio
async def test_macro_agent_logs_entry(caplog):
    with caplog.at_level(logging.INFO, logger="app.agents.macro"):
        with patch("app.agents.macro.SearchChainService") as MockService:
            MockService.return_value.search = AsyncMock(return_value=_chain_result())
            await macro_agent_node(make_state())
    records = [r for r in caplog.records if r.name == "app.agents.macro"]
    assert len(records) >= 1
    rec = records[0]
    assert rec.pipeline_run_id == "run-1"
    assert rec.morning_note_id == "note-1"
    assert rec.manager_id == 1
