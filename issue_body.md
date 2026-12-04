## Problem

The LangGraph fan-out in `app/graph/pipeline.py` iterates `state["company_tickers"]` and spawns one slice per ticker via `Send` API. If `company_tickers` contains duplicates (e.g., `["PETR4", "PETR4", "VALE3"]`), two parallel slices process the same ticker.

Both slices write to the same keys in `merge_dicts` reducers (`quant_metrics`, `recommendations`, `confidence_scores`, `risk_flags`, etc.). Since `merge_dicts` does `{**left, **right}`, the second slice to finish **silently overwrites** the first — data loss with no error or warning.

## Root Cause

`company_tickers` is a plain `list[str]` in `AgentState` with no deduplication. The graph assumes unique tickers.

## Fix Options

1. **In graph fan-out** (preferred): Deduplicate before sending: `for ticker in dict.fromkeys(state["company_tickers"]): ...`
2. **In worker**: Already deduplicating in #127, but graph should be defensive
3. **In reducer**: Change `merge_dicts` to detect conflicts — breaking change

## Scope

This is a separate hardening issue. #127 fixes the worker→graph path by deduplicating in the worker. This issue hardens the graph itself for any caller.

## Related

- #127 (worker deduplicates)
- ADR-031 (multi-ticker AgentState)
- ADR-032 (multi-ticker fan-out map)