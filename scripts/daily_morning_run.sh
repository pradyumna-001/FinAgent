#!/usr/bin/env bash
# Daily morning run wrapper for WSL2
# Usage: ./scripts/daily_morning_run.sh [--manager 1]

set -e

cd "$(dirname "$0")/.."  # Go to repo root

echo "🔧 Starting Docker infrastructure..."
docker-compose up -d

echo "⏳ Waiting for services to be healthy..."
for i in {1..30}; do
    if docker-compose ps | grep -q "healthy"; then
        echo "✅ Services healthy"
        break
    fi
    sleep 2
done

echo "🚀 Running daily morning pipeline..."
uv run python scripts/daily_morning_run.py "$@"