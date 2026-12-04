## Problem

The Celery beat schedule currently runs both:
1. `run-daily-pipeline` — old single-ticker task (`run_daily_pipeline`)
2. `run-daily-pipelines-portfolios` — new dynamic portfolio task (`run_daily_pipelines_for_all_portfolios`)

Both run at 9 UTC. The old task is deprecated (replaced by multi-ticker architecture in #126).

## Solution

After verifying the new dynamic task works correctly in production:
1. Remove `run-daily-pipeline` from `beat_schedule`
2. Remove the `run_daily_pipeline` task function (or mark deprecated)
3. Update any documentation referencing the old task

## Rollout Plan

1. **Week 1**: Deploy both tasks running in parallel (current state)
2. **Week 2**: Monitor new task success rate, verify MorningNote creation
3. **Week 3**: Disable old task in beat_schedule, keep function for manual triggers
4. **Week 4**: Remove old task function entirely

## Related

- #127 (adds new dynamic task)
- #126 (multi-ticker pipeline completion — prerequisite)
- ADR-034 (worker creates MorningNote per portfolio)