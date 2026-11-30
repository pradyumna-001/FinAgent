# ADR-036: Multi-Ticker SSE Events — Consolidated Per Agent Type

**Status**: Accepted
**Date**: 2026-10-28
**Deciders**: Pradyumna (solo)
**Related Issues**: #122 (multi-ticker morning notes), ADR-031 (AgentState), ADR-032 (fan-out), ADR-035 (editor), #128 (implementation issue)
**Decision Confirmed**: 2026-11-30 — Option A (wrapper nodes) confirmed for implementation in issue #128

---

## Context

Current SSE events (single-ticker):
- `agent_started` — per agent
- `agent_completed` — per agent, includes `confidence_score`
- `note_ready` — single event with `morning_note_id`
- `pipeline_failed` — on fatal error

Multi-ticker graph (ADR-032): Company/Quant/Risk agents run via `map` pattern — N parallel iterations per agent type.

---

## Options Considered

### Option A — Wrapper Nodes (Chosen)
Wrapper nodes (`company_wrapper`, `quant_wrapper`, `risk_wrapper`) invoke agent maps internally and emit consolidated `agent_completed` after all slices complete.

**Pros:**
- Clean per-agent-type events — frontend gets one progress bar per agent type
- Wrapper measures `duration_ms` cleanly (timer around `ainvoke`)
- Keeps LangGraph `Send` parallelism within each agent type's slices (wrapper adds only one `await` per node, not serialization of slices)
- Explicit and version-agnostic — no reliance on LangGraph map completion hooks

**Cons:**
- Major graph restructuring — replaces `Send` fan-out edges with wrapper node edges
- Extra nodes added just for SSE/metrics
- `avg_confidence_score` cannot be read from `confidence_scores` at wrapper time (populated by EditorAgent, which runs after consolidate). Each agent node must return its per-ticker confidence in its output dict so the wrapper can read it from merged result state.

### Option B — Keep Send Fan-Out, Detect Slice Completion in State
Keep current `Send` fan-out, add state-based tracking (counter/flags) so a wrapper node knows when all slices of an agent type finish.

**Pros:** Keeps current graph structure, minimal restructuring.

**Cons:** LangGraph `Send` has no built-in "map complete" hook. State-based completion tracking is complex and fragile — easy to introduce race conditions or missed completions.

### Option C — Emit Consolidated Events from `consolidate` Node
No wrapper nodes — emit all three agent type events from `consolidate`, which runs after all agent types finish.

**Pros:** Simplest — no new nodes, no graph restructuring.

**Cons:** All three agent events fire together (no per-type timing). `duration_ms` would be total time, not per-agent-type. `avg_confidence_score` harder to compute per-type. Mixes SSE concerns with consolidation business logic.

**Why Option A:** Options B and C have more cons than pros. Option A's graph restructuring is manageable and gives clean per-agent-type events with timing metrics, which is the core requirement.

---

## Decision: Option A — Wrapper Nodes (Consolidated Events Per Agent Type)

### Event Schema Changes

#### `agent_started` (unchanged, fires once per agent type)
```json
{
  "event_type": "agent_started",
  "agent_name": "company",
  "timestamp": "2026-10-28T12:00:00Z"
}
```

#### `agent_completed` (NEW: includes tickers array + aggregate metrics)
```json
{
  "event_type": "agent_completed",
  "agent_name": "company",
  "tickers": ["PETR4", "VALE3", "ITUB4"],
  "ticker_count": 3,
  "duration_ms": 2340,
  "avg_confidence_score": 0.82,
  "timestamp": "2026-10-28T12:00:02Z"
}
```

#### `note_ready` (unchanged — single note)
```json
{
  "event_type": "note_ready",
  "morning_note_id": "123",
  "tickers": ["PETR4", "VALE3", "ITUB4"],
  "timestamp": "2026-10-28T12:00:15Z"
}
```

#### `pipeline_failed` (unchanged)
```json
{
  "event_type": "pipeline_failed",
  "flags": [...],
  "timestamp": "..."
}
```

### Implementation: Wrapper Nodes Track Map Completion

Since LangGraph `map` runs iterations internally, we need wrapper nodes to emit consolidated events:

```python
# app/graph/pipeline.py - ADD WRAPPER NODES

async def company_wrapper(state: AgentState) -> dict:
    """Runs company map, emits consolidated SSE event on completion."""
    start = time.perf_counter()
    result = await company_map.ainvoke(state)  # LangGraph map node
    elapsed = (time.perf_counter() - start) * 1000
    
    tickers = state["company_tickers"]
    # NOTE: confidence_scores is populated by EditorAgent (runs after consolidate),
    # so it is NOT available at wrapper time. Each agent node must return its
    # per-ticker confidence in its output dict (merged via merge_dicts) so the
    # wrapper can read it from `result`. See Concept 4 in issue #128 planning.
    confidences = result.get("confidence_scores", {})
    avg_conf = sum(confidences.get(t, {}).get("company", 1.0) for t in tickers) / len(tickers) if tickers else 1.0
    
    await sse_service.emit_event(state["pipeline_run_id"], {
        "event_type": "agent_completed",
        "agent_name": "company",
        "tickers": tickers,
        "ticker_count": len(tickers),
        "duration_ms": round(elapsed),
        "avg_confidence_score": round(avg_conf, 2),
        "timestamp": datetime.now(UTC).isoformat()
    })
    return result

# Same pattern for quant_wrapper, risk_wrapper
```

**Graph edges**:
```python
builder.add_edge("macro", "company_wrapper")
builder.add_edge("company_wrapper", "quant_wrapper")
builder.add_edge("quant_wrapper", "risk_wrapper")
builder.add_edge("risk_wrapper", "consolidate")
```

### Alternative: Post-Map Hook (If LangGraph Supports)

If LangGraph 1.2+ has map completion callbacks, use those instead of wrapper nodes. But wrapper nodes are explicit and version-agnostic.

---

## Consequences

### Positive
- **Frontend simplicity** — one progress bar per agent type, not per ticker
- **Lower SSE overhead** — 4 `agent_completed` events vs 4 × N
- **Meaningful metrics** — `duration_ms` for entire agent type, `avg_confidence_score`
- **Backward compatible** — single-ticker case: `tickers: ["PETR4"]`, `ticker_count: 1`

### Negative / Risks
- **Wrapper nodes add graph complexity** — extra nodes just for SSE
- **All-or-nothing visibility** — if 1 of 5 tickers fails in CompanyAgent, event still fires with partial results (check `flags` for failures)
- **Latency** — event fires after ALL tickers complete (not streaming per ticker)
- **Performance** — wrapper adds one `await` per wrapper node between agent types. Does not lose parallelism within slices (LangGraph `Send` still runs ticker slices in parallel inside each agent type). Small serialization overhead only.

---

## Migration Path

1. **Add wrapper nodes** in `app/graph/pipeline.py` for company, quant, risk
2. **Update `sse_service.emit_event`** calls in wrapper nodes
3. **Update frontend** (if exists) to handle `tickers` array in `agent_completed`
4. **Test** — verify event timing and payload with 3+ tickers

---

## Testing

| Test | Scope |
|------|-------|
| `tests/integration/test_sse_multi_ticker.py` | SSE events fire with correct tickers array, duration, avg confidence |
| `tests/unit/test_sse_payload.py` | Event schema validation for multi-ticker payloads |

---

## References

- ADR-031: Multi-Ticker AgentState & Graph
- ADR-032: Fan-out — LangGraph `map` pattern
- ADR-013: SSE Event Format (original)
- `app/services/sse.py` — SSE service
- `app/graph/pipeline.py` — graph definition