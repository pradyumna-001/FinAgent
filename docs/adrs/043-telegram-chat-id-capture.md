# ADR-043: Telegram chat_id Capture Flow for Per-Manager Approval Routing

**Status**: Accepted  
**Date**: 2026-12-02  
**Deciders**: Pradyumna (solo)  
**Related Issues**: #113 (Gestor onboarding + per-manager telegram_chat_id)  
**Follow-ups**: #159 (self-service gestor signup)  
**Supersedes/Depends on**: None

---

## Context

Issue #113 Acceptance Criteria:

- **AC #2**: Minimal admin onboarding — script or admin endpoint to create a `Manager` row and capture `chat_id` (gestor messages the bot once; `getUpdates` captures id); flow documented
- **AC #3**: Gate behavior when manager has no `chat_id`: skip Telegram, pipeline completes with INFO `DataFlag`

The Telegram approval gate previously used a single hardcoded `chat_id` via `settings.TELEGRAM_CHAT_ID` (`app/services/channels/factory.py`). With multi-ticker morning notes (#122, #127), each `MorningNote` belongs to one manager and approvals must route to that manager's Telegram chat.

Two constraints drive the design:

1. **Telegram bots cannot initiate conversations.** A user must message the bot first before the bot can send to them.
2. **`getUpdates` returns all pending updates**, not filtered by user. If multiple managers message the bot, blindly taking the most recent `chat_id` could assign the wrong manager's chat_id to another manager's account.

## Decision: Correlate Telegram Message to Manager via Email in Message Text

### Flow

1. **Admin creates `Manager` row** via `POST /admin/managers` (Issue #113, Phase 2). `telegram_chat_id = NULL`, `is_admin = false`.
2. **Gestor messages the bot**: `/start gestor@empresa.com` — the email they use to log in (unique per `Manager.email`).
3. **Gestor authenticates via JWT** and calls `GET /me/telegram-capture` (authenticated via `get_current_manager`).
4. **Endpoint calls `getUpdates`**, filters for the update whose `message.text` contains that manager's email, extracts `chat.id` from that specific update.
5. **Stores `chat_id`** on their `Manager` row via `UPDATE managers SET telegram_chat_id = ? WHERE id = ?`.

### Options Considered

#### Option A: Correlate by email in message text — SELECTED

| Pros | Cons |
|------|------|
| Zero risk of assigning wrong `chat_id` to another manager | Gestor must include their email in the Telegram message |
| No second bot, no manual `chat_id` entry | Slightly more UX friction than blind capture |
| No admin intervention per gestor | Requires parsing `message.text` from updates |
| Uses existing `Manager.email` uniqueness (`unique=True`) | |
| Simple implementation — `getUpdates` + text filter + `UPDATE` | |

#### Option B: Blind capture of most recent `chat_id` — REJECTED

| Pros | Cons |
|------|------|
| Simplest UX — gestor just messages the bot, no email needed | High risk of wrong `chat_id` if multiple managers message the bot |
| No text parsing needed | No correlation between Telegram user and `Manager` row |
| | Could assign Manager A's chat_id to Manager B's account |

#### Option C: Manager manually enters `chat_id` via web form — REJECTED

| Pros | Cons |
|------|------|
| Most reliable — no ambiguity | Requires gestor to use @userinfobot or similar to find their `chat_id` |
| No bot message parsing needed | Extra step for gestor; worse UX |
| | Second bot dependency |

### Why Option A

- **Security:** JWT identifies the caller; email in message text correlates the Telegram update to the correct `Manager` row. No cross-manager contamination.
- **Practicality:** Gestor includes their email once in the bot message. No second bot, no manual `chat_id` lookup, no admin intervention per gestor.
- **Leverages existing uniqueness:** `Manager.email` is `unique=True`, so the email is a reliable correlation key.
- **Self-service:** Fits the future self-service signup flow (Issue #159) where gestors onboard themselves.

---

## Consequences

### Positive

- Secure per-manager `chat_id` capture without admin intervention
- No new infrastructure — uses existing `TELEGRAM_BOT_TOKEN` and `getUpdates`
- Zero new cost
- Simple implementation pattern
- Compatible with future self-service signup (Issue #159)

### Negative / Risks

- **UX friction:** Gestor must type their email in the Telegram message (`/start email@empresa.com`)
- **Email typo risk:** If gestor mistypes their email in the Telegram message, correlation fails and `chat_id` is not captured. Gestor can retry with corrected email.
- **Message text parsing:** Endpoint must handle `message.text` being `None` (e.g., media messages without captions)
- **Multiple matching updates:** If a gestor messages `/start email` multiple times, the most recent matching update wins

---

## Implementation Plan (Issue #113 — Phase 2)

| Phase | Step | Description |
|-------|------|-------------|
| 2 | Chat ID capture endpoint | `GET /me/telegram-capture` — authenticated manager captures their `chat_id` |
| 2 | `getUpdates` call | Instantiate `Bot(token=settings.TELEGRAM_BOT_TOKEN)`, call `get_updates()` |
| 2 | Correlation logic | Filter updates where `message.text` contains `manager.email`; extract `message.chat.id` |
| 2 | Database update | `UPDATE managers SET telegram_chat_id = chat_id WHERE id = manager.id` |
| 2 | CLI script | Local dev version of the capture flow |
| 2 | Tests | Unit tests for capture endpoint logic |

---

## Testing

| Test | Scope |
|------|-------|
| Unit | Capture endpoint finds matching update by email and stores `chat_id` |
| Unit | Capture endpoint ignores updates without matching email |
| Unit | Capture endpoint handles `message.text = None` gracefully |
| Unit | Capture endpoint updates only the caller's `Manager` row (not others) |
| Integration | End-to-end: admin creates manager → gestor messages bot → gestor captures `chat_id` → gate routes to that `chat_id` |

---

## References

- [Issue #113](https://github.com/pradyumna-001/FinAgent/issues/113) — Gestor onboarding + per-manager telegram_chat_id
- [Issue #159](https://github.com/pradyumna-001/FinAgent/issues/159) — Self-service gestor signup
- `app/workers/telegram_poller.py:57` — `bot.get_updates()` pattern
- `app/services/channels/factory.py` — `Bot(token=settings.TELEGRAM_BOT_TOKEN)` pattern
- `app/db/models.py` — `Manager.email` unique constraint (line 33)
- `app/core/config.py` — `TELEGRAM_BOT_TOKEN`
