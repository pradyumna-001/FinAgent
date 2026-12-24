"""Per-ticker quality test for the search chain (issue #202).

Runs the real chain (TinySearch -> feeds -> InfoMoney) for
PETR4/VALE3/ITUB4 and asserts the acceptance bar through the chain:
>=3 ticker/company mentions in the top 10 AND >=2 dated within 30 days.

Skipped without a real TINYSEARCH_API_KEY (and network): CI stays
offline. The feeds DB is the configured FEEDS_DB_PATH, so run the feeds
poll loop first for the fallback to have accumulated items.
"""

import os
import re
from datetime import UTC, datetime, timedelta

import pytest

from app.services.search_chain import SearchChainService

_KEY = os.environ.get("TINYSEARCH_API_KEY", "")
pytestmark = pytest.mark.skipif(
    not _KEY or "TEST_KEY" in _KEY,
    reason="search-chain quality test needs a real TINYSEARCH_API_KEY and network",
)

TICKERS = {
    "PETR4": ("Petrobras", r"PETR4|Petrobras"),
    "VALE3": ("Vale", r"VALE3|\bVale\b"),
    "ITUB4": ("Itaú", r"ITUB4|Itaú|Itau"),
}


def _dated_within_30(raw: str | None) -> bool:
    if not raw:
        return False
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed >= datetime.now(UTC) - timedelta(days=30)


@pytest.mark.asyncio
@pytest.mark.parametrize("ticker", sorted(TICKERS))
async def test_chain_quality_per_ticker(ticker: str):
    company, pattern = TICKERS[ticker]
    after_date = (datetime.now(UTC) - timedelta(days=30)).strftime("%Y-%m-%d")
    result = await SearchChainService().search(
        f"{company} {ticker}",
        ticker=ticker,
        company_name=company,
        include_domains=[
            "exame.com",
            "infomoney.com.br",
            "moneytimes.com.br",
            "seudinheiro.com",
            "braziljournal.com",
            "cnnbrasil.com.br",
        ],
        after_date=after_date,
    )

    assert result.error is None, f"{ticker}: no source served: {result.error}"
    top10 = result.articles[:10]
    rx = re.compile(pattern, re.I)
    mentions = sum(
        1 for a in top10 if rx.search(f"{a.title or ''} {a.content or ''}")
    )
    recent = sum(1 for a in top10 if _dated_within_30(a.date))
    assert mentions >= 3, (
        f"{ticker}: {mentions}/10 mentions via {result.source} (bar >=3)"
    )
    assert recent >= 2, (
        f"{ticker}: {recent} dated within 30d via {result.source} (bar >=2)"
    )
