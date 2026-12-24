#!/bin/bash
# Start Job Desk at http://127.0.0.1:8765 (only reachable from this Mac).
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "Setting up the Python environment (first run)…"
  python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.txt
fi
PORT="${JOBDESK_PORT:-8765}"
echo "Job Desk: http://127.0.0.1:${PORT}"
# scripts/update.sh sets JOBDESK_NO_BROWSER=1: the user refreshes the tab they already have.
if [ "${JOBDESK_NO_BROWSER:-}" != "1" ]; then
  ( sleep 1.5 && open "http://127.0.0.1:${PORT}" ) >/dev/null 2>&1 &
fi
exec .venv/bin/uvicorn jobdesk.main:app --host 127.0.0.1 --port "${PORT}"
