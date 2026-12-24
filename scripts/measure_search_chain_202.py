"""Real acceptance measurement for issue #202 (search chain wiring).

Runs the actual chain TinySearch -> feeds -> InfoMoney for
PETR4/VALE3/ITUB4. No seeding anywhere:

- Feeds: one live poll cycle per run against the six sites, stored in an
  accumulating SQLite DB (default ``data/search_chain_measure.db``), so
  repeated runs measure the accumulated-bank condition from the #211
  ressalva (one cycle gave PETR4 2, VALE3 0, ITUB4 1 vs minimum 3).
  Use ``--no-poll`` to measure the bank as-is.
- InfoMoney: live wp-json search (mention-first) when the chain reaches it.
- TinySearch: measured only when TINYSEARCH_API_KEY is set; without a key
  the chain exercises the config-error fallback path, declared in output.

Acceptance bar per ticker, through the chain: >=3 mentions in top 10 AND
>=2 dated within 30 days. Mentions are counted independently here (regex
over returned title+content), not taken from the chain's own accounting.

Usage:
    python scripts/measure_search_chain_202.py [--no-poll] [--db-path PATH]
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Settings requires these; the measurement touches none of them. Real
# values from the environment/.env win via setdefault.
for _key, _value in {
    "DATABASE_URL": "postgresql+asyncpg://x:x@localhost:5432/x",
    "MIGRATION_DATABASE_URL": "postgresql+psycopg://x:x@localhost:5432/x",
    "REDIS_URL": "redis://localhost:6379/0",
    "SECRET_KEY": "measure-only",
    "NVIDIA_API_KEY": "measure-only",
    "TAVILY_API_KEY": "measure-only",
}.items():
    os.environ.setdefault(_key, _value)

from app.services.feeds import FeedsService  # noqa: E402
from app.services.infomoney import InfoMoneyService  # noqa: E402
from app.services.search_chain import SearchChainService  # noqa: E402

DOMAINS = [
    "exame.com",
    "infomoney.com.br",
    "moneytimes.com.br",
    "seudinheiro.com",
    "braziljournal.com",
    "cnnbrasil.com.br",
]

TICKERS = {
    "PETR4": ("Petrobras", r"PETR4|Petrobras"),
    "VALE3": ("Vale", r"VALE3|\bVale\b"),
    "ITUB4": ("Itaú", r"ITUB4|Itaú|Itau"),
}

NOW = datetime.now(UTC)
CUT = NOW - timedelta(days=30)


def _dated_within_30(raw: str | None) -> bool:
    if not raw:
        return False
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed >= CUT


def _score(articles, pattern: str) -> tuple[int, int]:
    rx = re.compile(pattern, re.I)
    top10 = articles[:10]
    mentions = sum(1 for a in top10 if rx.search(f"{a.title or ''} {a.content or ''}"))
    recent = sum(1 for a in top10 if _dated_within_30(a.date))
    return mentions, recent


async def measure(db_path: str, poll: bool) -> int:
    print(f"# Search chain (#202) acceptance measurement — LIVE run ({NOW.date().isoformat()})")
    print("Chain: TinySearch -> feeds -> InfoMoney. Bar: >=3 top-10 mentions AND >=2 dated <=30d.")
    have_key = bool(os.environ.get("TINYSEARCH_API_KEY"))
    print(
        "TinySearch: "
        + ("key present, measured live" if have_key else "NO KEY — config-error fallback path exercised, not measured")
    )
    print(f"Feeds DB (accumulating): {db_path}")
    print("")

    if poll:
        print("## Feeds poll (one live cycle, per site)")
        print("")
        print("| Site | Items this poll | Status |")
        print("|------|-----------------|--------|")
        base = FeedsService(db_path=db_path)
        for site in base.sites:
            svc = FeedsService(db_path=db_path, sites=[site])
            result = await svc.poll()
            if result.error is None:
                status = "OK"
            else:
                status = f"{result.error.severity.value} (degraded)"
            print(f"| {site} | {len(result.articles)} | {status} |")
        print("")

    conn = sqlite3.connect(db_path)
    total = conn.execute("SELECT COUNT(*) FROM feed_items").fetchone()[0]
    by_site = conn.execute(
        "SELECT site, COUNT(*) FROM feed_items GROUP BY site ORDER BY site"
    ).fetchall()
    conn.close()
    print(f"Feeds bank: {total} items total; by site: {by_site}")
    print("")

    # Chain wired exactly as the agents build it, except feeds points at
    # the accumulating measurement DB.
    chain = SearchChainService(feeds=FeedsService(db_path=db_path))
    after_date = CUT.strftime("%Y-%m-%d")

    print("## Chain result per ticker")
    print("")
    print("| Ticker | Source served | Articles | Mentions top10 | Dated <=30d | Bar |")
    print("|--------|---------------|----------|----------------|-------------|-----|")
    all_pass = True
    for ticker, (company, pattern) in TICKERS.items():
        result = await chain.search(
            f"{company} {ticker}",
            ticker=ticker,
            company_name=company,
            include_domains=DOMAINS,
            after_date=after_date,
        )
        mentions, recent = _score(result.articles, pattern)
        bar_ok = mentions >= 3 and recent >= 2
        all_pass = all_pass and bar_ok
        print(
            f"| {ticker} | {result.source} | {len(result.articles)} | "
            f"{mentions} | {recent} | {'sim' if bar_ok else 'nao'} |"
        )
        for flag in result.flags:
            print(f"  flag[{flag.source}/{flag.severity.value}]: {flag.message[:160]}")
        if result.error:
            print(f"  error[{result.error.source}]: {result.error.message[:160]}")
    print("")
    print(f"Passa nos 3 atraves da cadeia? {'sim' if all_pass else 'nao'}")
    print("")

    # InfoMoney alone, live, for the record (the chain may not reach it).
    print("## InfoMoney wp-json alone (live, mention-first)")
    print("")
    print("| Ticker | Articles | Mentions top10 | Dated <=30d | Error |")
    print("|--------|----------|----------------|-------------|-------|")
    infomoney = InfoMoneyService()
    for ticker, (company, pattern) in TICKERS.items():
        info = await infomoney.search(
            f"{company} {ticker}",
            ticker=ticker,
            company_name=company,
            after_date=after_date,
        )
        mentions, recent = _score(info.articles, pattern)
        error = info.error.message[:80] if info.error else "-"
        print(
            f"| {ticker} | {len(info.articles)} | {mentions} | {recent} | {error} |"
        )
    print("")
    print("Custo: zero (feeds + InfoMoney; TinySearch so com chave). Sem seed.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure search chain (#202) acceptance")
    parser.add_argument("--no-poll", action="store_true", help="measure the feeds bank as-is")
    parser.add_argument(
        "--db-path",
        default="data/search_chain_measure.db",
        help="accumulating feeds SQLite path",
    )
    args = parser.parse_args()
    return asyncio.run(measure(args.db_path, poll=not args.no_poll))


if __name__ == "__main__":
    raise SystemExit(main())
