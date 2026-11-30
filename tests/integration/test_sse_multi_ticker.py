import sys
from unittest.mock import AsyncMock, MagicMock, patch

# Mock psycopg/libpq before app.graph.pipeline imports it
sys.modules["psycopg"] = MagicMock()
sys.modules["psycopg.pq"] = MagicMock()
sys.modules["langgraph.checkpoint.postgres"] = MagicMock()
sys.modules["langgraph.checkpoint.postgres.aio"] = MagicMock()

import asyncio  # noqa: E402
import json  # noqa: E402
from datetime import UTC, datetime  # noqa: E402

import pytest  # noqa: E402
from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402
from langgraph.graph import END, START, StateGraph  # noqa: E402

from app.agents.company import company_agent_node  # noqa: E402
from app.agents.editor import editor_agent_node  # noqa: E402
from app.agents.macro import macro_agent_node  # noqa: E402
from app.agents.persist import persist_recommendation_node  # noqa: E402
from app.agents.quant import quant_agent_node  # noqa: E402
from app.agents.risk import risk_agent_node  # noqa: E402
from app.graph.pipeline import (  # noqa: E402
    company_wrapper,
    quant_wrapper,
    risk_wrapper,
)
from app.graph.state import (  # noqa: E402
    AgentState,
    InvalidStateError,
    create_initial_state_multi,
)
from app.services.sse import sse_service  # noqa: E402
from app.services.tavily import TavilyArticle, TavilyResult  # noqa: E402
from app.services.yfinance import QuoteMetrics, YfinanceResult  # noqa: E402


def _tavily_ok():
    return TavilyResult(
        articles=[TavilyArticle(
            title="Test Article",
            content="Test content",
            url="https://example.test"
        )],
        error=None
    )


def _quant_ok():
    return YfinanceResult(
        metrics=QuoteMetrics(
            pl=8.0, ev_ebitda=6.5, p_vpa=1.2,
            dividend_yield=0.05, dev_ibov=0.01,
            fetched_at=datetime.now(UTC).isoformat(),
            market_time=datetime.now(UTC)
        ),
        error=None
    )


RISK_JSON = '[{"probability": 0.3, "impact": "medium", "description": "Test risk", "severity": "WARNING"}]'

EDITOR_JSON = json.dumps({
    "morning_note": "Test morning note content",
    "recommendations": {"PETR4": {"action": "buy", "justification": "Test reason", "confidence": 0.85}, "VALE3": {"action": "keep", "justification": "Hold steady", "confidence": 0.80}},
    "confidence_scores": {
        "PETR4": {"macro": 0.9, "company": 0.85, "quant": 0.88, "risk": 0.82, "overall": 0.86},
        "VALE3": {"macro": 0.88, "company": 0.82, "quant": 0.85, "risk": 0.79, "overall": 0.84}
    }
})


def validated_node(node_fn, name: str):
    async def wrapper(state: AgentState) -> AgentState:
        InvalidStateError().validate(state)
        return await node_fn(state)
    wrapper.__name__ = name
    return wrapper


@pytest.fixture
def patched_services():
    """Patch external services (Tavily, Yfinance, LLM summarizers)."""
    with (
        patch("app.agents.macro.TavilyService") as MacroT,
        patch("app.agents.company.TavilyService") as CompT,
        patch("app.agents.quant.YfinanceService") as Yf,
        patch("app.agents.macro.summarize", new=AsyncMock(return_value="mac")),
        patch("app.agents.company.summarize", new=AsyncMock(return_value="comp")),
        patch("app.agents.risk.summarize", new=AsyncMock(return_value=RISK_JSON)),
        patch("app.agents.editor.summarize_nemotron", new=AsyncMock(return_value=EDITOR_JSON)),
    ):
        MacroT.return_value.search = AsyncMock(return_value=_tavily_ok())
        CompT.return_value.search = AsyncMock(return_value=_tavily_ok())
        Yf.return_value.search = AsyncMock(return_value=_quant_ok())
        yield


@pytest.fixture
def test_graph(patched_services):
    """Create a test graph mirroring pipeline.py's wrapper node structure."""
    mock_persist = AsyncMock(return_value={
        "recommendation_id": {"PETR4": 1, "VALE3": 2},
        "decision_channel": None,
        "data_freshness": {"persist": datetime.now(UTC)},
        "flags": []
    })
    mock_consolidate = AsyncMock(return_value={
        "sector_weights": {},
        "portfolio_risk_flags": [],
        "portfolio_data_flags": [],
        "data_freshness": {"portfolio": datetime.now(UTC)},
        "flags": []
    })

    builder = StateGraph(AgentState)
    builder.add_node("macro", validated_node(macro_agent_node, "macro"))
    builder.add_node("company_wrapper", validated_node(company_wrapper, "company_wrapper"))
    builder.add_node("quant_wrapper", validated_node(quant_wrapper, "quant_wrapper"))
    builder.add_node("risk_wrapper", validated_node(risk_wrapper, "risk_wrapper"))
    builder.add_node("consolidate", validated_node(mock_consolidate, "consolidate"))
    builder.add_node("editor", validated_node(editor_agent_node, "editor"))
    builder.add_node("persist", validated_node(mock_persist, "persist"))

    builder.add_edge(START, "macro")
    builder.add_edge("macro", "company_wrapper")
    builder.add_edge("company_wrapper", "quant_wrapper")
    builder.add_edge("quant_wrapper", "risk_wrapper")
    builder.add_edge("risk_wrapper", "consolidate")
    builder.add_edge("consolidate", "editor")
    builder.add_edge("editor", "persist")
    builder.add_edge("persist", END)

    return builder.compile(checkpointer=InMemorySaver())


@pytest.mark.asyncio
async def test_sse_multi_ticker_consolidated_events(test_graph, patched_services):
    """Test that wrapper nodes emit consolidated agent_completed events with
    tickers array, ticker_count, duration_ms, and avg_confidence_score."""
    pipeline_run_id = "test-run-multi-ticker-123"
    morning_note_id = "test-note-multi-ticker-123"
    tickers = ["PETR4", "VALE3", "ITUB4"]

    state = create_initial_state_multi(
        manager_id=1,
        company_tickers=tickers,
        pipeline_run_id=pipeline_run_id,
        morning_note_id=morning_note_id
    )

    event_queue = asyncio.Queue()

    async def collect_events():
        async for event in sse_service.subscribe(pipeline_run_id):
            await event_queue.put(event)
            if event.get("event_type") == "note_ready":
                break

    collector_task = asyncio.create_task(collect_events())
    await asyncio.sleep(0.01)

    graph_task = asyncio.create_task(test_graph.ainvoke(
        state,
        config={"configurable": {"thread_id": pipeline_run_id}}
    ))

    await graph_task

    try:
        await asyncio.wait_for(collector_task, timeout=10.0)
    except asyncio.TimeoutError:
        pytest.fail("SSE event collection timed out")

    events = []
    while not event_queue.empty():
        events.append(event_queue.get_nowait())

    # Find consolidated agent_completed events from wrapper nodes (they have "tickers" key)
    # Individual agent nodes also emit per-ticker agent_completed without "tickers"
    wrapper_completed = [e for e in events if e["event_type"] == "agent_completed" and "tickers" in e]
    assert len(wrapper_completed) == 3

    wrapper_names = sorted([e["agent_name"] for e in wrapper_completed])
    assert wrapper_names == ["company", "quant", "risk"]

    # Each wrapper agent_completed should have tickers array, ticker_count, duration_ms, avg_confidence_score
    for event in wrapper_completed:
        assert event["tickers"] == tickers
        assert event["ticker_count"] == len(tickers)
        assert isinstance(event["duration_ms"], int)
        assert event["duration_ms"] >= 0
        assert isinstance(event["avg_confidence_score"], float)
        assert "timestamp" in event

    # note_ready should have tickers array
    note_ready = next(e for e in events if e["event_type"] == "note_ready")
    assert note_ready["tickers"] == tickers
    assert note_ready["morning_note_id"] == morning_note_id


@pytest.mark.asyncio
async def test_sse_multi_ticker_avg_confidence_score(test_graph, patched_services):
    """Test that avg_confidence_score is computed from per-ticker confidence."""
    pipeline_run_id = "test-run-avg-conf-123"
    morning_note_id = "test-note-avg-conf-123"
    tickers = ["PETR4", "VALE3"]

    state = create_initial_state_multi(
        manager_id=1,
        company_tickers=tickers,
        pipeline_run_id=pipeline_run_id,
        morning_note_id=morning_note_id
    )

    event_queue = asyncio.Queue()

    async def collect_events():
        async for event in sse_service.subscribe(pipeline_run_id):
            await event_queue.put(event)
            if event.get("event_type") == "note_ready":
                break

    collector_task = asyncio.create_task(collect_events())
    await asyncio.sleep(0.01)

    graph_task = asyncio.create_task(test_graph.ainvoke(
        state,
        config={"configurable": {"thread_id": pipeline_run_id}}
    ))

    await graph_task

    try:
        await asyncio.wait_for(collector_task, timeout=10.0)
    except asyncio.TimeoutError:
        pytest.fail("SSE event collection timed out")

    events = []
    while not event_queue.empty():
        events.append(event_queue.get_nowait())

    company_completed = next(e for e in events
                            if e["event_type"] == "agent_completed"
                            and e.get("agent_name") == "company"
                            and "tickers" in e)

    # avg_confidence_score should be a float between 0 and 1
    assert 0.0 <= company_completed["avg_confidence_score"] <= 1.0
    assert company_completed["ticker_count"] == len(tickers)
