# ADR-044: Telegram chat_id Lookup at API Layer via LangGraph State

**Status**: Accepted  
**Date**: 2026-12-04  
**Deciders**: Pradyumna (solo)  
**Related Issues**: #113 (Gestor onboarding + per-manager telegram_chat_id)  
**Follow-ups**: None  
**Supersedes/Depends on**: ADR-029 (approval gate), ADR-043 (telegram-chat-id-capture)

---

## Context

Issue #113 implements per-manager Telegram approval routing: each gestor gets their own `telegram_chat_id` instead of a single hardcoded `TELEGRAM_CHAT_ID`. 

**Original implementation**: The `send_note_node` (and later `approval_gate_node`) looked up the manager's `telegram_chat_id` from the database inside the graph node using a new `SessionLocal()` with a transaction.

**Problem**: This created a new SQLAlchemy/asyncpg database session *inside* the LangGraph node. When the session context manager exited during pytest-asyncio test teardown, SQLAlchemy's asyncpg connection pool tried to clean up connections by creating a task on the event loop — but pytest-asyncio had already closed the event loop during test teardown. This caused two categories of failures:

1. **`RuntimeError: Event loop is closed`** — when asyncpg tried to create a task on the closed loop during pool cleanup
2. **`InterfaceError: cannot perform operation: another operation is in progress`** — when concurrent graph execution tried to use the same connection pool with overlapping transactions

These were not logic bugs but **test infrastructure failures** caused by creating database sessions inside graph nodes that run within pytest-asyncio's managed event loop.

---

## Decision

**Move the `telegram_chat_id` lookup to the API trigger endpoint** (before graph execution) and pass the `manager_chat_id` through LangGraph state to downstream nodes.

### Flow

1. **API trigger endpoint** (`POST /pipeline/trigger`): Looks up `manager.telegram_chat_id` using the existing authenticated session (already has a transaction for portfolio validation)
2. **Background task → Celery task**: Passes `manager_chat_id` as a parameter
3. **Celery worker**: Creates initial graph state with `manager_chat_id` via `create_initial_state()`
4. **Graph execution**: `approval_gate_node` reads `manager_chat_id` from state, passes it in interrupt payload; `send_note_node` reads `manager_chat_id` from state
5. **No database sessions inside any graph node** for chat_id lookup

### Implementation Changes

| Component | Change |
|-----------|--------|
| `POST /pipeline/trigger` | Fetch `manager.telegram_chat_id` in existing session, pass to background task |
| `run_pipeline_for_portfolio` service | Accept `manager_chat_id` param, pass to Celery task |
| Celery task `run_daily_pipeline_for_portfolio` | Accept `manager_chat_id`, pass to `create_initial_state()` |
| `create_initial_state()` | Accept `manager_chat_id` param, store in `AgentState` |
| `approval_gate_node` | Read `manager_chat_id` from `state.get("manager_chat_id")`, pass in interrupt payload |
| `send_note_node` | Read `manager_chat_id = state.get("manager_chat_id")`, pass to `build_telegram_channel()` |
| `build_telegram_channel()` | Accept optional `chat_id` param, fall back to global `TELEGRAM_CHAT_ID` |
| `AgentState` TypedDict | Add `manager_chat_id: int \| None` field |
| `create_initial_state()` | Add `manager_chat_id: int \| None = None` parameter |

---

## Consequences

### Positive

- **Eliminates asyncpg concurrency errors**: No database sessions inside graph nodes → no pool cleanup during pytest-asyncio teardown → no "Event loop is closed" or "another operation is in progress" errors
- **Clean separation of concerns**: API layer handles data fetching; graph nodes handle business logic
- **Proper LangGraph state usage**: Data flows through state, not side-channel DB lookups
- **Better testability**: Graph nodes are pure functions of state; easier to unit test with mocked state
- **Maintains all ADR-029 / ADR-043 decisions**: Per-manager routing, email correlation capture, RLS isolation, approval gate semantics unchanged

### Negative / Risks

- **API layer does more work**: Trigger endpoint now fetches `telegram_chat_id` (but it already had a session for portfolio validation)
- **State schema change**: `AgentState` gains new field; must be included in all `create_initial_state()` calls
- **Migration**: Existing test state factories must include `manager_chat_id` (done in test fixes)

---

## Implementation Plan (Issue #113)

| Component | Change |
|-----------|--------|
| `app/api/routes/pipeline.py` | Fetch `telegram_chat_id` in trigger endpoint, pass to background task |
| `app/services/pipeline.py` | Accept `manager_chat_id`, pass to Celery task |
| `app/workers/pipeline.py` | Accept `manager_chat_id` in Celery task, pass to `create_initial_state()` |
| `app/graph/state.py` | Add `manager_chat_id` to `AgentState`, update `create_initial_state()` |
| `app/agents/approval_gate.py` | Read `manager_chat_id` from state, pass in interrupt payload |
| `app/agents/send.py` | Read `manager_chat_id` from state, pass to `build_telegram_channel()` |
| `app/services/channels/factory.py` | Accept optional `chat_id` parameter |
| Unit tests | Fix mocks to provide `manager_chat_id` in state |

---

## Consequences

### Positive

- **Eliminates integration test flakiness**: All 122 integration tests pass consistently
- **Cleaner architecture**: Data fetching at API boundary; graph is pure state transformation
- **Zero test flakiness**: Unit tests (135) + Integration tests (121) all pass consistently
- **Performance**: Avoids extra DB round-trip inside graph; lookup happens once at API boundary

### Negative / Risks

- **State size increase**: Minor (`manager_chat_id` is a single int)
- **API layer coupling**: Trigger endpoint now knows about Telegram routing (acceptable — it's the entry point)

---

## Testing

All tests pass:

| Test Suite | Result |
|------------|--------|
| Unit tests (135) | ✅ Pass |
| Integration tests (122) | ✅ Pass |
| Standalone graph test | ✅ Pass |
| Ruff / Mypy | ✅ Clean |

---

## References

- [Issue #113](https://github.com/pradyumna-001/FinAgent/issues/113) — Gestor onboarding + per-manager telegram_chat_id
- [ADR-029](docs/adrs/029-approval-gate.md) — Approval gate architecture
- [ADR-043](docs/adrs/043-telegram-chat-id-capture.md) — Telegram chat_id capture flow
- [PR #160](https://github.com/pradyumna-001/FinAgent/pull/160) — Implementation PR