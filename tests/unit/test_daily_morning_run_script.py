from types import SimpleNamespace

import pytest

from scripts import daily_morning_run


class _AsyncContext:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeSession(_AsyncContext):
    def __init__(self, company_id: int | None = None):
        self.company_id = company_id
        self.added = None
        self.executed = []

    async def execute(self, statement, params=None):
        self.executed.append((statement, params))
        if self.company_id is not None:
            return SimpleNamespace(scalar_one_or_none=lambda: None)
        return SimpleNamespace(rowcount=1)

    async def scalar(self, statement, params=None):
        return self.company_id

    def add(self, value):
        self.added = value

    async def flush(self):
        self.added.id = 456

    def begin(self):
        return _AsyncContext()


class FailingGraph:
    async def ainvoke(self, initial, config):
        assert initial["morning_note_id"] == "456"
        raise RuntimeError("pipeline exploded")


@pytest.mark.asyncio
async def test_run_for_portfolio_returns_skipped_when_no_tickers(monkeypatch):
    async def no_tickers(portfolio_id, manager_id):
        return []

    monkeypatch.setattr(daily_morning_run, "get_portfolio_tickers", no_tickers)

    result = await daily_morning_run.run_for_portfolio(
        FailingGraph(),
        manager_id=1,
        portfolio_id=10,
        manager_chat_id=100,
    )

    assert result == "skipped"


@pytest.mark.asyncio
async def test_run_for_portfolio_uses_database_id_and_marks_failed(monkeypatch):
    async def tickers(portfolio_id, manager_id):
        return ["PETR4"]

    claim_session = FakeSession(company_id=123)
    failed_session = FakeSession()
    sessions = iter([claim_session, failed_session])

    monkeypatch.setattr(daily_morning_run, "get_portfolio_tickers", tickers)
    monkeypatch.setattr(daily_morning_run, "SessionLocal", lambda: next(sessions))

    result = await daily_morning_run.run_for_portfolio(
        FailingGraph(),
        manager_id=1,
        portfolio_id=10,
        manager_chat_id=100,
    )

    assert result == "failed"
    assert claim_session.added is not None
    assert str(claim_session.added.id) == "456"
    assert claim_session.added.status == "generating"
    assert failed_session.executed[-1][1]["status"] == "failed"
    assert failed_session.executed[-1][1]["morning_note_id"] == 456
