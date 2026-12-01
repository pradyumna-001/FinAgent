# ADR-042: Deploy Watchdog — Alert Channel and Check Approach

**Status**: Accepted  
**Date**: 2026-12-01  
**Deciders**: Pradyumna (solo)  
**Related Issues**: #115 (Deploy watchdog — dead-man's switch for 6 AM pipeline)  
**Follow-ups**: #155 (false positives from manager approval), #156 (email alerting via SNS)  
**Supersedes/Depends on**: ADR-040 (completion signal = MorningNote → COMPLETED), ADR-041 (ping location = inside finalize node)

---

## Context

Issue #115 Acceptance Criteria:

- **AC #2**: Alert when no ping by 06:30 BRT

Per ADR-040, success = `MorningNote` reaching `status='completed'`. Per ADR-041, the healthcheck ping fires inside `finalize_morning_note_node` only when that transition occurs. The watchdog must now detect when no ping arrives by 06:30 BRT (09:30 UTC) and alert the operator.

Two decisions are needed:

1. **Check approach**: What does the watchdog query to determine "no successful note by 06:30 BRT"?
2. **Alert channel**: How does the operator get paged?

---

## Decision 1: Check Approach — Option A — Query `MorningNote` Table

The watchdog queries `morning_notes` for `status='completed'` and `generated_at = today` (in UTC, corresponding to the BRT business day). If count is 0 by the deadline, it alerts.

### Options Considered

#### Option A: Query `MorningNote` table — SELECTED

| Pros | Cons |
|------|------|
| Directly measures "successful note" per ADR-040 | Depends on manager approval — false positive if note not yet approved (tracked in Issue #155) |
| Simple SQL query, no external dependencies | If pipeline ran but manager hasn't approved yet, watchdog alerts (intended dead-man's switch behavior) |
| Reuses existing DB schema — no new migration | |
| Self-contained — no external service dependency | |

#### Option B: healthchecks.io native alert — REJECTED

| Pros | Cons |
|------|------|
| Delegates "detect silence" to healthchecks.io | Watchdog is blind if healthchecks.io is down or misconfigured |
| No Celery task needed for the check | Less control over alert message/channel |
| | External service dependency; cost |

#### Option C: Separate heartbeat table — REJECTED

| Pros | Cons |
|------|------|
| Decoupled from MorningNote approval status | New table + Alembic migration — over-engineered |
| Can detect "ping fired but note never completed" | More infrastructure to operate |

### Why Option A

- **ADR-040 alignment:** Success = `MorningNote.COMPLETED`. Option A checks exactly that definition.
- **Self-contained:** Your code detects silence and alerts — no external service dependency.
- **No new migration:** Reuses the existing `morning_notes` table.
- **False positives are known and accepted** (tracked in Issue #155).

---

## Decision 2: Alert Channel — Log + Telegram for Now

The watchdog logs an error and sends a Telegram message to the configured chat ID when no COMPLETED note exists by the deadline. Email via SNS is deferred to Issue #156.

### Options Considered

#### Option A: Log + Telegram — SELECTED

| Pros | Cons |
|------|------|
| Zero new infrastructure — uses existing `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | Only works if Telegram is configured (`build_telegram_channel()` returns `None` if not) |
| Instant mobile notification — real "page" feel | Operator needs Telegram notifications enabled |
| Consistent with morning note delivery (send.py) | |
| No new AWS resources or IAM changes | |

#### Option B: Log Only — REJECTED

| Pros | Cons |
|------|------|
| Zero dependencies; works everywhere | Not a real page — operator might miss it |
| Simple | No proactive notification |

#### Option C: Email via SNS — REJECTED (deferred to Issue #156)

| Pros | Cons |
|------|------|
| Matches DEPLOYMENT.md monitoring section | Not implemented locally — new infrastructure |
| Traditional paging channel | New SNS topic, IAM, email subscription |
| | Operational overhead; not needed until real clients |

### Why Option A

- **Existing infrastructure:** Telegram bot token and chat ID already configured in `app/core/config.py`.
- **Zero new cost:** No AWS SNS setup, no IAM changes, no LocalStack for local testing.
- **Email deferred:** Tracked in Issue #156 for when real clients need on-call paging.

---

## Consequences

### Positive

- Watchdog alert accurately reflects "no successful note by 06:30 BRT" per AC #2
- Self-contained — no external service dependency for detecting silence
- Zero new infrastructure cost
- Instant Telegram notification to operator
- False positives documented in Issue #155 for future resolution
- Email path tracked in Issue #156 for future production needs

### Negative / Risks

- **False positives:** If manager hasn't approved by 06:30 BRT, watchdog pages even if pipeline ran fine (Issue #155)
- **Telegram dependency:** If Telegram not configured, `build_telegram_channel()` returns `None` — watchdog falls back to log only
- **No escalation:** Single Telegram message; no retry or escalation policy yet

---

## Implementation Plan (Issue #115 — Phase 3)

| Phase | Step | Description |
|-------|------|-------------|
| 3 | Watchdog task | New Celery Beat task `watchdog_deploy_check` in `app/workers/pipeline.py` |
| 3 | Beat schedule | Add task at 09:30 UTC (06:30 BRT) or slightly after to `beat_schedule` |
| 3 | DB query | Query `MorningNote` for `status='completed'` and `generated_at = today`; alert if count == 0 |
| 3 | Alert | Log error + Telegram message via `build_telegram_channel()` |
| 3 | Fail-visible | Wrap Telegram send in try/except → log + DataFlag on failure; skip if channel is None |
| 3 | Tests | Unit tests for watchdog task logic |
| 4 | LangSmith verification | Confirm `LANGCHAIN_TRACING_V2=true` in production (already set) |
| 5 | DEPLOYMENT.md | Document watchdog flow |

---

## Testing

| Test | Scope |
|------|-------|
| Unit | Watchdog task alerts when no COMPLETED note today |
| Unit | Watchdog task does not alert when COMPLETED note exists |
| Unit | Telegram failure → DataFlag, no exception |
| Unit | Telegram channel None → log only, no crash |

---

## References

- [Issue #115](https://github.com/pradyumna-001/FinAgent/issues/115) — Deploy watchdog: dead-man's switch for 6 AM pipeline
- [Issue #155](https://github.com/pradyumna-001/FinAgent/issues/155) — Watchdog false positives from manager approval
- [Issue #156](https://github.com/pradyumna-001/FinAgent/issues/156) — Watchdog: add email alerting via AWS SNS for production
- [ADR-040](docs/adrs/040-deploy-watchdog-completion-signal.md) — Completion signal = MorningNote → COMPLETED
- [ADR-041](docs/adrs/041-deploy-watchdog-ping-location.md) — Ping location = inside finalize node
- `app/workers/pipeline.py` — Celery Beat schedule and existing tasks (lines 53-67)
- `app/db/models.py` — `MorningNoteStatus` enum and `MorningNote` table (lines 74-108)
- `app/services/channels/factory.py` — `build_telegram_channel()` (lines 14-31)
- `app/services/channels/telegram_channel.py` — `TelegramChannel.send_message` (lines 107-111)
- `app/core/config.py` — `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (lines 28-29)
