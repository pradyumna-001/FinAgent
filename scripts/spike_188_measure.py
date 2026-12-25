"""Spike #188 — mede os bracos Tavily (dominio-restrito) e TinySearch.

Metrica de aceite (spike #185): por ticker, no top 10, >=3 resultados
mencionam o ticker/empresa e >=2 tem data dentro de 30 dias.

Uso:
    python scripts/spike_188_measure.py            # roda os dois bracos
    python scripts/spike_188_measure.py tavily     # so Tavily (teto: 3 buscas)
    python scripts/spike_188_measure.py tinysearch # so TinySearch

Chaves lidas do .env (ou do ambiente): TAVILY_API_KEY e TINYFISH_API_KEY
(TINYSEARCH_API_KEY tambem aceita). Saida: tabela markdown + JSON em
spike_188_results.json, pronta para colar na issue #188.
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

DOMAINS = [
    "exame.com",
    "infomoney.com.br",
    "moneytimes.com.br",
    "seudinheiro.com",
    "braziljournal.com",
    "cnnbrasil.com.br",
]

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
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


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


def score(results: list[dict], pattern: str) -> dict:
    """results: [{title, content, date}] ja ordenados; avalia o top 10."""
    rx = re.compile(pattern, re.I)
    top = results[:10]
    mentions = sum(1 for r in top if rx.search(f"{r.get('title') or ''} {r.get('content') or ''}"))
    recent = 0
    dated = 0
    for r in top:
        dt = parse_date(r.get("date"))
        if dt:
            dated += 1
            recent += dt >= CUT
    return {
        "mentions": mentions,
        "recent": recent,
        "dated": dated,
        "total": len(top),
        "pass": mentions >= 3 and recent >= 2,
    }


def run_tavily(client: httpx.Client) -> dict:
    key = os.environ.get("TAVILY_API_KEY")
    if not key:
        return {"error": "TAVILY_API_KEY nao encontrada (.env ou ambiente)"}
    out = {}
    for ticker, (query, pattern) in TICKERS.items():
        resp = client.post(
            "https://api.tavily.com/search",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "query": query,
                "topic": "finance",
                "include_domains": DOMAINS,
                "max_results": 10,
                "search_depth": "basic",
            },
            timeout=30,
        )
        if resp.status_code == 432:
            return {"error": "Tavily 432 Plan Limit Exceeded — cota do plano esgotada"}
        resp.raise_for_status()
        data = resp.json()
        results = [
            {"title": r.get("title"), "content": r.get("content"), "date": r.get("published_date")}
            for r in data.get("results", [])
        ]
        out[ticker] = {**score(results, pattern), "credits": data.get("usage", {}).get("credits")}
    return out


def run_tinysearch(client: httpx.Client) -> dict:
    key = os.environ.get("TINYFISH_API_KEY") or os.environ.get("TINYSEARCH_API_KEY")
    if not key:
        return {"error": "TINYFISH_API_KEY nao encontrada (.env ou ambiente)"}
    out = {}
    after = CUT.strftime("%Y-%m-%d")
    for ticker, (query, pattern) in TICKERS.items():
        resp = client.get(
            "https://api.search.tinyfish.ai",
            headers={"X-API-Key": key},
            params={
                "query": query,
                "domain_type": "news",
                "location": "BR",
                "language": "pt",
                "include_domains": ",".join(DOMAINS),
                "after_date": after,
                "limit": 10,
            },
            timeout=30,
        )
        if resp.status_code in (401, 403, 429):
            return {"error": f"TinySearch HTTP {resp.status_code} — verifique a chave/limite"}
        resp.raise_for_status()
        data = resp.json()
        raw = data.get("results") or data.get("data") or []
        results = [
            {
                "title": r.get("title"),
                "content": r.get("snippet") or r.get("content") or r.get("description"),
                "date": r.get("published_date") or r.get("date"),
            }
            for r in raw
        ]
        out[ticker] = score(results, pattern)
    return out


def main() -> int:
    load_env()
    arms = sys.argv[1:] or ["tavily", "tinysearch"]
    results: dict = {}
    with httpx.Client() as client:
        if "tavily" in arms:
            results["tavily"] = run_tavily(client)
        if "tinysearch" in arms:
            results["tinysearch"] = run_tinysearch(client)

    lines = [
        "| Braço | PETR4 | VALE3 | ITUB4 | Passa nos 3? |",
        "|---|---|---|---|---|",
    ]
    for arm, res in results.items():
        if "error" in res:
            lines.append(f"| {arm} | erro: {res['error']} | | | |")
            continue
        cells = []
        all_pass = True
        for ticker in TICKERS:
            s = res[ticker]
            mark = "✓" if s["pass"] else "✗"
            cells.append(f"{s['mentions']}/10 menções, {s['recent']} recentes {mark}")
            all_pass = all_pass and s["pass"]
        lines.append(f"| {arm} | {' | '.join(cells)} | {'sim' if all_pass else 'não'} |")

    table = "\n".join(lines)
    print(table)
    Path("spike_188_results.json").write_text(
        json.dumps({"measured_at": NOW.isoformat(), "results": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("\nJSON salvo em spike_188_results.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
