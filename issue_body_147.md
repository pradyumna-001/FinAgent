## Problem

The dynamic portfolio dispatch in `run_daily_pipelines_for_all_portfolios` uses a loop with individual `celery_app.send_task()` calls:

```python
for portfolio_id in portfolio_ids:
    pipeline_run_id = str(uuid4())
    morning_note_id = str(uuid4())
    celery_app.send_task(
        "app.workers.pipeline.run_daily_pipeline_for_portfolio",
        args=[manager_id, portfolio_id, pipeline_run_id, morning_note_id]
    )
```

Each `send_task` is a separate Redis round-trip (LPUSH). For hundreds of portfolios, this adds unnecessary latency.

## Solution

Use Celery's `group` primitive to batch all tasks into a single Redis round-trip:

```python
from celery import group

# Collect all task signatures
task_signatures = [
    celery_app.tasks["app.workers.pipeline.run_daily_pipeline_for_portfolio"].s(
        manager_id, portfolio_id, str(uuid4()), str(uuid4())
    )
    for manager_id, portfolio_id in all_portfolios
]

# Dispatch all at once
group(task_signatures)()
```

## Benefits

- Single Redis round-trip regardless of portfolio count
- Atomic dispatch (all or nothing at broker level)
- Cleaner result handling if needed later

## Scope

This is an optimization. Current loop works correctly and is performant for < 500 portfolios. Can be done in a follow-up PR.

## Related

- #127 (implements current loop)
- #146 (morning_note_id UUID cleanup)