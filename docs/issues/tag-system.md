# Issue Tag System — Time Tracking

Each issue doc in `docs/issues/` can carry a **time tag** indicating how long the issue took to complete. This helps track velocity and estimate effort for similar future issues.

## Tag Format

Add a `## Time Spent` section to the issue doc:

```
## Time Spent

time:5h
```

Where `N` is the number of hours worked on the issue, from start to close (including research, implementation, testing, and PR review).

## Tag Values

| Tag | Meaning |
|-----|---------|
| `time:<1h` | Less than 1 hour |
| `time:1h` | About 1 hour |
| `time:2h` | About 2 hours |
| `time:4h` | About 4 hours |
| `time:8h` | About 8 hours (1 day) |
| `time:16h` | About 2 days |
| `time:24h+` | More than 3 days |

Round to the nearest whole hour. If unsure, round up.

## Usage

- Add the tag when closing an issue (or when the PR is merged)
- The tag lives in the issue doc, not as a GitHub label
- Multiple time tags can be added if work was split across sessions (e.g., `time:3h`, `time:2h`)

## Example

```markdown
## Time Spent

time:5h
```