"""Unit tests for finalize_morning_note_node (multi-ticker)."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.agents.finalize import finalize_morning_note_node
from app.graph.state import create_initial_state
from app.utils.flags import Severity


@pytest.mark.asyncio
async def test_finalize_skips_on_rejected() -> None:
    state = create_initial_state(
        manager_id=1,
        company_tickers=["PETR4"],
        pipeline_run_id="run-1",
        morning_note_id="1",
    )
    state["manager_decision"] = "rejected"
    result = await finalize_morning_note_node(state)
    assert result.get("flags", []) == []
    assert "data_freshness" in result
    assert "finalize" in result["data_freshness"]


@pytest.mark.asyncio
async def test_finalize_skips_on_partial() -> None:
    state = create_initial_state(
        manager_id=1,
        company_tickers=["PETR4"],
        pipeline_run_id="run-1",
        morning_note_id="1",
    )
    state["manager_decision"] = "partial"
    result = await finalize_morning_note_node(state)
    assert result.get("flags", []) == []
    assert "data_freshness" in result
    assert "finalize" in result["data_freshness"]


@pytest.mark.asyncio
async def test_finalize_skips_on_none() -> None:
    state = create_initial_state(
        manager_id=1,
        company_tickers=["PETR4"],
        pipeline_run_id="run-1",
        morning_note_id="1",
    )
    state["manager_decision"] = None
    result = await finalize_morning_note_node(state)
    assert result.get("flags", []) == []
    assert "data_freshness" in result
    assert "finalize" in result["data_freshness"]


@pytest.mark.asyncio
async def test_finalize_missing_morning_note_id() -> None:
    state = create_initial_state(
        manager_id=1,
        company_tickers=["PETR4"],
        pipeline_run_id="run-1",
        morning_note_id="1",
    )
    state["manager_decision"] = "approved"
    state["morning_note_id"] = None  # type: ignore[typeddict-item]
    result = await finalize_morning_note_node(state)
    assert result.get("flags", []) == []
    assert "data_freshness" in result
    assert "finalize" in result["data_freshness"]


@pytest.mark.asyncio
async def test_finalize_success() -> None:
    state = create_initial_state(
        manager_id=1,
        company_tickers=["PETR4"],
        pipeline_run_id="run-1",
        morning_note_id="1",
    )
    state["manager_decision"] = "approved"

    with patch("app.agents.finalize.SessionLocal") as mock_session_class:
        mock_session = AsyncMock()
        mock_txn = AsyncMock()
        mock_txn.__aenter__ = AsyncMock(return_value=mock_session)
        mock_txn.__aexit__ = AsyncMock(return_value=None)
        mock_session.begin = lambda: mock_txn
        mock_session_class.return_value.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session_class.return_value.__aexit__ = AsyncMock(return_value=None)
        mock_session.execute = AsyncMock()

        result = await finalize_morning_note_node(state)

    assert result["flags"] == []
    assert "data_freshness" in result
    assert "finalize" in result["data_freshness"]
    mock_session.execute.assert_called()


@pytest.mark.asyncio
async def test_ping_fires_on_successful_completion() -> None:
    state = create_initial_state(
        manager_id=1,
        company_tickers=["PETR4"],
        pipeline_run_id="run-1",
        morning_note_id="1",
    )
    state["manager_decision"] = "approved"

    mock_session = AsyncMock()
    mock_result = AsyncMock()
    mock_result.rowcount = 1
    mock_session.execute = AsyncMock(return_value=mock_result)
    mock_txn = AsyncMock()
    mock_txn.__aenter__ = AsyncMock(return_value=mock_session)
    mock_txn.__aexit__ = AsyncMock(return_value=None)
    mock_session.begin = lambda: mock_txn
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=None)

    with (
        patch("app.agents.finalize.SessionLocal", return_value=mock_session),
        patch("app.agents.finalize.httpx.get", return_value=MagicMock(status_code=200)) as mock_get,
        patch("app.agents.finalize.settings.HEALTHCHECKS_IO_URL", "http://example.com/ping"),
    ):
        result = await finalize_morning_note_node(state)

    mock_get.assert_called_once()
    assert result["flags"] == []
    assert "data_freshness" in result


@pytest.mark.asyncio
async def test_ping_not_fired_on_no_healthcheck_url() -> None:
    state = create_initial_state(
        manager_id=1,
        company_tickers=["PETR4"],
        pipeline_run_id="run-1",
        morning_note_id="1",
    )
    state["manager_decision"] = "approved"

    mock_session = AsyncMock()
    mock_result = AsyncMock()
    mock_result.rowcount = 1
    mock_session.execute = AsyncMock(return_value=mock_result)
    mock_txn = AsyncMock()
    mock_txn.__aenter__ = AsyncMock(return_value=mock_session)
    mock_txn.__aexit__ = AsyncMock(return_value=None)
    mock_session.begin = lambda: mock_txn
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=None)

    with (
        patch("app.agents.finalize.SessionLocal", return_value=mock_session),
        patch("app.agents.finalize.httpx.get") as mock_get,
        patch("app.agents.finalize.settings.HEALTHCHECKS_IO_URL", None),
    ):
        result = await finalize_morning_note_node(state)

    mock_get.assert_not_called()
    assert result["flags"] == []
    assert "data_freshness" in result


@pytest.mark.asyncio
async def test_ping_failure_dataflag_no_exception() -> None:
    state = create_initial_state(
        manager_id=1,
        company_tickers=["PETR4"],
        pipeline_run_id="run-1",
        morning_note_id="1",
    )
    state["manager_decision"] = "approved"

    mock_session = AsyncMock()
    mock_result = AsyncMock()
    mock_result.rowcount = 1
    mock_session.execute = AsyncMock(return_value=mock_result)
    mock_txn = AsyncMock()
    mock_txn.__aenter__ = AsyncMock(return_value=mock_session)
    mock_txn.__aexit__ = AsyncMock(return_value=None)
    mock_session.begin = lambda: mock_txn
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=None)

    with (
        patch("app.agents.finalize.SessionLocal", return_value=mock_session),
        patch("app.agents.finalize.httpx.get", side_effect=httpx.RequestError("Network error")),
        patch("app.agents.finalize.settings.HEALTHCHECKS_IO_URL", "http://example.com/ping"),
    ):
        result = await finalize_morning_note_node(state)

    assert any(getattr(flag, "severity", None) == Severity.WARNING for flag in result["flags"])
