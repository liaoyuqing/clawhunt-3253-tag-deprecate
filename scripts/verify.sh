#!/usr/bin/env bash
# One-command reproduction: offline API tests, then real PostgreSQL 16 via Compose.
set -euo pipefail
cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-python}"

echo "[1/4] offline tests (no database)"
$PYTHON -m pytest -q -m offline
echo "[1/4] OK"

echo "[2/4] docker compose up (postgres:16)"
docker compose up -d --wait
cleanup() {
  docker compose down -v >/dev/null 2>&1 || true
}
trap cleanup EXIT
export PGHOST=127.0.0.1 PGPORT=5432 PGUSER=postgres PGPASSWORD=postgres PGDATABASE=postgres
echo "[2/4] OK"

echo "[3/4] alembic upgrade head"
$PYTHON -m alembic upgrade head
echo "[3/4] OK"

echo "[4/4] PostgreSQL tests + coverage"
$PYTHON -m pytest -q --cov=app --cov-report=term-missing
echo "[4/4] OK"
echo "VERIFY_ALL_OK"
