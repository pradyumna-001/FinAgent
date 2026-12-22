"""Contract tests for the morning-note detail payload.

The frontend note screen (Fatia 2) renders per-ticker recommendations from
the detail response, so it must expose the ``recommendations`` JSONB
({ticker: {action, justification, confidence}}), not only the single
legacy ``recommendation`` row.
"""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api.routes.morning_notes import read_morning_note
from app.db.models import Manager


def _note(**overrides):
    base = dict(
        id=7,
        generated_at="2026-12-22T09:00:00Z",
        note_text="note",
        status="completed",
        confidence_scores={"PETR4": {"editor": 0.35}},
        data_freshness={},
        flags=[],
        pipeline_run_id="run-1",
        recommendations={
            "PETR4": {"action": "keep", "justification": "DY alto", "confidence": 0.35},
            "VALE3": {"action": "buy", "justification": "minério", "confidence": 0.6},
        },
        recommendation=None,
        manager=SimpleNamespace(name="Alice"),
        company=SimpleNamespace(ticker="PETR4", name="Petrobras"),
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _session(note):
    calls = {"n": 0}

    async def fake_execute(statement, params=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return None  # SET LOCAL
        return SimpleNamespace(scalar_one_or_none=lambda: note)

    session = SimpleNamespace(execute=AsyncMock(side_effect=fake_execute))

    @asynccontextmanager
    async def fake_begin():
        yield

    session.begin = fake_begin
    return session


@pytest.mark.asyncio
async def test_detail_exposes_per_ticker_recommendations() -> None:
    manager = Manager(id=2, name="Alice", email="alice@example.com", is_admin=False)
    result = await read_morning_note(7, _session(_note()), manager)  # type: ignore[arg-type]

    assert result["recommendations"]["PETR4"]["action"] == "keep"
    assert result["recommendations"]["VALE3"]["confidence"] == 0.6
    assert result["company_ticker"] == "PETR4"


@pytest.mark.asyncio
async def test_detail_recommendations_defaults_to_empty_dict() -> None:
    manager = Manager(id=2, name="Alice", email="alice@example.com", is_admin=False)
    note = _note(recommendations=None, company=None)
    result = await read_morning_note(7, _session(note), manager)  # type: ignore[arg-type]

    assert result["recommendations"] == {}
    assert result["company_ticker"] is None
    assert result["company_name"] is None
