from types import SimpleNamespace

import pytest

from app.core.config import settings
from scripts import capture_telegram_chat_id as capture_script


class FakeBot:
    def __init__(self, updates):
        self.updates = updates

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def get_updates(self, allowed_updates):
        assert allowed_updates == ["message"]
        return self.updates


class FakeSession:
    def __init__(self):
        self.executed = []
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def execute(self, statement, params=None):
        self.executed.append((statement, params))
        return SimpleNamespace(rowcount=1)

    async def commit(self):
        self.committed = True


def _update(update_id: int, message_text: str | None, chat_id: int):
    message = (
        None
        if message_text is None
        else SimpleNamespace(text=message_text, chat=SimpleNamespace(id=chat_id))
    )
    return SimpleNamespace(update_id=update_id, message=message)


@pytest.mark.asyncio
async def test_capture_script_persists_chat_from_latest_case_insensitive_match(
    monkeypatch,
):
    updates = [
        _update(10, "manager@example.com", 101),
        _update(11, "other@example.com", 202),
        _update(12, "Hello MANAGER@example.com", 303),
    ]
    session = FakeSession()
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setattr(capture_script, "Bot", lambda token: FakeBot(updates))
    monkeypatch.setattr(capture_script, "SessionLocal", lambda: session)

    chat_id = await capture_script.capture_telegram_chat_id("manager@example.com")

    assert chat_id == 303
    assert [statement.text for statement, _ in session.executed] == [
        "SET ROLE finagent_app_admin",
        "UPDATE managers SET telegram_chat_id = :chat_id WHERE email = :email",
        "RESET ROLE",
    ]
    assert session.executed[1][1] == {
        "chat_id": 303,
        "email": "manager@example.com",
    }
    assert session.committed


@pytest.mark.asyncio
async def test_capture_script_fails_when_no_message_matches(monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setattr(
        capture_script,
        "Bot",
        lambda token: FakeBot([_update(10, "unrelated", 101)]),
    )

    with pytest.raises(RuntimeError, match="No Telegram message"):
        await capture_script.capture_telegram_chat_id("manager@example.com")
