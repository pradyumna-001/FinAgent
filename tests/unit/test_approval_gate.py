from unittest.mock import AsyncMock, Mock, patch

import pytest

from app.agents.approval_gate import approval_gate_node
from app.graph.state import create_initial_state
from app.utils.flags import Severity


def _mock_chat_id_session(chat_id: int | None) -> Mock:
    result = Mock()
    result.scalar_one_or_none.return_value = chat_id
    session = Mock()
    session.begin = Mock(return_value=session)
    session.execute = AsyncMock(return_value=result)
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=None)
    return Mock(return_value=session)


@pytest.mark.asyncio
async def test_approval_gate_node_no_recommendations() -> None:
    state = create_initial_state(
        manager_id=1,
        company_tickers=["PETR4"],
        pipeline_run_id="run-1",
        morning_note_id="1",
    )
    state["recommendations"] = {}

    with patch("app.agents.approval_gate.SessionLocal", _mock_chat_id_session(None)):
        result = await approval_gate_node(state)
    assert "flags" in result
    assert len(result["flags"]) == 1
    assert result["flags"][0].source == "approval_gate_node"
    assert result["flags"][0].severity == Severity.FATAL
    assert "no recommendations in state" in result["flags"][0].message
    assert "data_freshness" in result
    assert "approval_gate" in result["data_freshness"]
    assert not ("manager_decision" in result or "decision_channel" in result)


@pytest.mark.asyncio
async def test_approval_gate_node_invalid_decision() -> None:
    state = create_initial_state(
        manager_id=1,
        company_tickers=["PETR4"],
        pipeline_run_id="run-1",
        morning_note_id="1",
    )
    state["recommendation_id"] = {"PETR4": 123}
    state["recommendations"] = {
        "PETR4": {
            "action": "buy",
            "confidence": 0.9,
            "justification": "Strong fundamentals"
        }
    }

    with patch("app.agents.approval_gate.interrupt") as mock_interrupt, \
         patch("app.agents.approval_gate.session_write_decision") as mock_write, \
         patch("app.agents.approval_gate.SessionLocal", _mock_chat_id_session(None)):

        mock_interrupt.return_value = "invalid_decision"
        mock_write.return_value = None
        result = await approval_gate_node(state)
        payload = mock_interrupt.call_args[0][0]

        assert "recommendations" in payload
        assert "recommendation_ids" in payload
        assert "manager_chat_id" in payload
        assert payload["recommendations"]["PETR4"]["action"] == "buy"
        assert payload["recommendation_ids"]["PETR4"] == 123

        assert "flags" in result
        assert len(result["flags"]) == 1
        assert result["flags"][0].source == "approval_gate_node"
        assert result["flags"][0].severity == Severity.FATAL
        assert "invalid manager decision" in result["flags"][0].message
        assert "data_freshness" in result
        assert "approval_gate" in result["data_freshness"]


@pytest.mark.asyncio
async def test_approval_gate_node_valid_decision() -> None:
    state = create_initial_state(
        manager_id=1,
        company_tickers=["PETR4"],
        pipeline_run_id="run-1",
        morning_note_id="1",
    )
    state["recommendation_id"] = {"PETR4": 123}
    state["recommendations"] = {
        "PETR4": {
            "action": "buy",
            "confidence": 0.9,
            "justification": "Strong fundamentals"
        }
    }

    with patch("app.agents.approval_gate.interrupt") as mock_interrupt, \
         patch("app.agents.approval_gate.session_write_decision") as mock_write, \
         patch("app.agents.approval_gate.SessionLocal", _mock_chat_id_session(12345)):

        mock_interrupt.return_value = "approved"
        mock_write.return_value = None
        result = await approval_gate_node(state)

        mock_interrupt.assert_called_once()
        payload = mock_interrupt.call_args[0][0]
        assert "recommendations" in payload
        assert "recommendation_ids" in payload
        assert "manager_chat_id" in payload
        assert payload["recommendations"]["PETR4"]["action"] == "buy"
        assert payload["recommendation_ids"]["PETR4"] == 123
        assert payload["manager_chat_id"] == 12345

        assert result["manager_decision"] == "approved"
        assert result["decision_channel"] == "telegram"
        assert result["manager_chat_id"] == 12345
        assert "flags" in result
        assert len(result["flags"]) == 0
        assert "data_freshness" in result
        assert "approval_gate" in result["data_freshness"]
