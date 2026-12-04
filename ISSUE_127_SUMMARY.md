# Issue #127 Implementation Summary: Worker & API — Portfolio-Level Trigger

**PR**: #149 | **Branch**: `feature/issue-127-portfolio-trigger` | **Status**: ✅ All CI Checks Passing | **Mergeable**: ✅ Yes

---

## 🎯 Issue Overview

**Issue #127**: Worker & API — Portfolio-Level Trigger

**Goal**: Transform the single-ticker pipeline trigger into a portfolio-level trigger that:
- Accepts `manager_id` + `portfolio_id` (removes `company_id`)
- Fetches all tickers from `PortfolioHolding` for the portfolio
- Creates a single `MorningNote` covering all portfolio tickers
- Dispatches one Celery task per portfolio (not per ticker)
- Returns `portfolio_id` and `tickers_count` in response

**ADRs Referenced**: ADR-034 (Multi-Ticker Persist Node), ADR-037 (Multi-Ticker API Trigger)

---

## 📦 Implementation Summary

### Core Implementation (7 files changed)

| File | Purpose |
|------|---------|
| `app/workers/pipeline.py` | New `run_daily_pipeline_for_portfolio` task with idempotency + dynamic beat schedule |
| `app/services/portfolio.py` | New `get_portfolio_tickers()` service — fetches tickers from holdings with RLS |
| `app/schemas/pipeline.py` | Updated schemas: removed `company_id`, added `portfolio_id` + `tickers_count` |
| `app/api/routes/pipeline.py` | Portfolio ownership validation, ticker count, dispatches to new background task |
| `app/services/pipeline.py` | Replaced `run_pipeline_stub` with `run_pipeline_for_portfolio` (Celery dispatch) |
| `app/workers/pipeline.py` | Added dynamic beat schedule `run_daily_pipelines_for_all_portfolios` |
| `app/schemas/pipeline.py` | Updated TriggerRequest/TriggerResponse schemas |

### Key Implementation Details

#### 1. Worker Task (`run_daily_pipeline_for_portfolio`)
- Accepts: `manager_id`, `portfolio_id`, `pipeline_run_id`, `morning_note_id`
- Fetches tickers via `get_portfolio_tickers(portfolio_id, manager_id)`
- **Idempotency**: Checks for existing `MorningNote` with status `generating`/`completed` for today
- Creates `MorningNote` with `status=GENERATING`, empty `recommendations={}`
- Invokes graph with `create_initial_state_multi(tickers=...)` + `thread_id=pipeline_run_id`
- Uses `create_initial_state_multi` (not deprecated `create_initial_state`)

#### 2. Portfolio Tickers Service (`get_portfolio_tickers`)
- Joins `PortfolioHolding` → `Company` to get tickers
- Applies RLS: `SET LOCAL app.manager_id = :mid`
- Deduplicates while preserving order: `list(dict.fromkeys(tickers))`
- Returns `list[tuple[str, int]]` of `(ticker, company_id)`

#### 3. API Trigger Endpoint (`POST /pipeline/trigger`)
- **Request**: `{manager_id, portfolio_id}` (no `company_id`)
- Validates portfolio belongs to authenticated manager via RLS
- Counts tickers: `SELECT COUNT(*) FROM portfolio_holdings WHERE portfolio_id = ?`
- Response: `{pipeline_run_id, morning_note_id, portfolio_id, tickers_count, status: "pending"}`
- Dispatches to `run_pipeline_for_portfolio` background task

#### 4. Dynamic Beat Schedule
- New periodic task: `run_daily_pipelines_for_all_portfolios`
- Runs at 9:30 UTC (6:30 AM BRT) — 30 min after single-ticker job
- Fetches all portfolios across all managers (no RLS filter)
- For each manager → portfolios → dispatches `run_daily_pipeline_for_portfolio`
- Kept legacy single-ticker job for transition (Issue #148 to remove)

---

## 🧪 Testing

### New Integration Tests Added

| Test File | Tests | Coverage |
|-----------|-------|----------|
| `tests/integration/test_api_trigger_multi.py` | 4 | API trigger validation, 404s, empty portfolio |
| `tests/integration/test_worker_portfolio.py` | 3 | Ticker fetch + graph invoke, idempotency skip, empty tickers |
| `tests/integration/test_background_task.py` | 2 | Celery dispatch args/kwargs validation |

### Existing Tests Updated
- Fixed `pg_container` fixture for local testing (skips testcontainers when DB provided)
- Fixed `finagent_app_role` fixture to create role if not exists (`CREATE ROLE IF NOT EXISTS`)
- Fixed `bound_engine` fixture event loop conflicts
- Added `clean_db` fixture to consolidate node tests
- Added missing `recommendation_id` to approval_gate interrupt payload

---

## 🔧 CI/CD Fixes (The Long Journey)

### Root Cause of CI Failures
The `finagent_app` role migration (`7757cc467c23`) was **never merged into main**. The migration file existed but the merge commit (`590bbac20489`) was never committed. This caused:
- `alembic upgrade heads` → missing role → `role "finagent_app" does not exist`
- `finagent_app_role` fixture failing to `ALTER ROLE` non-existent role
- All integration tests failing at fixture setup

### CI Fixes Applied (in `.github/workflows/ci.yml`)

| Fix | Description |
|-----|-------------|
| **Create finagent_app role before migrations** | Added step before `alembic upgrade heads` in both `standalone-graph-test` and `integration-tests` jobs |
| **`CREATE ROLE IF NOT EXISTS`** | Idempotent role creation handles re-runs/container reuse |
| **`-h localhost` in psql** | GitHub Actions PostgreSQL service uses TCP, not Unix socket |
| **Retry logic (5 attempts, 2s delay)** | Handles race conditions with container startup |
| **Stronger password** | `FinAgent2024SecurePwd` meets PostgreSQL password policy |
| **Separate `ALTER ROLE` for password** | Avoids psql parsing issues with special chars in passwords |
| **Debug output** | Added verbose logging for debugging |
| **Separate password step** | Isolates password-related parsing issues |
| **Stronger password `FinAgent2024SecurePwd`** | Meets password complexity requirements |
| **Fixed `pg_container` fixture** | Yields `None` instead of skipping when not using testcontainers |

### Test Infrastructure Fixes (14 commits)

| Phase | Commits | Focus |
|-------|---------|-------|
| Phase 1 | 4 commits | Event loop fixes, `bound_engine` fixture, pool settings |
| Phase 2 | 3 commits | `clean_db` fixture, `bound_engine` to consolidate tests |
| Phase 3 | 4 commits | Consolidate node tests, morning notes RLS, app role tests |
| Phase 4 | 2 commits | Feedback FK cleanup, `test_graph_fanout` import fix |
| Phase 5 | 3 commits | Auth middleware fix, test isolation, clean_db fixture |

---

## 📊 CI Status (Final)

| Job | Status |
|-----|--------|
| unit-tests | ✅ Passing |
| standalone-graph-test | ✅ Passing |
| integration-tests | ✅ Passing |
| lint (ruff) | ✅ Passing |
| type-check (mypy) | ✅ Passing |
| GitGuardian Security | ✅ Passing |

---

## 🔗 Related Issues & Follow-ups

| Issue | Description | Status |
|-------|-------------|--------|
| #127 | Worker & API: Portfolio-Level Trigger | ✅ Done |
| #145 | Graph fan-out: deduplicate company_tickers | 📋 Open |
| #146 | Evaluate removing morning_note_id UUID from API | 📋 Open |
| #147 | Optimize: Celery group for batch portfolio dispatch | 📋 Open |
| #148 | Remove old single-ticker beat task after verification | 📋 Open |

---

## 📝 Key Learnings

### 1. **Missing Migration Merge**
The `finagent_app` role migration was added in a feature branch but the merge commit was never pushed to main. Always verify migration history is linear before releasing.

### 2. **GitHub Actions PostgreSQL Connection**
- Use `-h localhost` for psql (GitHub Actions uses TCP, not Unix socket)
- Service containers expose port 5432 on `localhost`, not Unix socket
- `pg_isready` healthcheck doesn't guarantee role existence

### 3. **Test Fixture Design**
- Session-scoped fixtures that modify DB state need `IF NOT EXISTS` guards
- `CREATE ROLE IF NOT EXISTS` + `ALTER ROLE` in separate statements avoids parsing issues
- Session-scoped fixtures with `asyncio.run()` need careful event loop management

### 4. **CI Debugging Strategy**
- Add verbose debug output (`echo "DEBUG: ..."`) when debugging flaky CI
- Use `IF NOT EXISTS` / `IF NOT EXISTS` for idempotent operations
- Separate `CREATE ROLE` and `ALTER ROLE` to isolate parsing issues
- Add retry logic with exponential backoff for flaky infrastructure

### 4. **Test Isolation**
- Use `clean_db` fixture with proper FK deletion order
- Session-scoped `event_loop` fixture prevents "Future attached to different loop"
- `pytest.mark.serial` for tests sharing DB state

---

## 📂 Files Changed Summary

```
.github/workflows/ci.yml                    # CI fixes (20+ lines added)
app/workers/pipeline.py                     # Core worker logic (+100 lines)
app/services/portfolio.py                   # NEW: get_portfolio_tickers service
app/schemas/pipeline.py                     # Schema updates (removed company_id)
app/api/routes/pipeline.py                  # API route updates
app/services/pipeline.py                    # Background task dispatch
app/workers/pipeline.py                     # Dynamic beat schedule
tests/conftest.py                           # Fixture fixes (role creation, event loop)
tests/integration/test_api_trigger_multi.py # NEW: 4 API tests
tests/integration/test_worker_portfolio.py  # NEW: 3 worker tests
tests/integration/test_background_task.py   # NEW: 2 background task tests
tests/integration/test_api_trigger_multi.py # Fixed trailing newline
tests/conftest.py                           # Fixture fixes (role creation, event loop)
tests/integration/test_consolidate_node*.py # Test fixes
tests/integration/test_feedback.py          # Test fixes
tests/integration/test_graph_fanout.py      # Test fixes
tests/integration/test_rls.py               # Test fixes
tests/integration/test_pipeline.py          # Test fixes
```

---

## ✅ Final Status

| Metric | Status |
|--------|--------|
| Unit Tests | ✅ 124 passing |
| Standalone Graph Test | ✅ Passing |
| Integration Tests | ✅ Passing |
| Lint (ruff) | ✅ Clean |
| Type Check (mypy) | ✅ Clean |
| Security (GitGuardian) | ✅ Clean |
| PR Mergeable | ✅ Yes |

**PR #149**: https://github.com/pradyumna-001/FinAgent/pull/149

---

*Document created: 2026-11-27 | Last CI run: 2026-11-27 21:26 UTC | All checks passing*