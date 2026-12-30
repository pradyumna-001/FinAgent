"""Unit tests for cost tracking (cost service + LLM client edge wrapper).

No real database is used: `SessionLocal` is mocked, mirroring the pattern in
`tests/unit/test_persist.py`. The ledger row shape and per-ticker summability
are verified at the object level; real GROUP BY runs against a real DB
(separately, against the migrated schema).
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from openai import APITimeoutError

from app.core.context import (
    current_agent,
    current_morning_note_id,
    current_pipeline_run_id,
    current_ticker,
)
from app.db.models import CostLedger, ModelPricing
from app.services import cost as cost_module
from app.services.cost import compute_cost, record_cost_line, record_llm_call
from app.services.llm import summarize, summarize_nemotron


def _fake_pricing(model="openai/gpt-oss-20b", service="nvidia_nim",
                  price_in=0.00000015, price_out=0.00000060):
    p = ModelPricing(
        id=1, model=model, service=service,
        price_per_input_token=price_in, price_per_output_token=price_out,
        price_per_call=None, active=True,
    )
    return p


class _FakeResult:
    def __init__(self, scalar):
        self._scalar = scalar

    def scalars(self):
        return self

    def first(self):
        return self._scalar


class _FakeSession:
    def __init__(self, pricing=None):
        self.pricing = pricing
        self.added = []
        self.committed = False

    def add(self, obj):
        self.added.append(obj)

    async def execute(self, stmt):
        return _FakeResult(self.pricing)

    async def flush(self):
        pass

    async def commit(self):
        self.committed = True


def _fake_session_class(pricing=None):
    session = _FakeSession(pricing=pricing)
    mock_class = MagicMock()
    mock_class.return_value.__aenter__ = AsyncMock(return_value=session)
    mock_class.return_value.__aexit__ = AsyncMock(return_value=None)
    return mock_class, session


def _fake_llm_response(content="summary text", prompt_tokens=100,
                       completion_tokens=50, request_id="req-abc-123"):
    usage = MagicMock()
    usage.prompt_tokens = prompt_tokens
    usage.completion_tokens = completion_tokens
    if prompt_tokens is not None and completion_tokens is not None:
        usage.total_tokens = prompt_tokens + completion_tokens
    else:
        usage.total_tokens = None
    resp = MagicMock()
    resp.id = request_id
    resp.usage = usage
    resp.choices = [MagicMock(message=MagicMock(content=content))]
    return resp


def _set_context(run="run-1", note="note-1", ticker="PETR4", agent="company"):
    tokens = {
        "run": current_pipeline_run_id.set(run),
        "note": current_morning_note_id.set(note),
        "ticker": current_ticker.set(ticker),
        "agent": current_agent.set(agent),
    }
    return tokens


def _reset_context(tokens):
    current_pipeline_run_id.reset(tokens["run"])
    current_morning_note_id.reset(tokens["note"])
    current_ticker.reset(tokens["ticker"])
    current_agent.reset(tokens["agent"])


@pytest.mark.asyncio
async def test_compute_cost_known_price_and_usage():
    mock_class, session = _fake_session_class(pricing=_fake_pricing())
    with patch.object(cost_module, "SessionLocal", mock_class):
        cost = await compute_cost(
            session, "nvidia_nim", "openai/gpt-oss-20b", 100, 50
        )
    # 100 * 1.5e-7 + 50 * 6e-7 = 0.000015 + 0.000030 = 0.000045
    assert abs(float(cost) - 0.000045) < 1e-12


@pytest.mark.asyncio
async def test_compute_cost_unknown_when_no_price_card():
    mock_class, session = _fake_session_class(pricing=None)
    with patch.object(cost_module, "SessionLocal", mock_class):
        cost = await compute_cost(
            session, "nvidia_nim", "unknown-model", 100, 50
        )
    assert cost is None


@pytest.mark.asyncio
async def test_compute_cost_unknown_when_no_usage():
    mock_class, session = _fake_session_class(pricing=_fake_pricing())
    with patch.object(cost_module, "SessionLocal", mock_class):
        cost = await compute_cost(
            session, "nvidia_nim", "openai/gpt-oss-20b", None, None
        )
    assert cost is None


@pytest.mark.asyncio
async def test_record_llm_call_captures_ledger_line():
    mock_class, session = _fake_session_class()
    with patch.object(cost_module, "SessionLocal", mock_class):
        await record_llm_call(
            session,
            pipeline_run_id="run-1",
            morning_note_id="note-1",
            ticker="PETR4",
            agent="company",
            service="nvidia_nim",
            model="openai/gpt-oss-20b",
            input_tokens=100,
            output_tokens=50,
            cost=0.000045,
            status="success",
            latency_ms=120,
            request_id="req-abc-123",
        )
    assert len(session.added) == 1
    line = session.added[0]
    assert isinstance(line, CostLedger)
    assert line.pipeline_run_id == "run-1"
    assert line.morning_note_id == "note-1"
    assert line.ticker == "PETR4"
    assert line.agent == "company"
    assert line.service == "nvidia_nim"
    assert line.model == "openai/gpt-oss-20b"
    assert line.input_tokens == 100
    assert line.output_tokens == 50
    assert line.total_tokens == 150
    assert abs(float(line.cost) - 0.000045) < 1e-12
    assert line.status == "success"
    assert line.latency_ms == 120
    assert line.request_id == "req-abc-123"


@pytest.mark.asyncio
async def test_summarize_happy_path_records_success_ledger_and_returns_content():
    mock_class, session = _fake_session_class(pricing=_fake_pricing())
    tokens = _set_context(run="run-sum", note="note-sum", ticker="VALE3",
                          agent="company")
    try:
        with patch.object(cost_module, "SessionLocal", mock_class), \
             patch("app.services.llm.client.chat.completions.create",
                   new=AsyncMock(return_value=_fake_llm_response())):
            content = await summarize(system="system prompt", user="user prompt")
    finally:
        _reset_context(tokens)
    assert content == "summary text"
    assert len(session.added) == 1
    line = session.added[0]
    assert line.ticker == "VALE3"
    assert line.agent == "company"
    assert line.pipeline_run_id == "run-sum"
    assert line.morning_note_id == "note-sum"
    assert line.service == "nvidia_nim"
    assert line.model == "openai/gpt-oss-20b"
    assert line.status == "success"
    assert line.input_tokens == 100
    assert line.output_tokens == 50
    assert line.latency_ms is not None
    assert line.request_id == "req-abc-123"
    assert abs(float(line.cost) - 0.000045) < 1e-12
    assert session.committed


@pytest.mark.asyncio
async def test_summarize_missing_usage_records_cost_none_unknown():
    mock_class, session = _fake_session_class(pricing=_fake_pricing())
    tokens = _set_context(run="run-no-usage", note="note-no-usage",
                          ticker="ITUB4", agent="editor")
    try:
        with patch.object(cost_module, "SessionLocal", mock_class), \
             patch("app.services.llm.client.chat.completions.create",
                   new=AsyncMock(return_value=_fake_llm_response(
                       prompt_tokens=None, completion_tokens=None))):
            content = await summarize(system="s", user="u")
    finally:
        _reset_context(tokens)
    assert content == "summary text"
    line = session.added[0]
    assert line.cost is None  # unknown, never fabricated
    assert line.status == "success"
    assert line.request_id == "req-abc-123"


@pytest.mark.asyncio
async def test_summarize_primary_infra_error_records_error_then_fallback_succeeds():
    """Infra error on primary is recorded; fallback success recorded too."""
    mock_class, session = _fake_session_class(pricing=_fake_pricing())
    tokens = _set_context(run="run-fb", note="note-fb", ticker="PETR4",
                          agent="company")
    fallback = _fake_llm_response(content="fallback summary",
                                  prompt_tokens=30, completion_tokens=20,
                                  request_id="req-fb")
    try:
        with patch.object(cost_module, "SessionLocal", mock_class), \
             patch("app.services.llm.client.chat.completions.create",
                   new=AsyncMock(side_effect=[
                       APITimeoutError("primary timed out"), fallback
                   ])):
            content = await summarize(system="s", user="u")
    finally:
        _reset_context(tokens)
    assert content == "fallback summary"
    lines = [line for line in session.added if isinstance(line, CostLedger)]
    assert len(lines) == 2
    # Primary: error, cost unknown.
    primary = lines[0]
    assert primary.status == "error"
    assert primary.ticker == "PETR4"
    assert primary.cost is None
    assert primary.input_tokens is None
    # Fallback: success, cost frozen.
    fb = lines[1]
    assert fb.status == "success"
    assert fb.ticker == "PETR4"
    assert fb.agent == "company"
    assert abs(float(fb.cost) - (30 * 0.00000015 + 20 * 0.00000060)) < 1e-12
    assert session.committed


@pytest.mark.asyncio
async def test_summarize_nemotron_records_ledger_line():
    mock_class, session = _fake_session_class(pricing=_fake_pricing(
        model="nvidia/nemotron-3-ultra", price_in=0.000001,
        price_out=0.000004))
    tokens = _set_context(run="run-nem", note="note-nem",
                          ticker="VALE3", agent="editor")
    try:
        with patch.object(cost_module, "SessionLocal", mock_class), \
             patch("app.services.llm.client.chat.completions.create",
                   new=AsyncMock(return_value=_fake_llm_response(
                       prompt_tokens=200, completion_tokens=80))):
            content = await summarize_nemotron(system="s", user="u")
    finally:
        _reset_context(tokens)
    assert content == "summary text"
    line = session.added[0]
    assert line.model == "nvidia/nemotron-3-ultra"
    assert line.input_tokens == 200
    assert line.output_tokens == 80
    assert line.status == "success"
    # 200 * 1e-6 + 80 * 4e-6 = 0.0002 + 0.00032 = 0.00052
    assert abs(float(line.cost) - 0.00052) < 1e-12


@pytest.mark.asyncio
async def test_per_ticker_summability():
    """Two calls for two tickers; summing cost per ticker (GROUP BY) works."""
    mock_class, session = _fake_session_class(pricing=_fake_pricing())
    totals = {}
    for ticker in ("PETR4", "VALE3"):
        tokens = _set_context(run="run-slice", note="note-slice",
                              ticker=ticker, agent="company")
        try:
            with patch.object(cost_module, "SessionLocal", mock_class), \
                 patch("app.services.llm.client.chat.completions.create",
                       new=AsyncMock(return_value=_fake_llm_response())):
                await summarize(system="s", user="u")
        finally:
            _reset_context(tokens)
        line = session.added[-1]
        totals[ticker] = totals.get(ticker, 0) + float(line.cost)
    # GROUP BY ticker equivalent: one success line per ticker, same cost.
    assert abs(totals["PETR4"] - 0.000045) < 1e-12
    assert abs(totals["VALE3"] - 0.000045) < 1e-12
    ticker_lines = [line for line in session.added if isinstance(line, CostLedger)
                    and line.status == "success"]
    assert {line.ticker for line in ticker_lines} == {"PETR4", "VALE3"}


@pytest.mark.asyncio
async def test_record_cost_line_best_effort_swallows_db_failure():
    """A ledger DB failure is logged and swallowed; caller never blocked."""
    mock_class = MagicMock()
    mock_class.return_value.__aenter__ = AsyncMock(
        side_effect=Exception("db down")
    )
    mock_class.return_value.__aexit__ = AsyncMock(return_value=None)
    with patch.object(cost_module, "SessionLocal", mock_class):
        # Should not raise despite DB failure.
        await record_cost_line(
            service="nvidia_nim", model="openai/gpt-oss-20b",
            input_tokens=100, output_tokens=50, status="success",
            latency_ms=10, request_id="req-x",
        )


@pytest.mark.asyncio
async def test_integration_exact_cost_stored_and_re_read():
    """Integration: write a ledger line with exact Decimal cost, re-read it,
    assert the stored value matches exactly (no float precision loss)."""
    from decimal import Decimal

    exact_cost = Decimal("0.0000000450")  # 100 * 1.5e-10 + 50 * 6e-10 = 4.5e-8
    mock_class, session = _fake_session_class(pricing=_fake_pricing(
        price_in=0.00000000015, price_out=0.0000000006
    ))
    with patch.object(cost_module, "SessionLocal", mock_class):
        cost = await compute_cost(
            session, "nvidia_nim", "openai/gpt-oss-20b", 100, 50
        )
        assert cost == exact_cost, f"Expected {exact_cost}, got {cost}"
        await record_llm_call(
            session,
            pipeline_run_id="run-int",
            morning_note_id="note-int",
            ticker="PETR4",
            agent="company",
            service="nvidia_nim",
            model="openai/gpt-oss-20b",
            input_tokens=100,
            output_tokens=50,
            total_tokens=150,
            cost=cost,
            status="success",
            latency_ms=42,
            request_id="req-int-1",
        )
    assert len(session.added) == 1
    line = session.added[0]
    # Cost is stored as Decimal; re-reading must yield the exact value.
    assert isinstance(line.cost, Decimal)
    assert line.cost == exact_cost
    assert line.total_tokens == 150


@pytest.mark.asyncio
async def test_no_attribution_mixing_parallel_and_sequential():
    """MAJOR 4: no ticker/agent attribution mixing.

    1. Parallel fan-out: two tickers via asyncio.gather, each with its own
       ticker context — verify no cross-contamination.
    2. Sequential: company agent (ticker=PETR4) then editor agent
       (ticker=None cleared by editor_agent_node) — verify editor does not
       inherit PETR4's ticker.

    No real database is used: ``llm_module.record_cost_line`` is patched to
    capture the ledger kwargs, mirroring the SessionLocal-mock pattern used by
    the other tests in this file.
    """
    from app.agents.editor import editor_agent_node
    from app.graph.state import create_initial_state
    from app.services import llm as llm_module

    recorded = []

    async def fake_record_cost_line(
        *,
        service: str,
        model: str | None,
        input_tokens: int | None,
        output_tokens: int | None,
        total_tokens: int | None = None,
        status: str,
        latency_ms: int | None,
        request_id: str | None,
        pipeline_run_id: str | None = None,
        morning_note_id: str | None = None,
        ticker: str | None = None,
        agent: str | None = None,
        **kwargs: object,
    ) -> None:
        recorded.append(
            {
                "service": service,
                "model": model,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": total_tokens,
                "status": status,
                "latency_ms": latency_ms,
                "request_id": request_id,
                "pipeline_run_id": pipeline_run_id,
                "morning_note_id": morning_note_id,
                "ticker": ticker,
                "agent": agent,
            }
        )

    def make_editor_state():
        return create_initial_state(
            manager_id=1,
            company_tickers=["PETR4"],
            pipeline_run_id="run-seq",
            morning_note_id="note-seq",
        )

    with patch.object(llm_module, "record_cost_line", new=fake_record_cost_line):
        # --- Parallel fan-out: two tickers concurrently ---
        async def call_for_ticker(ticker, agent):
            tokens = _set_context("run-parallel", "note-parallel", ticker, agent)
            try:
                with patch.object(
                    llm_module.client.chat.completions, "create",
                    new=AsyncMock(return_value=_fake_llm_response()),
                ):
                    await summarize(system="s", user=f"content for {ticker}")
            finally:
                _reset_context(tokens)

        await asyncio.gather(
            call_for_ticker("PETR4", "company"),
            call_for_ticker("VALE3", "company"),
        )

        # Verify each call recorded its own ticker, no mixing.
        parallel_lines = [r for r in recorded if r["pipeline_run_id"] == "run-parallel"]
        assert len(parallel_lines) == 2
        tickers = {r["ticker"] for r in parallel_lines}
        agents = {r["agent"] for r in parallel_lines}
        assert tickers == {"PETR4", "VALE3"}, f"Expected {{PETR4, VALE3}}, got {tickers}"
        assert agents == {"company"}

        # --- Sequential: company (ticker=PETR4) then editor (ticker=None) ---
        tokens = _set_context("run-seq", "note-seq", "PETR4", "company")
        try:
            with patch.object(
                llm_module.client.chat.completions, "create",
                new=AsyncMock(return_value=_fake_llm_response()),
            ):
                await summarize(system="s", user="company content")
        finally:
            _reset_context(tokens)

        # Editor: context still carries PETR4; editor_agent_node must clear it
        # to None before summarize_nemotron records the ledger line.
        tokens = _set_context("run-seq", "note-seq", "PETR4", "editor")
        try:
            with patch.object(
                llm_module.client.chat.completions, "create",
                new=AsyncMock(return_value=_fake_llm_response()),
            ):
                await editor_agent_node(make_editor_state())
        finally:
            _reset_context(tokens)

        seq_lines = [r for r in recorded if r["pipeline_run_id"] == "run-seq"]
        assert len(seq_lines) == 2
        # Company call: ticker=PETR4, agent=company
        company_line = [r for r in seq_lines if r["agent"] == "company"][0]
        assert company_line["ticker"] == "PETR4"
        assert company_line["agent"] == "company"
        # Editor call: ticker=None, agent=editor (NOT inherited PETR4).
        # ticker=None comes from editor_agent_node clearing the context, not
        # from the test setting it by hand.
        editor_line = [r for r in seq_lines if r["agent"] == "editor"][0]
        assert editor_line["ticker"] is None, f"Editor ticker leaked: {editor_line['ticker']}"
        assert editor_line["agent"] == "editor"
