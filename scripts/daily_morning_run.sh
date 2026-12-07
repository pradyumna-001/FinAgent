#!/usr/bin/env bash
# Daily morning run wrapper for WSL2
# Usage: ./scripts/daily_morning_run.sh [--manager 1]

set -Eeuo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

if docker compose version >/dev/null 2>&1; then
    compose() {
        docker compose "$@"
    }
elif command -v docker-compose >/dev/null 2>&1; then
    compose() {
        docker-compose "$@"
    }
else
    echo "Error: Docker Compose is required (docker compose or docker-compose)." >&2
    exit 127
fi

if ! command -v uv >/dev/null 2>&1; then
    echo "Error: uv is required." >&2
    exit 127
fi

echo "Starting Docker infrastructure..."
compose up -d

echo "Waiting for required services to be healthy..."
required_services=(postgres_vector redis)
max_attempts=30

for ((attempt = 1; attempt <= max_attempts; attempt++)); do
    all_healthy=true

    for service in "${required_services[@]}"; do
        container_name="finagent_${service}"
        status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "${container_name}" 2>/dev/null || true)"

        if [[ "${status}" != "healthy" ]]; then
            all_healthy=false
            break
        fi
    done

    if [[ "${all_healthy}" == true ]]; then
        echo "Required services healthy"
        break
    fi

    if ((attempt == max_attempts)); then
        echo "Error: postgres_vector or redis did not become healthy within 60 seconds." >&2
        compose ps
        exit 1
    fi

    sleep 2
done

echo "Running daily morning pipeline..."
exec uv run python scripts/daily_morning_run.py "$@"