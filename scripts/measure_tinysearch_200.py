"""Quality measurement for issue #200 (TinySearch service).

Runs TinySearchService against the real TinySearch API for PETR4 / VALE3 /
ITUB4 and scores the top 10 per ticker against the spike #188 acceptance
bar:

    mentions >= 3 of top 10 mention ticker/company
    recent   >= 2 dated within 30 days

Replicates the spike #188 winning conditions: enriched query per ticker
(e.g. "Petrobras PETR4") restricted via include_domains to the six
financial sites (exame.com, infomoney.com.br, moneytimes.com.br,
seudinheiro.com, braziljournal.com, cnnbrasil.com.br).

Usage:
    python scripts/measure_tinysearch_200.py        # needs TINYSEARCH_API_KEY
                                                   # or TINYFISH_API_KEY + network
    python scripts/measure_tinysearch_200.py --dry-run   # prints plan, no network

Writes results JSON to spike_200_results.json and prints a markdown table.
Gracefully exits (exit 0) when no API key is present — the unit tests cover
the logic offline.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

DOMAINS = [
    "exame.com",
    "infomoney.com.br",
    "moneytimes.com.br",
    "seudinheiro.com",
    "braziljournal.com",
    "cnnbrasil.com.br",
]

# Enriched queries per ticker, replicating spike #188 winning conditions.
TICKERS = {
    "PETR4": ("Petrobras PETR4", r"PETR4|Petrobras"),
    "VALE3": ("Vale VALE3", r"VALE3|\bVale\b"),
    "ITUB4": ("Itaú ITUB4", r"ITUB4|Itaú|Itau"),
}

NOW = datetime.now(timezone.utc)
CUT = NOW - timedelta(days=30)


def load_env() -> None:
    env = Path(".env")
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip().strip('"').strip("'")
        if key and value:
            os.environ.setdefault(key.strip(), value)


def parse_date(raw: str | None) -> datetime | None:
    if not raw:
        return None
    raw = raw.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(raw.replace("Z", "+0000"), fmt)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def score(articles, pattern: str) -> dict:
    rx = re.compile(pattern, re.I)
    top = articles[:10]
    mentions = sum(
        1 for r in top if rx.search(f"{r.title or ''} {r.content or ''}")
    )
    recent = 0
    dated = 0
    for r in top:
        dt = parse_date(r.date)
        if dt:
            dated += 1
            if dt >= CUT:
                recent += 1
    return {
        "mentions": mentions,
        "recent": recent,
        "dated": dated,
        "total": len(top),
        "pass": mentions >= 3 and recent >= 2,
    }


async def run_tinysearch() -> dict:
    # Lazy import: app.core.config.Settings no longer requires
    # TINYSEARCH_API_KEY (optional), so importing is safe without a key.
    from app.services.tinysearch import TinySearchConfigError, TinySearchService

    # Accept either key name (.env may carry TINYFISH_API_KEY or
    # TINYSEARCH_API_KEY).
    key = os.environ.get("TINYSEARCH_API_KEY") or os.environ.get("TINYFISH_API_KEY")
    if key:
        os.environ.setdefault("TINYSEARCH_API_KEY", key)

    try:
        svc = TinySearchService()
    except TinySearchConfigError:
        return {"error": "TINYSEARCH_API_KEY/TINYFISH_API_KEY not set (.env or environment)"}

    after = CUT.strftime("%Y-%m-%d")
    out = {}
    for ticker, (query, pattern) in TICKERS.items():
        result = await svc.search(
            query=query,
            include_domains=DOMAINS,
            after_date=after,
            page=0,
        )
        if result.error:
            out[ticker] = {"error": result.error.message, "pass": False}
            continue
        out[ticker] = score(result.articles, pattern)
    return out


def _table_lines(results, have_results: bool) -> list[str]:
    lines = [
        "| Braço | PETR4 | VALE3 | ITUB4 | Passa nos 3? |",
        "|---|---|---|---|---|",
    ]
    if not have_results:
        cells = [f"{ticker}: (sem medição)" for ticker in TICKERS]
        lines.append(f"| tinysearch | {' | '.join(cells)} | não |")
        return lines

    if "error" in results:
        lines.append(f"| tinysearch | erro: {results['error']} | | | |")
        return lines

    all_pass = True
    cells = []
    for ticker in TICKERS:
        s = results[ticker]
        mark = "S" if s["pass"] else "N"
        cells.append(f"{s['mentions']}/10 menções, {s['recent']} recentes {mark}")
        all_pass = all_pass and s["pass"]
    lines.append(f"| tinysearch | {' | '.join(cells)} | {'sim' if all_pass else 'não'} |")
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure TinySearch quality for issue #200")
    parser.add_argument("--dry-run", action="store_true", help="print plan without calling the API")
    args = parser.parse_args()

    load_env()
    key = os.environ.get("TINYSEARCH_API_KEY")

    if args.dry_run or not key:
        if not key:
            print("TINYSEARCH_API_KEY não encontrada — pulando medição real.")
            print("Os testes de unidade cobrem a lógica offline.")
        else:
            print("Modo dry-run: nenhuma chamada de rede será feita.")
        print("\n".join(_table_lines(None, have_results=False)))
        return 0

    results = asyncio.run(run_tinysearch())
    print("\n".join(_table_lines(results, have_results=True)))
    Path("spike_200_results.json").write_text(
        json.dumps(
            {"measured_at": NOW.isoformat(), "results": results},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\nJSON salvo em spike_200_results.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
