from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_current_manager
from app.api.routes import telegram
from app.core.config import settings
from app.db.models import Manager
from app.main import app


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

    async def execute(self, statement):
        self.executed.append(statement)

    async def commit(self):
        self.committed = True


def _update(update_id: int, text: str, chat_id: int):
    return SimpleNamespace(
        update_id=update_id,
        message=SimpleNamespace(
            text=text,
            chat=SimpleNamespace(id=chat_id),
        ),
    )


@pytest.mark.asyncio
async def test_capture_uses_most_recent_matching_message_and_persists_chat(monkeypatch):
    manager = Manager(id=7, name="Test Manager", email="manager@example.com")
    session = FakeSession()
    updates = [
        _update(10, "manager@example.com", 101),
        _update(11, "someone else", 202),
        _update(12, "Hello MANAGER@example.com", 303),
    ]

    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setattr(telegram, "Bot", lambda token: FakeBot(updates))
    monkeypatch.setattr(telegram, "SessionLocal", lambda: session)

    async def current_manager():
        return manager

    app.dependency_overrides[get_current_manager] = current_manager
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.get("/me/telegram-capture")
    finally:
        app.dependency_overrides.pop(get_current_manager, None)

    assert response.status_code == 200
    assert response.json() == {"telegram_chat_id": 303}
    assert session.executed[0].text == "SET LOCAL app.manager_id = 7"
    update_statement = session.executed[1]
    assert update_statement.compile().params["telegram_chat_id"] == 303
    assert session.committed
