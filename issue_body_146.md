## Problem

The API trigger (`POST /pipeline/trigger`) currently generates and returns a UUID `morning_note_id` in the response (see `app/schemas/pipeline.py: TriggerResponse`). However, the worker (`run_daily_pipeline_for_portfolio`) ignores this UUID and creates its own `MorningNote` row with an integer primary key from the database.

Per ADR-034, the worker creates the `MorningNote` row synchronously before invoking the graph, gets the integer PK via `session.flush()`, and passes `str(morning_note.id)` to the graph state. The API's UUID is never used for the actual MorningNote row.

## Current Flow

1. API creates `morning_note_id = uuid4()` (UUID string)
2. API returns `TriggerResponse(morning_note_id=uuid, ...)`
3. Background task dispatches to Celery with `morning_note_id=uuid`
4. Worker receives UUID but **creates new DB row** with integer PK
5. Worker uses integer PK (converted to string) for graph state

## Question

Should we:
1. **Remove** `morning_note_id` from `TriggerResponse` (and API generation) — worker's integer PK is the source of truth
2. **Repurpose** the UUID — store it in a new `MorningNote.external_id` column for traceability
3. **Keep as-is** — accept the redundant UUID generation (harmless but confusing)

## Related

- #127 (implements worker with integer PK)
- ADR-034 (worker creates MorningNote)
- ADR-037 (API trigger schema)