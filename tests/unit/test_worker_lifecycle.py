import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

import app.workers.pipeline as wp
from app.workers.exceptions import WorkerNotInitializedError


class FakeSaverCM:
    def __init__(self, saver):
        self._saver = saver
        self.exited = False

    async def __aenter__(self):
        return self._saver

    async def __aexit__(self, *args):
        self.exited = True

@pytest.fixture(autouse=True)
def reset_worker_globals():
    yield
    wp._loop = None
    wp._saver_cm = None
    wp._saver = None
    wp._graph = None


def test_init_wires_globals():
    sentinel_saver = MagicMock(spec=AsyncPostgresSaver, name="fake_saver")
    sentinel_saver.setup = AsyncMock()
    cm = FakeSaverCM(sentinel_saver)

    with patch.object(wp.AsyncPostgresSaver, "from_conn_string", return_value=cm):
        wp.init_pipeline_resources()

    assert wp._loop is not None
    assert wp._saver is sentinel_saver
    assert wp._graph is not None
    sentinel_saver.setup.assert_awaited_once()


def test_init_twice_creates_fresh_resources():
    first_saver = MagicMock(spec=AsyncPostgresSaver)
    second_saver = MagicMock(spec=AsyncPostgresSaver)

    with patch.object(wp.AsyncPostgresSaver, "from_conn_string", return_value=FakeSaverCM(first_saver)):
        wp.init_pipeline_resources()
        wp.shutdown_pipeline_resources()

    with patch.object(wp.AsyncPostgresSaver, "from_conn_string", return_value=FakeSaverCM(second_saver)):
        wp.init_pipeline_resources()
        wp.shutdown_pipeline_resources()

    assert wp._saver is second_saver
    assert wp._saver is not first_saver


def test_shutdown_releases_resources():
    saver = MagicMock(spec=AsyncPostgresSaver)
    cm = FakeSaverCM(saver)

    with patch.object(wp.AsyncPostgresSaver, "from_conn_string", return_value=cm):
        wp.init_pipeline_resources()

    wp.shutdown_pipeline_resources()

    assert cm.exited is True
    assert wp._loop.is_closed()


def test_run_daily_pipeline_raises_when_not_initialized():
    with pytest.raises(WorkerNotInitializedError):
        wp.run_daily_pipeline(manager_id=1, company_ticker="PETR4")


def test_run_pipeline_happy_path():
    captured = {}
    async def _probe(initial, config):
        captured["ctx"] = wp.current_pipeline_run_id.get()
        captured["tid"] = config["configurable"]["thread_id"]

    fake_graph = AsyncMock()
    fake_graph.ainvoke.side_effect = _probe

    wp._graph = fake_graph
    wp._loop = asyncio.new_event_loop()

    try:
        wp.run_daily_pipeline(manager_id=1, company_ticker="PETR4")
    finally:
        wp._loop.close()

    fake_graph.ainvoke.assert_awaited_once()
    assert captured["ctx"] == captured["tid"]
    uuid.UUID(captured["tid"])
    assert wp.current_pipeline_run_id.get() is None


def test_watchdog_alerts_when_no_completed_note():
    wp._loop = asyncio.new_event_loop()

    mock_session = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalar.return_value = 0  
    mock_session.execute = AsyncMock(return_value=mock_result)

    mock_channel = MagicMock()
    mock_channel._bot.send_message = AsyncMock()

    try:
        with patch.object(wp, "SessionLocal") as mock_session_class:
            mock_session_class.return_value.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session_class.return_value.__aexit__ = AsyncMock(return_value=None)

            with patch.object(wp, "build_telegram_channel", return_value=mock_channel):
                wp.watchdog_deploy_check()

        mock_channel._bot.send_message.assert_awaited_once()
    finally:
        wp._loop.close()


def test_watchdog_dont_alert_when_completed_note_exists():
    wp._loop = asyncio.new_event_loop()

    mock_session = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalar.return_value = 1  
    mock_session.execute = AsyncMock(return_value=mock_result)

    try:
        with patch.object(wp, "SessionLocal") as mock_session_class:
            mock_session_class.return_value.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session_class.return_value.__aexit__ = AsyncMock(return_value=None)

            with patch.object(wp, "build_telegram_channel") as mock_build_channel:
                wp.watchdog_deploy_check()

        mock_build_channel.assert_not_called()
    finally:
        wp._loop.close()


def test_watchdog_telegram_failure_does_not_crash():
    wp._loop = asyncio.new_event_loop()

    mock_session = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalar.return_value = 0  
    mock_session.execute = AsyncMock(return_value=mock_result)

    mock_channel = MagicMock()
    mock_channel._bot.send_message = AsyncMock(side_effect=Exception("Telegram API failure"))

    try:
        with patch.object(wp, "SessionLocal") as mock_session_class:
            mock_session_class.return_value.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session_class.return_value.__aexit__ = AsyncMock(return_value=None)

            with patch.object(wp, "build_telegram_channel", return_value=mock_channel):
                wp.watchdog_deploy_check()

        mock_channel._bot.send_message.assert_awaited_once()
    finally:
        wp._loop.close()

def test_watchdog_telegram__channel_none_skips_alert():
    wp._loop = asyncio.new_event_loop()

    mock_session = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalar.return_value = 0  
    mock_session.execute = AsyncMock(return_value=mock_result)

    try:
        with patch.object(wp, "SessionLocal") as mock_session_class:
            mock_session_class.return_value.__aenter__ = AsyncMock(return_value=mock_session)
            mock_session_class.return_value.__aexit__ = AsyncMock(return_value=None)

            with patch.object(wp, "build_telegram_channel", return_value=None):
                wp.watchdog_deploy_check()

    finally:
        wp._loop.close()
