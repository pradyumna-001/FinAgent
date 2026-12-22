"""Contract tests for the manager payload exposed to the frontend (#206)."""

import pytest

from app.api.routes.auth import me
from app.db.models import Manager


@pytest.mark.asyncio
async def test_me_exposes_is_admin_true() -> None:
    manager = Manager(id=1, name="Admin", email="admin@example.com", is_admin=True)
    result = await me(manager)
    assert result == {
        "id": 1,
        "name": "Admin",
        "email": "admin@example.com",
        "is_admin": True,
    }


@pytest.mark.asyncio
async def test_me_exposes_is_admin_false() -> None:
    manager = Manager(id=2, name="Alice", email="alice@example.com", is_admin=False)
    result = await me(manager)
    assert result["is_admin"] is False
