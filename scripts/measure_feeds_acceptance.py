"""Real acceptance measurement for issue #201 feeds service.

Runs ``poll()`` once against the six live financial sites, then ``search()``
for PETR4/VALE3/ITUB4 over the resulting SQLite. No seeding — these are real
live-feed results.

Acceptance bar: >=3 mentions in top 10 AND >=2 dated within 30 days per ticker.

Outputs per-site status (items collected or degraded + flag) and the
acceptance table, suitable for pasting into the PR body.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.feeds import FeedsService  # noqa: E402

TODAY = date(2026, 12, 22)


async def measure():
    import tempfile

    tmp = tempfile.mkdtemp(prefix="feeds_measure_")
    db_path = tmp + "/feeds.db"
    s = FeedsService(db_path=db_path)

    # Skip full-text fetch for speed — measure local matching over poll() results.
    async def _noop_full_text(url: str) -> None:  # noqa: ARG001
        return None

    s._fetch_full_text = _noop_full_text

    print(f"# Feeds service acceptance measurement — LIVE run ({TODAY.isoformat()})")
    print("Method: poll() once against 6 live sites, then search() over SQLite.")
    print("No seeded data. Bar: >=3 top-10 mentions AND >=2 within 30 days.")
    print("")

    # ---- Run poll() against live sites ----
    print("## Per-site poll results")
    print("")
    print("| Site | Status | Items collected | Notes |")
    print("|------|--------|-----------------|-------|")

    poll_result = await s.poll()

    # Re-poll per site to get per-site counts (poll() aggregates).
    site_status = []
    for site in s.sites:
        site_svc = FeedsService(db_path=db_path, sites=[site])
        site_svc._fetch_full_text = _noop_full_text
        site_result = await site_svc.poll()
        n_items = len(site_result.articles)
        if site_result.error is None:
            status = "OK"
            note = ""
        elif site_result.error.is_fatal():
            status = "FATAL"
            note = site_result.error.message[:60]
        else:
            status = "WARNING"
            note = site_result.error.message[:60]
        site_status.append((site, status, n_items, note))
        print(f"| {site} | {status} | {n_items} | {note} |")

    print("")
    print(f"Aggregate poll: {len(poll_result.articles)} items stored, "
          f"error={poll_result.error is not None}")
    if poll_result.error:
        print(f"  poll error: {poll_result.error.severity.value} — {poll_result.error.message}")
    print("")

    # ---- Run search() for each ticker ----
    print("## Acceptance table")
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
                try:
                    d = date.fromisoformat(a.date[:10])
                    if (TODAY - d).days <= 30:
                        within_30 += 1
                except ValueError:
                    pass
        bar_ok = mentions >= 3 and within_30 >= 2
        pass_str = "sim" if bar_ok else "nao"
        all_pass = all_pass and bar_ok
        print(f"| {ticker} | {mentions} | {within_30} | >=3 / >=2 | {pass_str} |")
        if result.error:
            print(f"   error={result.error.severity.value} — {result.error.message[:80]}")

    print("")
    print(f"Passa nos 3? {'sim' if all_pass else 'nao'}")
    print("Custo: zero (feeds, sem chamada de LLM/TinySearch)")
    print("")

    if not all_pass:
        print("ATENCAO: Um ou mais tickers nao atingiram a barra apos um ciclo.")
        print("Isso e esperado se os feeds carregam apenas as ultimas noticias e")
        print("nenhuma menciona PETR4/VALE3/ITUB4 neste momento. Reportar numeros")
        print("reais; nao seedar. A barra pode exigir multiplos ciclos de poll() ou")
        print("fontes adicionais (sitemap, InfoMoney wp-json).")

    print("")
    print("Observacao: sites Exame, Money Times e Seu Dinheiro foram "
          "Cloudflare-bloqueados no spike (Dec 21); servico degrada por-site "
          "com flag. Sitemap fallback adicionado onde feeds sao finos.")


if __name__ == "__main__":
    asyncio.run(measure())
