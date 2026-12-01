# ADR-040: Deploy Watchdog — Completion Signal for Dead-Man's Switch

**Status**: Accepted  
**Date**: 2026-12-01  
**Deciders**: Pradyumna (solo)  
**Related Issues**: #115 (Deploy watchdog — dead-man's switch for 6 AM pipeline), #116 (Onboard first gestores — blocked by #115)

---

## Context

Issue #115 Acceptance Criteria:

- **AC #1**: Celery Beat job pings healthchecks.io (or equivalent) after each successful scheduled pipeline run
- **AC #2**: Alert when no ping by 06:30 BRT
- **AC #3**: LangSmith tracing verified enabled in production (`LANGCHAIN_TRACING_V2=true`)
- **AC #4**: Documented in DEPLOYMENT.md

The watchdog needs a definition of "successful scheduled pipeline run." The pipeline runs on Celery Beat at 9:30 UTC (6:30 AM BRT) via `run_daily_pipelines_for_all_portfolios` → `run_daily_pipeline_for_portfolio` (app/workers/pipeline.py:120-214). Each run inserts a `MorningNote` row with `status=GENERATING` (line 188), then executes the LangGraph, whose terminal node `finalize` sets `status=COMPLETED` only on manager approval (app/agents/finalize.py:34).

We must decide what event triggers the healthcheck ping that tells the watchdog "this portfolio's morning note succeeded today."

---

## Decision: Option A — Ping when `MorningNote` reaches `COMPLETED` status

The healthcheck ping fires when the `MorningNote` row transitions to `status='completed'`, i.e., when the `finalize` node confirms manager approval. The ping is tied to the DB-level completion signal, not merely to the Celery task returning without error.

### Ping location

Ping fires from the `finalize_morning_note_node` (app/agents/finalize.py) immediately after the successful `UPDATE morning_notes SET status = 'completed'` (line 83-84), guarded so it only fires when `decision == "approved"` and the row was actually updated (rowcount > 0).

### Options Considered

#### Option A: Ping on `MorningNote` → `COMPLETED` — SELECTED

| Pros | Cons |
|------|------|
| True end-to-end success: DB row confirms the note actually finished and was approved | Depends on manager approval — if no approval, note never reaches COMPLETED even if the graph ran cleanly |
| Matches AC #2 literally ("no successful **note** by 06:30 BRT") — a *note*, not just a task run | A pipeline that errors before `finalize` produces no ping → watchdog alerts (correct per dead-man's switch semantics) |
| Simple watchdog query: `SELECT COUNT(*) FROM morning_notes WHERE status='completed' AND generated_at = today` | Requires ping logic inside the graph node / worker path, not a trivial Celery task wrapper |
| Aligns with ADR-005 (Fail Visible): no silent success | If manager never approves, watchdog will page — this is intended behavior |

#### Option B: Ping when Celery task completes without raising — REJECTED

| Pros | Cons |
|------|------|
| Decoupled from manager approval — ping fires even if note stays PENDING | Doesn't confirm a note was actually generated; task could return OK without writing a COMPLETED note |
| Simple to implement — wrap task body, ping in `finally`/`else` | Silent failure possible: task returns OK but note stuck in GENERATING → watchdog falsely believes all is well |
| | Violates AC #2 spirit: "successful note" ≠ "task didn't crash" |

#### Option C: Ping when LangGraph reaches `END` — REJECTED

| Pros | Cons |
|------|------|
| Confirms the full graph executed to completion | Graph reaching END doesn't guarantee DB row updated to COMPLETED (finalize is a no-op on rejected decision) |
| Closest to "pipeline ran" signal | More complex — need to hook into graph execution rather than Celery task boundary |
| | Doesn't confirm the note was actually approved and marked complete |

### Why Option A

- **AC #2 says "no successful note by 06:30 BRT"** — the unit of success is the *note*, not the task run. Option A is the only option that confirms a note actually reached COMPLETED.
- **Fail Visible (ADR-005):** If the graph never reaches `finalize`, or `finalize` doesn't approve, no ping fires → watchdog pages. This is the correct dead-man's switch behavior.
- **Single source of truth:** The DB `MorningNote.status` is the canonical record of whether a run succeeded. Watchdog queries the same table the pipeline writes to.

---

## Consequences

### Positive

- Watchdog alert accurately reflects "no successful note by 06:30 BRT" per AC #2
- Ping only fires on genuine end-to-end success (graph ran + manager approved + DB updated)
- No false positives from tasks that return OK but leave notes stuck in GENERATING
- Simple, testable signal: query `morning_notes` for today's COMPLETED rows

### Negative / Risks

- **Manager approval dependency:** If a manager never reviews/approves, the note stays PENDING/GENERATING, no ping fires, and the watchdog pages. This is intended but means the watchdog is sensitive to approval latency, not just pipeline health.
- **Ping placement:** The ping must fire inside the `finalize` node path (or immediately after it), coupling watchdog logic to graph execution. This is more invasive than a Celery task wrapper but necessary for correctness.
- **No ping for rejected notes:** A rejected note correctly produces no ping — the watchdog treats it as "no successful note today," which is the desired dead-man's switch behavior.

---

## Implementation Plan (Issue #115 — Phase 1)

| Phase | Step | Description |
|-------|------|-------------|
| 1 | Completion signal decision | This ADR (Option A: ping on `MorningNote` → `COMPLETED`) |
| 1 | Healthcheck ping | Add ping call in `finalize_morning_note_node` after successful COMPLETED update; config for healthchecks.io URL |
| 2 | Watchdog task | Celery Beat task at/after 06:30 BRT checking last ping time; alert on silence |
| 3 | LangSmith verification | Confirm `LANGCHAIN_TRACING_V2=true` in production env (no code change if already set) |
| 3 | DEPLOYMENT.md | Document watchdog flow, ping endpoint, alert path |

---

## Testing

| Test | Scope |
|------|-------|
| Unit | `finalize_morning_note_node` fires ping only when `decision == "approved"` and rowcount > 0 |
| Unit | No ping when decision is rejected/None or morning_note_id missing |
| Integration | End-to-end: scheduled run → COMPLETED → ping emitted |
| Watchdog | Query `morning_notes` for today's COMPLETED rows; verify count matches successful runs |

---

## References

- [Issue #115](https://github.com/pradyumna-001/FinAgent/issues/115) — Deploy watchdog: dead-man's switch for 6 AM pipeline
- [Issue #116](https://github.com/pradyumna-001/FinAgent/issues/116) — Onboard first gestores (blocked by #115)
- `app/workers/pipeline.py` — Celery Beat schedule and `run_daily_pipeline_for_portfolio` task (lines 120-214)
- `app/agents/finalize.py` — `finalize_morning_note_node`, sets `COMPLETED` on approval (lines 22-130)
- `app/db/models.py` — `MorningNoteStatus` enum and `MorningNote` table (lines 74-108)
- `app/graph/pipeline.py` — graph ends at `finalize` → `END` (lines 216-234)
- [ADR-005: Fail Visible](docs/adrs/005-fail-visible.md) — Never silent failures
- `DEPLOYMENT.md` — Production deployment guide (ECS task definitions, monitoring)
