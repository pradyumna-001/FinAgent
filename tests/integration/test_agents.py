from unittest.mock import AsyncMock, patch

import pytest

from app.agents.company import company_agent_node
from app.agents.macro import macro_agent_node
from app.agents.quant import quant_agent_node
from app.graph.state import DataFlag, create_initial_state
from app.services.search_chain import SearchChainResult
from app.services.yfinance import YfinanceResult
from app.utils.flags import Severity


def make_state():
    state = create_initial_state(
        manager_id=1,
        company_tickers=["PETR4"],
        pipeline_run_id="run-1",
        morning_note_id="note-1"
    )
    state["current_ticker"] = "PETR4"
    return state


@pytest.mark.asyncio
@pytest.mark.serial
async def test_pipeline_all_agents_fail_shares_state():
    """Sequential A1: macro -> company -> quant, all mocked to fail,
    against one shared AgentState. Flags accumulate; freshness keys
    land per agent; state stays internally consistent."""
    state = make_state()

    def merge_result(state: dict, result: dict) -> None:
        """Apply same reducer logic as LangGraph: flags concat, data_freshness merge."""
        if "flags" in result:
            state["flags"].extend(result["flags"])
        if "data_freshness" in result:
            state["data_freshness"].update(result["data_freshness"])
        for k, v in result.items():
            if k not in ("flags", "data_freshness"):
                state[k] = v

    err = DataFlag(
        source="tinysearch", severity=Severity.WARNING, message="TinySearch 500"
    )
    with patch("app.agents.macro.SearchChainService") as M, \
         patch("app.agents.macro.summarize", new=AsyncMock(return_value="")):
        M.return_value.search = AsyncMock(return_value=SearchChainResult(articles=[], source=None, error=err, flags=[]))
        merge_result(state, await macro_agent_node(state))
    assert state["macro_context"] == {"global": None}
    assert len(state["flags"]) == 1
    assert "macro" in state["data_freshness"]

    with patch("app.agents.company.SearchChainService") as C, \
         patch("app.agents.company.summarize", new=AsyncMock(return_value="")):
        C.return_value.search = AsyncMock(return_value=SearchChainResult(articles=[], source=None, error=err, flags=[]))
        merge_result(state, await company_agent_node(state))
    assert state["company_events"] == {"PETR4": []}
    assert len(state["flags"]) == 2
    assert "PETR4" in state["data_freshness"]

    stale_err = DataFlag(
        source="yfinance",
        severity=Severity.FATAL,
        message="Yfinance data 'PETR4' is 48.0h old (max 24h)"
    )
    with patch("app.agents.quant.YfinanceService") as Q:
        Q.return_value.search = AsyncMock(return_value=YfinanceResult(metrics=None, error=stale_err))
        merge_result(state, await quant_agent_node(state))
    assert state["quant_metrics"] == {"PETR4": None}
    assert state["flags"][-1].source == "yfinance"
    assert "48" in state["flags"][-1].message
    assert "PETR4" in state["data_freshness"]

    assert len(state["flags"]) == 3
    assert set(state["data_freshness"]) == {"macro", "PETR4"}
    assert state["manager_id"] == 1
    assert state["company_tickers"] == ["PETR4"]
