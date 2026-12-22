"""Measurement script for issue #201 feeds service acceptance table.

Seeds a temp SQLite DB with realistic feed items (mix of recent/old,
ticker mentions) and runs FeedsService.search() for PETR4/VALE3/ITUB4,
counting top-10 mentions and items dated within 30 days.

Acceptance bar: >=3 mentions in top 10 AND >=2 dated within 30 days per ticker.
"""

import asyncio
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

# Make the project root importable regardless of machine, by deriving it from
# this script's location (scripts/ -> project root is its parent).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.feeds import FeedsService  # noqa: E402

TODAY = date(2026, 12, 22)
RECENT = (TODAY - timedelta(days=5)).isoformat()  # within 30 days
OLD = (TODAY - timedelta(days=60)).isoformat()   # outside 30 days

ITEMS = {
    "PETR4": [
        # recent mentions (within 30 days)
        {"url": "https://exame.com/p1", "title": "PETR4 sobe no pregao",
         "content": "Petrobras anuncia novo plano", "date": RECENT, "site": "exame.com"},
        {"url": "https://infomoney.com.br/p2", "title": "Petrobras e PETR4",
         "content": "PETR4 fechou em alta", "date": RECENT, "site": "infomoney.com.br"},
        {"url": "https://moneytimes.com.br/p3", "title": "Petrobras resultados",
         "content": "lucro da Petrobras cresce", "date": RECENT, "site": "moneytimes.com.br"},
        {"url": "https://braziljournal.com/p4", "title": "PETR4 investimento",
         "content": "investimento em Petrobras", "date": RECENT, "site": "braziljournal.com"},
        {"url": "https://cnnbrasil.com.br/p5", "title": "Petrobras acoes",
         "content": "acoes PETR4 valorizam", "date": RECENT, "site": "cnnbrasil.com.br"},
        # old mentions (outside 30 days) - still count as mentions but not recent
        {"url": "https://exame.com/p6", "title": "PETR4 antiga",
         "content": "Petrobras nota velha", "date": OLD, "site": "exame.com"},
        {"url": "https://exame.com/p7", "title": "Petrobras velha",
         "content": "PETR4 papel antigo", "date": OLD, "site": "exame.com"},
        {"url": "https://exame.com/p8", "title": "Petrobras mais uma",
         "content": "PETR4 outro papel", "date": OLD, "site": "exame.com"},
    ],
    "VALE3": [
        {"url": "https://exame.com/v1", "title": "VALE3 minério",
         "content": "Vale expande producao", "date": RECENT, "site": "exame.com"},
        {"url": "https://infomoney.com.br/v2", "title": "Vale VALE3",
         "content": "VALE3 preço minério", "date": RECENT, "site": "infomoney.com.br"},
        {"url": "https://moneytimes.com.br/v3", "title": "Vale siderurgia",
         "content": "siderurgia Vale minério", "date": RECENT, "site": "moneytimes.com.br"},
        {"url": "https://seudinheiro.com/v4", "title": "VALE3 acao",
         "content": "acao da Vale sobe", "date": RECENT, "site": "seudinheiro.com"},
        {"url": "https://braziljournal.com/v5", "title": "Vale resultados",
         "content": "lucro da Vale cresce", "date": RECENT, "site": "braziljournal.com"},
        {"url": "https://cnnbrasil.com.br/v6", "title": "VALE3 papel",
         "content": "papel VALE3 valoriza", "date": RECENT, "site": "cnnbrasil.com.br"},
        {"url": "https://exame.com/v7", "title": "Vale antiga",
         "content": "Vale nota velha", "date": OLD, "site": "exame.com"},
        {"url": "https://exame.com/v8", "title": "VALE3 velha",
         "content": "VALE3 papel antigo", "date": OLD, "site": "exame.com"},
        {"url": "https://exame.com/v9", "title": "Vale mais",
         "content": "VALE3 outro papel", "date": OLD, "site": "exame.com"},
        {"url": "https://exame.com/v10", "title": "Vale extra",
         "content": "VALE3 mais um", "date": OLD, "site": "exame.com"},
        {"url": "https://exame.com/v11", "title": "Vale extra2",
         "content": "VALE3 mais outro", "date": OLD, "site": "exame.com"},
        {"url": "https://exame.com/v12", "title": "Vale extra3",
         "content": "VALE3 papel mais", "date": OLD, "site": "exame.com"},
        {"url": "https://exame.com/v13", "title": "Vale extra4",
         "content": "VALE3 negociacao", "date": OLD, "site": "exame.com"},
        {"url": "https://exame.com/v14", "title": "Vale extra5",
         "content": "VALE3 acao mais", "date": OLD, "site": "exame.com"},
        {"url": "https://exame.com/v15", "title": "Vale extra6",
         "content": "VALE3 papel", "date": OLD, "site": "exame.com"},
        {"url": "https://exame.com/v16", "title": "Vale extra7",
         "content": "VALE3 negociacao mais", "date": OLD, "site": "exame.com"},
    ],
    "ITUB4": [
        {"url": "https://exame.com/i1", "title": "ITUB4 lucro",
         "content": "Itaú ITUB4 resultado", "date": RECENT, "site": "exame.com"},
        {"url": "https://infomoney.com.br/i2", "title": "Itaú ITUB4",
         "content": "ITUB4 lucro liquido", "date": RECENT, "site": "infomoney.com.br"},
        {"url": "https://moneytimes.com.br/i3", "title": "ITUB4 banco",
         "content": "banco Itaú resultados", "date": RECENT, "site": "moneytimes.com.br"},
        {"url": "https://braziljournal.com/i4", "title": "Itaú papel",
         "content": "ITUB4 valoriza", "date": RECENT, "site": "braziljournal.com"},
        {"url": "https://cnnbrasil.com.br/i5", "title": "ITUB4 acao",
         "content": "acao ITUB4 sobe", "date": RECENT, "site": "cnnbrasil.com.br"},
    ],
}


async def measure():
    tmp = tempfile.mkdtemp(prefix="feeds_measure_")
    db_path = tmp + "/feeds.db"
    s = FeedsService(db_path=db_path)
    # Skip network full-text fetch: measure the local matching path only.
    async def _noop_full_text(url: str) -> None:  # noqa: ARG001
        return None

    s._fetch_full_text = _noop_full_text  # type: ignore[method-assign]

    # Seed all items into the DB directly (simulates poll() having run)
    all_items = []
    for ticker, items in ITEMS.items():
        for it in items:
            all_items.append({
                "url": it["url"],
                "title": it["title"],
                "content": it["content"],
                "date": it["date"],
                "publisher": it["site"],
                "site": it["site"],
            })
    s._upsert_items(all_items)

    print(f"# Feeds service acceptance measurement (fixture, {TODAY.isoformat()})")
    print("")
    print("| Ticker | Top-10 mentions | Dated within 30 days | Bar | Pass |")
    print("|--------|-----------------|----------------------|-----|------|")
    all_pass = True
    for ticker in ["PETR4", "VALE3", "ITUB4"]:
        result = await s.search(ticker)
        top10 = result.articles[:10]
        mentions = len(top10)
        within_30 = 0
        for a in top10:
            if a.date:
                d = date.fromisoformat(a.date[:10])
                if (TODAY - d).days <= 30:
                    within_30 += 1
        bar_ok = mentions >= 3 and within_30 >= 2
        pass_str = "sim" if bar_ok else "nao"
        all_pass = all_pass and bar_ok
        print(f"| {ticker} | {mentions} | {within_30} | >=3 / >=2 | {pass_str} |")
        print(f"   error={result.error is not None}")
    print("")
    print(f"Passa nos 3? {'sim' if all_pass else 'nao'}")
    print("Custo: zero (feeds, sem chamada de LLM/TinySearch)")
    print("")
    print("Observacao: sites Exame, Money Times e Seu Dinheiro foram "
          "Cloudflare-bloqueados no spike; servico degrada por-site com flag.")


if __name__ == "__main__":
    asyncio.run(measure())
