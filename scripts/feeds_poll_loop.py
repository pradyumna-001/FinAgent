"""Feeds polling loop entry point.

Polls all configured financial sites once per ``FEEDS_POLL_INTERVAL_MINUTES``
and stores new items in SQLite. Runs forever until interrupted (Ctrl+C).

Usage::

    uv run python scripts/feeds_poll_loop.py

Honors ``FEEDS_ENABLED`` (when false, logs and exits) and
``FEEDS_POLL_INTERVAL_MINUTES`` (default 60).
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys

from app.core.config import settings
from app.services.feeds import FeedsService

logger = logging.getLogger("feeds_poll_loop")


async def run_forever() -> None:
    """Poll once per interval until interrupted."""
    if not settings.FEEDS_ENABLED:
        logger.info("FEEDS_ENABLED=false; feeds poll loop will not run")
        return

    service = FeedsService()
    interval_s = settings.FEEDS_POLL_INTERVAL_MINUTES * 60
    logger.info(
        "feeds poll loop starting interval=%ds sites=%d db=%s",
        interval_s,
        len(service.sites),
        service.db_path,
    )

    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        except NotImplementedError:
            # Windows doesn't support add_signal_handler on all loops
            pass

    while not stop.is_set():
        try:
            result = await service.poll()
            n_items = len(result.articles)
            n_errors = 0
            if result.error is not None:
                n_errors = 1
            logger.info(
                "feeds poll cycle complete items=%d errors=%d",
                n_items,
                n_errors,
            )
        except Exception as exc:  # noqa: BLE001 - keep loop alive
            logger.exception("feeds poll cycle failed: %s", exc)

        # Sleep in small increments so shutdown is responsive.
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_s)
        except asyncio.TimeoutError:
            pass  # interval elapsed, poll again


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        asyncio.run(run_forever())
    except KeyboardInterrupt:
        logger.info("feeds poll loop stopped by user")
        sys.exit(0)


if __name__ == "__main__":
    main()
