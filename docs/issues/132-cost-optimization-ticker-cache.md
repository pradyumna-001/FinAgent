# Cost Optimization: Share Ticker-Level Data Across Managers

## Status
Open — architecture decision, not implementation

## Problem
Each morning note generation runs the full multi-ticker pipeline per manager. If multiple managers track the same ticker (e.g., PETR4), CompanyAgent, QuantAgent, and RiskAgent are invoked independently for that ticker once per manager, even though the underlying market data is identical. This duplicates NVIDIA NIM token usage and Tavily search calls.

## Proposed Approach (not decided)
Cache ticker-level agent outputs (company_events, quant_metrics, risk_flags) keyed by ticker + date. On a subsequent manager run for the same ticker within the same day, serve cached data instead of re-running the per-ticker agents. Each ticker would be processed once daily regardless of how many managers request it.

Expected savings: reduced per-ticker agent calls for shared tickers across managers. MacroAgent (runs once per portfolio) and EditorAgent (personalized per manager) would not be reduced by this change.

## Open Questions

1. **Freshness:** What staleness is acceptable? If Manager A runs at 6:00 AM BRT and Manager B runs at 2:00 PM BRT, is 8-hour-old quant/market data acceptable, or must each manager get fresh data?
2. **Cache scope:** Cache per ticker per day? Per ticker per hour? Per portfolio? Per gestor?
3. **Cache layer:** Redis (already in stack), a new PostgreSQL table, or in-memory? What are the operational implications of each?
4. **RLS isolation:** Cached ticker data would be shared across gestors. Does this break the per-gestor RLS isolation invariant (ADR-006)? Can the cache live outside RLS-protected tables?
5. **Failure handling:** If Manager A's pipeline fails on PETR4 (e.g., Tavily timeout), does Manager B inherit the failure from cache, or retry independently? How does this interact with the fail-visible principle (ADR-005)?
6. **EditorAgent impact:** Even with shared raw ticker data, EditorAgent still runs per manager to produce personalized notes. What percentage of total cost comes from per-ticker agents vs EditorAgent? Is the savings worth the added complexity?
7. **Invalidation:** When does cached data expire? End of day? On market close? On explicit invalidation?

## Open Scope

- [ ] Define acceptable staleness window for cached ticker data
- [ ] Select cache storage layer (Redis vs PostgreSQL vs in-memory)
- [ ] Define cache key structure (ticker + date? ticker + hour?)
- [ ] Resolve RLS isolation implications
- [ ] Define failure propagation rules for cached failures
- [ ] Estimate actual cost savings (needs NVIDIA/Tavily pricing + ticker overlap data)
- [ ] Determine whether this is a pipeline-level change or a new cache service

## Related
- Issue #119 — Cost tracking & optimization (this would feed into that)
- ADR-005 — Fail Visible
- ADR-006 — Dual DATABASE_URL / RLS isolation
- ADR-022 — Date-time-timezone (BRT freshness windows)

## Decision Needed
Whether to pursue ticker-level caching as a cost optimization, and if so, what the acceptable freshness and RLS trade-offs are. No implementation work should begin until these architecture questions are resolved.
