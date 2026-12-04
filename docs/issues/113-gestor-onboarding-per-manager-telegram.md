# Gestor onboarding + per-manager telegram_chat_id (multi-ticker aware)

## Status
Open — re-stated for multi-ticker morning notes architecture (#122, #127 merged)

## Problem
The Telegram approval gate currently uses a single hardcoded `chat_id` via `settings.TELEGRAM_CHAT_ID` (`app/services/channels/factory.py`). This means all Telegram approvals go to one chat, regardless of which gestor owns the morning note.

With the multi-ticker architecture (#122, #127), each `MorningNote` now covers **N tickers** (a whole portfolio) and is owned by a single manager. Approvals for that note must route to the note's owner, not a shared chat. Each gestor needs their own `telegram_chat_id` on the `managers` table so the gate can send the approval message to the right person.

## What changed since #113 was originally written
- **Before**: One morning note = one ticker. Telegram gate sent to a single hardcoded chat.
- **After (#122/#127)**: One morning note = N tickers (a portfolio). The gate's "skip Telegram + INFO DataFlag when no chat_id" behavior now applies to a **multi-ticker note** rather than a single-ticker note.
- The per-manager `chat_id` concept itself is unchanged — still one chat per gestor.

## Acceptance Criteria
- [ ] Migration: `managers` table += `telegram_chat_id bigint NULL` (+ RLS/GRANTs audit)
- [ ] Minimal admin onboarding: script or admin endpoint to create a `Manager` row and capture `chat_id` (gestor messages the bot once; `getUpdates` captures id); flow documented
- [ ] Gate behavior when manager has no `chat_id`: skip Telegram, pipeline completes with INFO `DataFlag` — applies to the multi-ticker `MorningNote` (all N tickers)
- [ ] Unit + migration regression tests
- [ ] Verify gate works with multi-ticker `MorningNote` (tickers JSONB array, not single `company_id`)

## Dependencies
- Requires: #109, #110
- Related: #122 (multi-ticker morning notes), #127 (portfolio-level trigger)
- Blocks: #116 (onboard first real gestores — needs per-manager chat_id)

## Open Questions
1. Should the admin onboarding endpoint also create a default `Portfolio` for the new manager, or is portfolio creation a separate step (#116 scope)?
2. When a manager has multiple portfolios, does each get its own Telegram approval, or one consolidated approval? (Currently one `MorningNote` per portfolio trigger, so one approval per portfolio.)
3. Does the `getUpdates` chat_id capture flow need rate limiting or bot username validation?

## Related
- Issue #116 — Onboard first gestores (blocked by this)
- Issue #122 — Multi-ticker Morning Notes (changes gate context to N tickers)
- Issue #127 — Worker & API: Portfolio-Level Trigger (one note per portfolio)
- ADR-029 — Approval gate design
- `app/services/channels/factory.py` — `build_telegram_channel()` reads single `settings.TELEGRAM_CHAT_ID`
- `app/db/models.py` — `Manager` model (no `telegram_chat_id` column yet)

## Decision Needed
Confirm the re-stated scope above, then create the branch and implement AC #1 (migration) first.