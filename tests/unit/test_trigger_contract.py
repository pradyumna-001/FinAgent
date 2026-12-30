"""Contract tests for the canonical morning_note_id (#204)."""

import pytest
from pydantic import ValidationError

from app.schemas.pipeline import TriggerResponse


def test_trigger_response_morning_note_id_is_int() -> None:
    response = TriggerResponse(morning_note_id=42, portfolio_id=100, tickers_count=3)
    payload = response.model_dump(mode="json")
    assert payload["morning_note_id"] == 42
    assert isinstance(payload["morning_note_id"], int)


def test_trigger_response_rejects_uuid_morning_note_id() -> None:
    with pytest.raises(ValidationError):
        TriggerResponse(
            morning_note_id="3fa85f64-5717-4562-b3fc-2c963f66afa6",  # type: ignore[arg-type]
            portfolio_id=100,
            tickers_count=3,
        )
