"""Contract tests for the morning-notes list payload (#203)."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api.routes.morning_notes import list_morning_notes
from app.db.models import Manager


class _Row:
    def __init__(self, mapping: dict) -> None:
        self._mapping = mapping


@pytest.mark.asyncio
async def test_list_includes_ticker_and_company_name() -> None:
    rows = [
        _Row({
            "id": 7,
            "generated_at": "2026-12-21T09:00:00Z",
            "note_text": "note",
            "status": "completed",
            "ticker": "PETR4",
            "company_name": "Petrobras",
        })
    ]
    queries: list[str] = []

    async def fake_execute(statement, params=None):
        queries.append(str(statement))
        return rows

    session = SimpleNamespace(execute=AsyncMock(side_effect=fake_execute))

    @asynccontextmanager
    async def fake_begin():
        yield

    session.begin = fake_begin
    manager = Manager(id=2, name="Alice", email="alice@example.com", is_admin=False)

    result = await list_morning_notes(session, manager)  # type: ignore[arg-type]

    assert result[0]["ticker"] == "PETR4"
    assert result[0]["company_name"] == "Petrobras"
    list_query = queries[-1]
    assert "LEFT JOIN companies" in list_query
    assert "c.ticker AS ticker" in list_query
