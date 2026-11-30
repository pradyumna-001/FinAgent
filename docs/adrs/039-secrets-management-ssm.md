# ADR-039: Secrets Management — AWS SSM Parameter Store (Standard Tier)

**Status**: Accepted  
**Date**: 2026-11-30  
**Deciders**: Pradyumna (solo)  
**Related Issues**: #114 (Secrets management for production)

---

## Context

Issue #114 requires all production secrets to be sourced from AWS and injected as environment variables. No secrets may live in the repo, images, or docker-compose defaults.

Secrets in scope per Acceptance Criteria #1:
- `TELEGRAM_BOT_TOKEN`
- `GOOGLE_SERVICE_ACCOUNT_JSON` **path** (not the JSON blob itself)
- `SECRET_KEY`
- DB URLs (`DATABASE_URL`, `MIGRATION_DATABASE_URL`, `REDIS_URL`)

Constraint: **No budget** — must use AWS free tier only. The project has not yet deployed to AWS.

---

## Decision: Option A1 — SSM Parameter Store (Standard Tier)

Store each secret as an SSM Standard parameter (e.g., `/finagent/prod/SECRET_KEY`), fetch via `GetParameter` with `WithDecryption=True`, and inject as environment variables at container startup (ECS task definition `secret` references or entrypoint script).

**Parameter naming convention:** `/finagent/<environment>/<SECRET_NAME>`  
Examples:
- `/finagent/prod/SECRET_KEY`
- `/finagent/prod/TELEGRAM_BOT_TOKEN`
- `/finagent/prod/DATABASE_URL`
- `/finagent/prod/GOOGLE_SERVICE_ACCOUNT_JSON_PATH`

**Local development:** gitignored `.env` file populated from `.env.example` placeholders. No SSM calls locally.

---

## Options Considered

### Option A1: SSM Parameter Store (Standard) — SELECTED

| Pros | Cons |
|---|---|
| **$0 cost** — Standard parameters are free, unlimited count | 4 KB size limit per parameter |
| 10,000 API calls/month free tier | No automatic rotation |
| Simple key-value model | Single secret per parameter |
| Straightforward IAM policy (`ssm:GetParameter`) | |

**Why selected:** Zero cost fits the no-budget constraint. All in-scope secrets are small strings (tokens, URLs, path strings) — well under the 4 KB limit. `GOOGLE_SERVICE_ACCOUNT_JSON` is stored as a **path** string, not the blob, so size is not a concern.

### Option A2: Secrets Manager — REJECTED

| Pros | Cons |
|---|---|
| 64 KB secret size limit | ~$0.40/month per secret (~$2.40+/month for 6 secrets) |
| Built-in automatic rotation | API calls beyond free tier incur cost |
| Secret versioning | Overkill for this project's scale |
| DEPLOYMENT.md already references Secrets Manager ARNs | |

**Why rejected:** Violates the no-budget constraint. Secrets Manager has a recurring per-secret charge even with zero traffic.

### Option A3: Hybrid (SSM + Secrets Manager) — REJECTED

| Pros | Cons |
|---|---|
| Right tool for each type | Two services to manage |
| Cost-optimized | Two IAM policies |
| | Two retrieval paths in code |
| | More complex to document and operate |

**Why rejected:** Unnecessary complexity for six small secrets. Single service is simpler to implement, document, and audit.

---

## Consequences

### Positive
- **Zero ongoing cost** — fits free-tier-only constraint
- **Simple IAM** — one policy (`ssm:GetParameter` on `/finagent/*`)
- **No secrets in repo** — parameters live in AWS, not in git
- **No secrets in images** — injected as env vars at runtime
- **No defaults in docker-compose** — `POSTGRES_PASSWORD` etc. required via env, no fallback values

### Negative / Risks
- **4 KB size limit** — if any secret exceeds 4 KB, must migrate to Secrets Manager (revisit ADR)
- **No automatic rotation** — secrets must be rotated manually or via external process
- **SSM dependency at startup** — if SSM is unreachable in production, container fails to start (acceptable per fail-visible principle, ADR-005)
- **Local dev requires `.env`** — developer must create `.env` from `.env.example` before first run

---

## Decision B: Runtime Retrieval Mechanism — ECS Injects Secrets as Env Vars

**Selected:** Option B1 — ECS task definition injects SSM parameters as environment variables at container startup; app reads them via pure pydantic-settings (`BaseSettings` with `env_file=".env"`).

**ECS task definition pattern:**
```json
{
  "name": "SECRET_KEY",
  "valueFrom": "arn:aws:ssm:us-east-1:123456789012:parameter/finagent/prod/SECRET_KEY"
}
```

### Options Considered

| Option | Description | Pros | Cons |
|---|---|---|---|
| **B1: ECS injects as env vars** (SELECTED) | ECS `valueFrom` SSM reference injects decrypted value as env var before container starts | Zero app code changes; no boto3 dependency; simple IAM; matches DEPLOYMENT.md pattern | Only works on ECS/EKS; local dev uses `.env` separately |
| B2: Custom pydantic-settings source with boto3 | App fetches from SSM via boto3 at `Settings()` instantiation | Works everywhere; single source of truth | Adds cold start latency; boto3 dependency; more test complexity |
| B3: Entrypoint script fetches from SSM | Script exports secrets as env vars before exec'ing app | App code stays pure | Extra moving part; temp file / race condition risks |
| B4: Hybrid (ECS + boto3 fallback) | ECS primary, boto3 fallback if env var missing | Works on ECS and locally | Most complex; two retrieval paths; harder to audit |

### Why B1
- **Zero changes to `app/core/config.py`** — keeps the settings layer clean and testable.
- Matches how `DEPLOYMENT.md` already shows ECS task definitions (swapping Secrets Manager ARNs for SSM parameter ARNs).
- **No boto3 dependency** in the app means no AWS SDK import failures in unit tests.
- Local dev is already covered by `.env` (Decision C).
- Simple to document: "SSM → ECS injects as env var → pydantic-settings reads env."
- Fallback-to-boto3 (B4) adds complexity for marginal benefit. If ECS injection fails, the container won't start — acceptable per ADR-005 (fail visible).

---

## Decision C: Local Dev Flow — `.env.example` Committed + `.env` Gitignored

**Selected:** `.env.example` (committed, placeholder values) + `.env` (gitignored, real values). Matches AC #1 exactly.

### Options Considered

| Option | Description | Pros | Cons |
|---|---|---|---|
| **C1/C3: `.env.example` + gitignored `.env`** (SELECTED) | `.env.example` committed with placeholders; `.env` gitignored with real values | Clear onboarding; no secrets committed; matches AC #1 | Developer must copy `.env.example` to `.env` before first run |
| C2: Shell env vars only | Developer exports vars in shell; no `.env` file | No file to accidentally commit | Easy to forget variables; doesn't match AC #1 |

### Why C1
- `.gitignore` already covers `.env` (line 7) and `.env.*` (line 8), while un-ignoring `.env.example` (line 9) — no `.gitignore` changes needed.
- `app/core/config.py` already uses `env_file=".env"`, so pydantic-settings reads `.env` automatically.
- Standard practice, self-documenting via `.env.example`.

---

## Decision D: Error Handling — Fail Fast at Startup (D1)

**Selected:** D1 — `Settings()` raises `ValidationError` if any required secret env var is missing. No code change needed; pydantic `BaseSettings` does this by default for fields declared with `...` (no default).

### Options Considered

| Option | Behavior | Pros | Cons |
|---|---|---|---|
| **D1: Fail fast at startup** (SELECTED) | `Settings()` raises if required field missing | Obvious crash on boot; no partial-deploy surprises; aligns with ADR-005 | Container won't start if env var missing |
| D2: Fail visible + continue | Log warning, app starts but secret-dependent endpoints return 503 | App stays "up" | Masks critical config failure; violates ADR-005 |
| D3: Default fallback values | Use hardcoded defaults if env var missing | App always starts | **Secrets in code** — violates AC #1 and ADR-039 |

### Why D1
- A service without its secrets can't function. Better to crash on boot than silently operate with missing credentials.
- Aligns with ADR-005 (Fail Visible).
- Pydantic already enforces this — no implementation work required.

---

## Decision E: Caching — Module-Level Singleton (E1)

**Selected:** E1 — Keep the current `settings = Settings()` module-level singleton in `app/core/config.py:33`. No code change needed.

### Options Considered

| Option | Description | Pros | Cons |
|---|---|---|---|
| **E1: Module-level singleton** (SELECTED) | `settings = Settings()` at import; one env read at startup | Already working; trivial; secrets don't change at runtime | Can't refresh without restart (acceptable for secrets) |
| E2: `@lru_cache` factory | `@lru_cache` on `get_settings()` | Same as E1 but testable via `.cache_clear()` | Marginally more complex |

### Why E1
- Already cached at import time — exactly what we want for secrets.
- No refresh needed at runtime; secrets are static per deployment.

---

## Implementation Plan (Issue #114)

| Phase | Step | Description |
|-------|------|-------------|
| 1 | `.env.example` + gitignored `.env` | Create `.env.example` with placeholder values; verify `.gitignore` covers `.env` |
| 1 | docker-compose defaults | Remove default secrets (e.g., `finagent_secure_pass` fallback); require env vars |
| 1 | Repo secret scan | Confirm no committed credentials |
| 2 | ADR | This document (Decisions A and B) |
| 2 | ECS task definition secrets | Document `valueFrom: arn:ssm:...:parameter/finagent/prod/<SECRET>` pattern |
| 3 | DEPLOYMENT.md | Document retrieval path: SSM → env vars → app |
| 3 | CI secret scan | Add check that fails CI if secrets are committed |

---

## Testing

| Test | Scope |
|------|-------|
| Local dev | `.env.example` copies cleanly; app starts with `.env` |
| Production | ECS task receives secrets as env vars; app starts without hardcoded defaults |
| Repo scan | `grep` for hardcoded credentials returns nothing |

---

## References

- [Issue #114](https://github.com/pradyumna-001/FinAgent/issues/114) — Secrets management for production (SSM Parameter Store)
- `DEPLOYMENT.md` — Production deployment guide (ECS task definitions)
- `docker-compose.yml` — Local development container definitions
- [ADR-005: Fail Visible](docs/adrs/005-fail-visible.md) — Never silent failures
- AWS SSM Parameter Store pricing — Standard parameters: free
