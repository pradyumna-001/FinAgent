import logging
from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest

from app.agents.company import company_agent_node
from app.graph.state import DataFlag, create_initial_state
from app.services.search_chain import SearchArticle, SearchChainResult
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


def _chain_result(articles=None, error=None, source="tinysearch", flags=None):
    return SearchChainResult(
        articles=articles or [], source=source, error=error, flags=flags or []
    )


@pytest.mark.asyncio
async def test_company_agent_chain_failure():
    # No source in the chain served (e.g. TinySearch key missing and
    # fallbacks empty): agent fails visible with every flag preserved.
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
        message="search_chain no source served ticker=PETR4 attempts=tinysearch=unavailable,feeds=0,infomoney=0",
    )
    result = _chain_result(error=error, source=None, flags=flags)
    with patch("app.agents.company.SearchChainService") as MockService:
        MockService.return_value.search = AsyncMock(return_value=result)
        state = make_state()
        res = await company_agent_node(state)

    assert res["company_events"]["PETR4"] == []
    assert [f.source for f in res["flags"]] == ["tinysearch", "search_chain"]
    assert isinstance(res["data_freshness"]["PETR4"], datetime)


@pytest.mark.asyncio
async def test_company_agent_fallback_source_flag():
    article = SearchArticle(
        title="PETR4 earnings Q3",
        content="Petrobras reported record earnings...",
        url="https://infomoney.com.br/petr4",
        source="feeds",
    )
    flags = [
        DataFlag(
            source="search_chain",
            severity=Severity.INFO,
            message="search_chain served ticker=PETR4 source=feeds mentions=4 bar=3",
        )
    ]
    result = _chain_result(articles=[article], source="feeds", flags=flags)
    with patch("app.agents.company.SearchChainService") as MockService:
        MockService.return_value.search = AsyncMock(return_value=result)
        with patch("app.agents.company.summarize", new=AsyncMock(return_value="Resumo.")):
            res = await company_agent_node(make_state())

    assert len(res["company_events"]["PETR4"]) == 1
    assert res["flags"][0].source == "search_chain"
    assert res["flags"][0].severity == Severity.INFO


@pytest.mark.asyncio
async def test_company_agent_llm_none():
    article = SearchArticle(
        title="PETR4 earnings Q3",
        content="Petrobras reported record earnings...",
        url="https://infomoney.com.br/petr4",
    )
    result = _chain_result(articles=[article])

    with patch("app.agents.company.SearchChainService") as MockService:
        MockService.return_value.search = AsyncMock(return_value=result)
        with patch("app.agents.company.summarize", new=AsyncMock(return_value=None)):
            state = make_state()
            res = await company_agent_node(state)

    events = res["company_events"]["PETR4"]
    assert len(events) == 1
    assert events[0]["summary"] == "Petrobras reported record earnings..."
    flag = res["flags"][-1]
    assert isinstance(flag, DataFlag)
    assert flag.source == "nvidia_nim"


@pytest.mark.asyncio
async def test_company_agent_happy_path():
    article = SearchArticle(
        title="PETR4 earnings Q3",
        content="Petrobras reported record earnings...",
        url="https://infomoney.com.br/petr4",
    )
    result = _chain_result(articles=[article])

    with patch("app.agents.company.SearchChainService") as MockService:
        MockService.return_value.search = AsyncMock(return_value=result)
        with patch("app.agents.company.summarize", new=AsyncMock(return_value="Resumo de earnings da Petrobras.")):
            state = make_state()
            res = await company_agent_node(state)

    events = res["company_events"]["PETR4"]
    assert len(events) == 1
    assert events[0]["title"] == "PETR4 earnings Q3"
    assert events[0]["summary"] == "Resumo de earnings da Petrobras."
    assert events[0]["source"] == "https://infomoney.com.br/petr4"
    assert isinstance(res["data_freshness"]["PETR4"], datetime)
    assert res["flags"] == []


@pytest.mark.asyncio
async def test_company_agent_chain_error():
    error = DataFlag(source="search_chain", severity=Severity.WARNING, message="search_chain no source served ticker=PETR4")
    result = _chain_result(error=error, source=None)

    with patch("app.agents.company.SearchChainService") as MockService:
        MockService.return_value.search = AsyncMock(return_value=result)
        state = make_state()
        res = await company_agent_node(state)

    assert res["company_events"]["PETR4"] == []
    flag = res["flags"][-1]
    assert isinstance(flag, DataFlag)
    assert flag.source == "search_chain"
    assert flag.severity == Severity.WARNING


@pytest.mark.asyncio
async def test_company_agent_logs_entry(caplog):
    with caplog.at_level(logging.INFO, logger="app.agents.company"):
        with patch("app.agents.company.SearchChainService") as MockService:
            MockService.return_value.search = AsyncMock(return_value=_chain_result())
            await company_agent_node(make_state())
    records = [r for r in caplog.records if r.name == "app.agents.company"]
    assert len(records) >= 1
    rec = records[0]
    assert rec.pipeline_run_id == "run"
    assert rec.morning_note_id == "note"
    assert rec.manager_id == 1
