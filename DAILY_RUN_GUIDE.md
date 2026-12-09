# Daily Morning Run - Quick Guide (WSL2)

## Prerequisites (One-Time Done)
- ✅ Docker Desktop + WSL2 integration enabled
- ✅ `uv` installed
- ✅ `.env` with API keys (TAVILY, NVIDIA, TELEGRAM_BOT_TOKEN, SECRET_KEY)
- ✅ Manager "Prady" (id=1) with telegram_chat_id=8582724484
- ✅ Portfolio 1 with PETR4, VALE3, ITUB4

---

## Tomorrow Morning: Run These Commands

### Terminal 1: Main Pipeline
```bash
wsl
cd ~/FinAgent
source $HOME/.local/bin/env
./scripts/daily_morning_run.sh
```

### Terminal 2: Telegram Poller (Required for Approval)
```bash
wsl
cd ~/FinAgent
source $HOME/.local/bin/env
uv run python -m app.workers.telegram_poller
```

---

## What Happens

| Step | Terminal 1 | Terminal 2 |
|------|------------|------------|
| 1 | Starts docker, runs pipeline | Waits for Telegram callbacks |
| 2 | Sends 3 approval messages to Telegram | - |
| 3 | **Exits** (paused at approval_gate) | - |
| 4 | - | You click ✅/❌ in Telegram |
| 5 | - | Poller resumes graph, marks COMPLETED |

---

## Verify After Approval

```bash
docker exec finagent_postgres_vector psql -U finagent -d finagent -c "
SELECT id, manager_id, portfolio_id, status, pipeline_run_id
FROM morning_notes WHERE manager_id = 1;
"
```
Should show `status = completed`.

---

## Single Manager Test
```bash
./scripts/daily_morning_run.sh --manager 1
```

---

## Troubleshooting

| Issue | Fix |
|-------|-----|
| `docker compose` not found | Enable WSL integration in Docker Desktop |
| `uv: command not found` | `source $HOME/.local/bin/env` |
| Services not healthy | `docker compose ps` → wait 30s |
| No Telegram messages | Check poller running in Terminal 2 |
| Approval doesn't resume | Poller must be running when you click |

---

## Key Files

| File | Purpose |
|------|---------|
| `scripts/daily_morning_run.py` | Main pipeline runner |
| `scripts/daily_morning_run.sh` | Wrapper (docker + python) |
| `app/workers/telegram_poller.py` | Handles approval callbacks |
| `.env` | API keys & config |