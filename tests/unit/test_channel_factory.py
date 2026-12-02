from unittest.mock import Mock, patch

from app.services.channels import factory


def test_build_telegram_channel_uses_explicit_chat_id() -> None:
    redis = Mock()
    with (
        patch.object(factory.settings, "TELEGRAM_BOT_TOKEN", "token"),
        patch.object(factory.settings, "TELEGRAM_CHAT_ID", 100),
        patch.object(factory.Redis, "from_url", return_value=redis),
    ):
        channel = factory.build_telegram_channel(chat_id=200)

    assert channel is not None
    assert channel._chat_id == 200


def test_build_telegram_channel_falls_back_to_configured_chat_id() -> None:
    redis = Mock()
    with (
        patch.object(factory.settings, "TELEGRAM_BOT_TOKEN", "token"),
        patch.object(factory.settings, "TELEGRAM_CHAT_ID", 100),
        patch.object(factory.Redis, "from_url", return_value=redis),
    ):
        channel = factory.build_telegram_channel()

    assert channel is not None
    assert channel._chat_id == 100
