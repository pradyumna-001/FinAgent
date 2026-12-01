# ADR-041: Deploy Watchdog — Healthcheck Ping Location

**Status**: Accepted  
**Date**: 2026-12-01  
**Deciders**: Pradyumna (solo)  
**Related Issues**: #115 (Deploy watchdog — dead-man's switch for 6 AM pipeline)  
**Supersedes/Depends on**: ADR-040 (completion signal = MorningNote → COMPLETED)

---

## Context

Per ADR-040 (Option A), the healthcheck ping must fire only when a `MorningNote` reaches `status='completed'`. That status change happens in `finalize_morning_note_node` (app/agents/finalize.py), immediately after the successful `UPDATE morning_notes SET status = 'completed'` (line 83-84), guarded by `decision == "approved"` and `rowcount > 0`.

We must decide where in the execution path the HTTP ping to healthchecks.io (or equivalent) is triggered.

---

## Decision: Option A — Ping inside `finalize_morning_note_node` (app/agents/finalize.py)

The ping fires from within `finalize_morning_note_node`, right after the DB row is confirmed COMPLETED. It is a fire-and-forget GET to the healthchecks.io URL (or equivalent endpoint), wrapped in try/except so a ping failure never fails the pipeline (ADR-005: Fail Visible — log + DataFlag, do not raise).

### Options Considered

#### Option A: Ping inside `finalize_morning_note_node` — SELECTED

| Pros | Cons |
|------|------|
| Closest to the success signal — fires exactly when the DB row becomes COMPLETED | Couples watchdog logic to a graph agent node; the node now has an external HTTP dependency |
| Simple to test in isolation — unit test the node with a mock HTTP client | If healthchecks.io is unreachable, the node could fail (mitigated by try/except + DataFlag) |
| Only fires on genuine COMPLETED transitions (not re-runs, not rejected notes) | Need to pass the healthchecks URL into the node (via `settings.HEALTHCHECKS_IO_URL`) |
| No overengineering — no Celery chains, chords, or result backend needed | |

#### Option B: Ping in `run_daily_pipeline_for_portfolio` Celery task — REJECTED

| Pros | Cons |
|------|------|
| Keeps graph nodes pure — no HTTP side effects in agent code | Can't distinguish "graph ran" from "note actually reached COMPLETED" — task returns OK even if finalize was a no-op (rejected decision) |
| One place for all pipeline-task side effects | Violates ADR-040: success = COMPLETED note, not just task completion |
| Easy to add retry logic for the ping itself | Less precise signal — false positives possible |

#### Option C: Separate chained Celery task (`ping_healthchecks`) — REJECTED

| Pros | Cons |
|------|------|
| Clean separation — ping is its own task, independently retryable | Adds infrastructure complexity (chords, result backend) for a simple fire-and-forget ping |
| Ping failure doesn't affect pipeline task | Over-engineered for a dead-man's switch ping |
| | Still can't verify COMPLETED status without querying the DB |

### Why Option A

- **ADR-040 alignment:** Success = `MorningNote.COMPLETED`. The only place that status change is observable is inside `finalize_morning_note_node` after the successful UPDATE.
- **No overengineering:** A single HTTP GET inside the node is simpler than Celery chains/chords or a separate task.
- **Fail Visible (ADR-005):** A ping failure is logged and surfaced as a DataFlag, never allowed to crash the pipeline or mask a genuine completion.
- **Simple to test:** The node already takes `state` and returns a dict; adding a mockable HTTP call is straightforward for unit tests.

---

## Consequences

### Positive

- Ping fires only on genuine end-to-end success (graph ran + manager approved + DB updated)
- No false positives from tasks that return OK but leave notes stuck in GENERATING
- Minimal code change — one function, one config field, one HTTP call
- Easy to unit test with a mock HTTP client

### Negative / Risks

- **External dependency in a graph node:** `finalize_morning_note_node` now calls out to healthchecks.io. Mitigated by try/except — ping failure is a DataFlag, not an exception.
- **Config coupling:** The node reads `settings.HEALTHCHECKS_IO_URL`. If unset, the ping is skipped (no-op) — this is acceptable for local dev/CI where no watchback URL is configured.
- **No retry on ping failure:** Fire-and-forget. A transient ping failure is logged as a warning DataFlag but not retried. Acceptable — the watchdog detects silence on its own schedule, not per-ping.

---

## Implementation Plan (Issue #115 — Phase 2)

| Phase | Step | Description |
|-------|------|-------------|
| 2 | Add config field | `HEALTHCHECKS_IO_URL: str | None = Field(default=None, ...)` in `app/core/config.py` |
| 2 | Add ping call | In `finalize_morning_note_node`, after successful COMPLETED UPDATE, fire `httpx.get(settings.HEALTHCHECKS_IO_URL)` wrapped in try/except; on failure, append `DataFlag(source="finalize_node", severity=Severity.WARNING, message=...)` |
| 2 | No-op when URL unset | If `settings.HEALTHCHECKS_IO_URL` is None, skip the ping entirely (local dev / CI) |
| 2 | Unit tests | Test ping fires on approved + rowcount > 0; test no ping on rejected/None decision; test ping failure → DataFlag, no exception |

---

## Testing

| Test | Scope |
|------|-------|
| Unit | `finalize_morning_note_node` calls `httpx.get` only when `decision == "approved"` and rowcount > 0 |
| Unit | No HTTP call when decision is rejected/None or morning_note_id missing |
| Unit | Ping failure (httpx error) → DataFlag appended, no exception raised |
| Unit | Ping skipped when `HEALTHCHECKS_IO_URL` is None |
| Integration | End-to-end: scheduled run → COMPLETED → ping emitted (requires network or mock) |

---

## References

- [Issue #115](https://github.com/pradyumna-001/FinAgent/issues/115) — Deploy watchdog: dead-man's switch for 6 AM pipeline
- [ADR-040: Deploy Watchdog — Completion Signal](docs/adrs/040-deploy-watchdog-completion-signal.md) — Option A: ping on `MorningNote` → `COMPLETED`
- [ADR-005: Fail Visible](docs/adrs/005-fail-visible.md) — Never silent failures
- `app/agents/finalize.py` — `finalize_morning_note_node`, sets `COMPLETED` on approval (lines 22-130)
- `app/core/config.py` — pydantic-settings `Settings` class (lines 5-33)
- `app/services/tavily.py` — reference for `httpx` usage pattern (line 5)
- `app/utils/flags.py` — `DataFlag` and `Severity` for fail-visible error reporting (lines 19-57)
- `DEPLOYMENT.md` — Production deployment guide (ECS task definitions, monitoring)
