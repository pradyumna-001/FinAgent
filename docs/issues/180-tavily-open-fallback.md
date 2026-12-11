# Tavily-open as Fallback Search Service

## Status

Closed — PR #182 merged

## Problem

The company agent (`app/agents/company.py`) relies exclusively on `TavilyService` (`app/services/tavily.py`) for company news. When Tavily returns HTTP **432 (Plan Limit Exceeded)**, the search fails completely, causing total failure to collect news for all tickers. Tavily 432 is a billing/plan quota limit — retrying won't clear it.

## Solution

Added **tavily-open** (TrailSearch) as a fallback search service:

1. **Infrastructure**: `tavily-open` service in `docker-compose.yml` (locally built image) + `searxng` service as the search backend
2. **Service class**: `app/services/tavily_open.py` — `TavilyOpenService` with same interface as `TavilyService`
3. **Fallback logic**: `TavilyService.search()` catches 4xx/5xx HTTP errors and connection failures, retries via tavily-open, logs which service was used
4. **Configuration**: `TAVILY_OPEN_URL` and `TAVILY_OPEN_ENABLED` settings
5. **Related fixes**: Removed `parse_mode="Markdown"` from send_full_note (Telegram BadRequest), rewired pipeline to send full note before approval gate, added `if __name__ == "__main__"` to telegram_poller

## Acceptance Criteria

- [x] Pipeline continues when Tavily returns 432 (falls back to tavily-open)
- [x] Brazilian financial domains return usable results through tavily-open (limited by SearXNG index coverage)
- [x] Company agent logs which search service was used
- [x] Both services failing still returns empty articles + DataFlag (no crash)
- [x] docker-compose brings up tavily-open with `docker compose up -d`

## Time Spent

time:5h

## Related

- PR #182: feat: add tavily-open fallback search service
- Issue #183: tavily-open data quality: local SearXNG returns static/placeholder Brazilian financial data (follow-up)
- Issue #164: Send full morning note to Telegram after approval (preceding issue)