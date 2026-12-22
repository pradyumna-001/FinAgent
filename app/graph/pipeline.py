import asyncio
import time
from datetime import UTC, datetime
from typing import Any, cast

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Send

from app.agents.approval_gate import approval_gate_node
from app.agents.company import company_agent_node
from app.agents.consolidate import consolidate_node
from app.agents.editor import editor_agent_node
from app.agents.finalize import finalize_morning_note_node
from app.agents.macro import macro_agent_node
from app.agents.persist import persist_recommendation_node
from app.agents.quant import quant_agent_node
from app.agents.risk import risk_agent_node
from app.agents.send import send_note_node
from app.agents.send_full_note import send_full_note_node
from app.graph.serialization import get_serializer
from app.graph.state import AgentState, InvalidStateError, create_initial_state
from app.services.sse import sse_service


def validated_node(node_fn, name: str):
    async def wrapper(state: AgentState) -> AgentState:
        InvalidStateError().validate(state)
        return await node_fn(state)
    wrapper.__name__ = name
    return wrapper


def fan_out_company(state: AgentState) -> list[Send]:
    """Fan out to company agent for each ticker."""
    base = {k: v for k, v in state.items() if k != "company_tickers"}
    return [
        Send("company", {**base, "current_ticker": t, "company_tickers": [t]})
        for t in state["company_tickers"]
    ]


def fan_out_quant(state: AgentState) -> list[Send]:
    """Fan out to quant agent for each ticker."""
    base = {k: v for k, v in state.items() if k != "company_tickers"}
    return [
        Send("quant", {**base, "current_ticker": t, "company_tickers": [t]})
        for t in state["company_tickers"]
    ]


def fan_out_risk(state: AgentState) -> list[Send]:
    """Fan out to risk agent for each ticker."""
    base = {k: v for k, v in state.items() if k != "company_tickers"}
    return [
        Send("risk", {**base, "current_ticker": t, "company_tickers": [t]})
        for t in state["company_tickers"]
    ]


async def company_wrapper(state: AgentState) -> dict:
    """Runs company agent for all tickers via asyncio.gather, merges per-ticker
    results, and emits consolidated agent_completed SSE event with tickers array,
    ticker_count, duration_ms, and avg_confidence_score."""
    tickers = state["company_tickers"]
    base = {k: v for k, v in state.items() if k != "company_tickers"}

    start = time.perf_counter()
    results = await asyncio.gather(*[
        company_agent_node(cast(AgentState, {**base, "current_ticker": t, "company_tickers": [t]}))
        for t in tickers
    ])

    merged: dict[str, Any] = {
        "company_events": {},
        "data_freshness": {},
        "flags": [],
        "confidence_scores": {}
    }

    for result in results:
        merged["company_events"].update(cast(dict, result.get("company_events", {})))
        merged["data_freshness"].update(cast(dict, result.get("data_freshness", {})))
        merged["flags"].extend(cast(list, result.get("flags", [])))
        merged["confidence_scores"].update(cast(dict, result.get("confidence_scores", {})))

    elapsed_ms = round((time.perf_counter() - start) * 1000)
    confidences = cast(dict, merged.get("confidence_scores", {}))
    avg_conf = sum(confidences.get(t, 1.0) for t in tickers) / len(tickers) if tickers else 1.0

    await sse_service.emit_event(
        state["pipeline_run_id"],
        {
            "event_type": "agent_completed",
            "agent_name": "company",
            "tickers": tickers,
            "ticker_count": len(tickers),
            "duration_ms": elapsed_ms,
            "avg_confidence_score": round(avg_conf, 2),
            "timestamp": datetime.now(UTC).isoformat()
        }
    )

    return merged


async def quant_wrapper(state: AgentState) -> dict:
    """Runs quant agent for all tickers via asyncio.gather, merges per-ticker
    results, and emits consolidated agent_completed SSE event with tickers array,
    ticker_count, duration_ms, and avg_confidence_score."""
    tickers = state["company_tickers"]
    base = {k: v for k, v in state.items() if k != "company_tickers"}

    start = time.perf_counter()
    results = await asyncio.gather(*[
        quant_agent_node(cast(AgentState, {**base, "current_ticker": t, "company_tickers": [t]}))
        for t in tickers
    ])

    merged: dict[str, Any] = {
        "quant_metrics": {},
        "data_freshness": {},
        "flags": [],
        "confidence_scores": {}
    }

    for result in results:
        merged["quant_metrics"].update(cast(dict, result.get("quant_metrics", {})))
        merged["data_freshness"].update(cast(dict, result.get("data_freshness", {})))
        merged["flags"].extend(cast(list, result.get("flags", [])))
        merged["confidence_scores"].update(cast(dict, result.get("confidence_scores", {})))

    elapsed_ms = round((time.perf_counter() - start) * 1000)
    confidences = cast(dict, merged.get("confidence_scores", {}))
    avg_conf = sum(confidences.get(t, 1.0) for t in tickers) / len(tickers) if tickers else 1.0

    await sse_service.emit_event(
        state["pipeline_run_id"],
        {
            "event_type": "agent_completed",
            "agent_name": "quant",
            "tickers": tickers,
            "ticker_count": len(tickers),
            "duration_ms": elapsed_ms,
            "avg_confidence_score": round(avg_conf, 2),
            "timestamp": datetime.now(UTC).isoformat()
        }
    )
    return merged


async def risk_wrapper(state: AgentState) -> dict:
    """Runs risk agent for all tickers via asyncio.gather, merges per-ticker
    results, and emits consolidated agent_completed SSE event with tickers array,
    ticker_count, duration_ms, and avg_confidence_score."""
    tickers = state["company_tickers"]
    base = {k: v for k, v in state.items() if k != "company_tickers"}

    start = time.perf_counter()
    results = await asyncio.gather(*[
        risk_agent_node(cast(AgentState, {**base, "current_ticker": t, "company_tickers": [t]}))
        for t in tickers
    ])

    merged: dict[str, Any] = {
        "risk_flags": {},
        "data_freshness": {},
        "flags": [],
        "confidence_scores": {}
    }

    for result in results:
        merged["risk_flags"].update(cast(dict, result.get("risk_flags", {})))
        merged["data_freshness"].update(cast(dict, result.get("data_freshness", {})))
        merged["flags"].extend(cast(list, result.get("flags", [])))
        merged["confidence_scores"].update(cast(dict, result.get("confidence_scores", {})))

    elapsed_ms = round((time.perf_counter() - start) * 1000)
    confidences = cast(dict, merged.get("confidence_scores", {}))
    avg_conf = sum(confidences.get(t, 1.0) for t in tickers) / len(tickers) if tickers else 1.0

    await sse_service.emit_event(
        state["pipeline_run_id"],
        {
            "event_type": "agent_completed",
            "agent_name": "risk",
            "tickers": tickers,
            "ticker_count": len(tickers),
            "duration_ms": elapsed_ms,
            "avg_confidence_score": round(avg_conf, 2),
            "timestamp": datetime.now(UTC).isoformat()
        }
    )
    return merged


builder = StateGraph(AgentState)

# Macro runs once (global context)
builder.add_node("macro", validated_node(macro_agent_node, "macro"))

# Wrapper nodes (consolidated SSE per agent type)
builder.add_node("company_wrapper", validated_node(company_wrapper, "company_wrapper"))
builder.add_node("quant_wrapper", validated_node(quant_wrapper, "quant_wrapper"))
builder.add_node("risk_wrapper", validated_node(risk_wrapper, "risk_wrapper"))

# Consolidate runs once on merged per-ticker state
builder.add_node("consolidate", validated_node(consolidate_node, "consolidate"))

# Editor runs once on full state (per-ticker + portfolio)
builder.add_node("editor", validated_node(editor_agent_node, "editor"))

# Persistence & delivery (unchanged)
builder.add_node("persist", validated_node(persist_recommendation_node, "persist"))
builder.add_node("send", validated_node(send_note_node, "send"))
builder.add_node("send_full_note", validated_node(send_full_note_node, "send_full_note"))
builder.add_node("approval_gate", validated_node(approval_gate_node, "approval_gate"))
builder.add_node("finalize", validated_node(finalize_morning_note_node, "finalize"))

# Edges
builder.add_edge(START, "macro")

# Wrapper chain: macro -> company_wrapper -> quant_wrapper -> risk_wrapper -> consolidate
builder.add_edge("macro", "company_wrapper")
builder.add_edge("company_wrapper", "quant_wrapper")
builder.add_edge("quant_wrapper", "risk_wrapper")
builder.add_edge("risk_wrapper", "consolidate")

# risk -> consolidate -> editor -> persist -> send -> send_full_note -> approval_gate -> finalize
builder.add_edge("consolidate", "editor")
builder.add_edge("editor", "persist")
builder.add_edge("persist", "send")
builder.add_edge("send", "send_full_note")
builder.add_edge("send_full_note", "approval_gate")
builder.add_edge("approval_gate", "finalize")
builder.add_edge("finalize", END)


def compile_graph(checkpointer) -> CompiledStateGraph:
    return builder.compile(checkpointer=checkpointer)


# Create dev_graph with custom serializer for DataFlag and Severity
_dev_saver = InMemorySaver()
_dev_saver.serde = get_serializer()
dev_graph = builder.compile(checkpointer=_dev_saver)

__all__ = ["compile_graph", "dev_graph", "create_initial_state"]
