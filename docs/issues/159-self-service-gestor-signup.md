# Self-service gestor signup: account creation + Telegram capture

## Status
Open — follow-up to Issue #113 (admin onboarding)

## Problem
Issue #113 implements admin-only onboarding: an admin creates a `Manager` row via `POST /admin/managers`, and the gestor later captures their Telegram `chat_id`. There is no way for a gestor to create their own account independently.

With a paid service coming, gestors need to self-onboard: create their account, connect their Telegram chat_id, and start receiving morning notes without admin intervention.

## Goals
1. **Self-service signup endpoint:** `POST /auth/signup` (or similar) — gestor provides `name`, `email`, `password`; backend creates `Manager` row with `telegram_chat_id = NULL`, `is_admin = false`, hashed password
2. **Telegram chat_id capture:** gestor messages the bot (`/start <email>`), then calls capture endpoint to store their `chat_id`
3. **Email verification (optional but recommended):** verify email before activating the account
4. **Rate limiting:** prevent abuse of signup endpoint

## Non-Goals (out of scope for this issue)
- Admin onboarding flow (covered by #113)
- Paid subscription / billing integration
- Portfolio setup (covered by #156 discussion)

## Related
- Issue #113 — Gestor onboarding + per-manager telegram_chat_id (admin onboarding, completed separately)
- Issue #156 — Discussion: New user onboarding flow — account → portfolio → morning notes
- `app/api/routes/auth.py` — existing auth routes (login, token)
- `app/services/auth.py` — AuthService
- `app/db/models.py` — Manager model (email unique, password_hash nullable)

## Open Questions
1. **Email verification:** Should signup send a verification email before the Manager can log in? Or activate immediately?
2. **Password hashing:** Should signup accept a plaintext password and hash it server-side? Or accept a pre-hashed `password_hash`?
3. **Rate limiting:** Should signup be rate-limited per IP or per email?
4. **Duplicate email:** What error if email already exists? (409 CONFLICT?)
5. **RLS:** New manager inserting their own row — does `finagent_app_admin` bypass apply, or does the signup endpoint use a different DB role?
6. **Welcome flow:** After signup + Telegram capture, should the gestor immediately receive a test morning note?

## Decision Needed
Scope and design the self-service signup endpoint. Create the route, schemas, and service logic. Address the open questions above before implementation begins.