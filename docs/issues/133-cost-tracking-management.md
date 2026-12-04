# Cost Tracking & Management for Pipeline Runs

## Status
Open — architecture decision, not implementation

## Problem
FinAgent has no visibility into how much a single morning note generation costs, nor how costs scale with portfolio size, number of managers, or number of tickers. Without cost tracking, we cannot answer basic questions like "how much does one note cost?" or "which agent is the biggest cost driver?" before deciding on pricing or optimizations.

## Goal (not decided)
Implement cost tracking that captures per-run cost breakdown by service (NVIDIA NIM, Tavily, AWS infrastructure) and by agent (MacroAgent, CompanyAgent, QuantAgent, RiskAgent, EditorAgent), aggregated per pipeline run, per ticker, per manager, and per day.

## Open Questions

1. **What metrics to track?** Token counts (input/output) per LLM call? API call counts per service? Wall-clock time? All three?
2. **Where to instrument?** Inside each agent node? At the pipeline/graph level? In a wrapper/middleware around external API calls?
3. **Where to store cost data?** Redis (already in stack), PostgreSQL (new table), or external (CloudWatch, NVIDIA dashboard, Tavily dashboard)?
4. **Granularity:** Cost per pipeline run? Per ticker? Per manager? Per day? All of the above?
5. **Real-time vs offline:** Do we need cost displayed in the API response / morning note, or is monthly dashboard review sufficient?
6. **Attribution:** How do we attribute shared infrastructure costs (ECS, RDS, Redis) to individual pipeline runs vs fixed monthly overhead?
7. **NVIDIA NIM token counts:** Does the NVIDIA NIM API response include token usage? If not, how do we estimate tokens?
8. **Tavily attribution:** Tavily charges per search call — how do we correlate search calls to specific tickers/agents?
9. **Cost alerting:** Should we alert when per-run cost exceeds a threshold? What threshold?
10. **Data retention:** How long do we keep cost records? Forever? 90 days?

## Open Scope

- [ ] Define cost metrics to capture (tokens, API calls, time)
- [ ] Select instrumentation points (agent nodes vs pipeline wrapper)
- [ ] Select cost data storage (Redis vs PostgreSQL vs external)
- [ ] Define aggregation granularity (run / ticker / manager / day)
- [ ] Resolve real-time vs offline display requirements
- [ ] Investigate NVIDIA NIM token count availability in API responses
- [ ] Define cost alerting thresholds (if any)
- [ ] Define data retention policy
- [ ] Estimate implementation effort vs value

## Related
- Issue #119 — Cost tracking & optimization (this IS that issue's architecture decision)
- Issue #153 — Cost optimization: share ticker-level data across managers (depends on cost data to measure savings)
- ADR-022 — Date-time-timezone (BRT freshness windows affect how often pipelines run)
- ADR-005 — Fail Visible (cost tracking failures should be visible, not silent)

## Decision Needed
Whether to build cost tracking instrumentation now, what to track, where to store it, and at what granularity. No implementation work should begin until these architecture questions are resolved. The output of this tracking will feed issue #153 (ticker cache optimization) by quantifying actual savings.
