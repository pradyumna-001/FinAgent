# Discussion: New user onboarding flow — account → portfolio → morning notes

## Type
Discussion / Planning — architecture decision, not implementation

## Problem
There is no tracked issue for the end-to-end flow a new user experiences:

1. New user creates an account (Manager row)
2. User sets their portfolio (Portfolio + PortfolioHolding tickers)
3. User receives daily morning notes (portfolio-level pipeline run at 06:30 BRT)

Issue #113 covers only step 1 partially (creating a Manager row + capturing telegram_chat_id). Issue #127 covers the pipeline trigger side (portfolio-level MorningNote). But the **connective tissue** — account creation → portfolio setup → first daily note — has no owner.

## Goals of this discussion
Decide:
1. Where does "set your portfolio" live? (New issue under #116? New standalone issue? Part of #113?)
2. What's the UI/entry point for portfolio setup? (Admin endpoint? API? CLI script? First-run wizard?)
3. What tickers can a user add? (Any ticker from `companies` table? Validated against B3? Max count?)
4. Does a new user get a default portfolio, or must they create one explicitly?
5. How does the first daily morning note get triggered for a newly onboarded user? (Immediate test run? Wait for next 06:30 BRT beat?)

## Related issues
- #113 — Gestor onboarding + per-manager telegram_chat_id (Manager row creation, chat_id capture)
- #116 — Onboard first real gestores (referenced in journal as next after #113, not yet on GitHub)
- #122 — Multi-ticker Morning Notes (one note = N tickers)
- #127 — Worker & API: Portfolio-Level Trigger (POST /pipeline/trigger with manager_id + portfolio_id)
- #146 — API: evaluate removing morning_note_id UUID from trigger response
- #148 — Cleanup: remove old single-ticker beat task

## Open questions
1. **Account creation**: Is there a public signup endpoint, or are Managers created only via admin script? (#113 AC #2 mentions "script or admin endpoint")
2. **Portfolio creation endpoint**: Does `POST /portfolios` exist, or does it need to be built?
3. **Ticker validation**: When adding holdings, validate ticker exists in `companies` table? Auto-discover from B3?
4. **First-note experience**: After portfolio setup, trigger an immediate pipeline run so the user sees a morning note right away, or wait for the scheduled 06:30 BRT beat?
5. **Telegram opt-in**: Does the user get Telegram approvals immediately after chat_id capture, or is there a separate opt-in step?

## Decision needed
Scope and create the issue(s) that own the account → portfolio → morning notes flow. Candidate: a new issue (e.g., #156) titled "Onboarding flow: account creation → portfolio setup → first morning note" with the above questions as acceptance criteria.