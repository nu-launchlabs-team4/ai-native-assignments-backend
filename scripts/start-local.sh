#!/usr/bin/env bash
# Start the backend (http://localhost:8010) and the frontend (http://localhost:3010) on this
# laptop without Docker, for local testing and the showcase. Ctrl+C stops both.
#
#   scripts/start-local.sh          the frontend in dev mode
#   scripts/start-local.sh --prod   the frontend built and served: steadier for a demo
#
# Expects the frontend repo next to this one (or FRONTEND_DIR=...). The frontend's .env.local
# must point NEXT_PUBLIC_API_URL at this backend. Never prints .env.
set -euo pipefail

BACKEND_DIR="$(cd "$(dirname "$0")/.." && pwd)"
FRONTEND_DIR="${FRONTEND_DIR:-$BACKEND_DIR/../ai-native-assignments-frontend}"
API_PORT="${API_PORT:-8010}"
WEB_PORT="${WEB_PORT:-3010}"
LOG_DIR="$BACKEND_DIR/local-logs"
PROD=false
[[ "${1:-}" == "--prod" ]] && PROD=true

say() { printf '%s\n' "$*"; }
fail() { printf 'Not started: %s\n' "$*" >&2; exit 1; }
has_setting() { grep -qE "^$1=." "$BACKEND_DIR/.env"; }

# What's needed, checked before anything starts.
[[ -f "$BACKEND_DIR/.env" ]] || fail "no .env in the backend. Copy .env.example to .env and fill it in."
[[ -d "$FRONTEND_DIR" ]] || fail "no frontend at $FRONTEND_DIR. Clone it there, or set FRONTEND_DIR."
[[ -f "$FRONTEND_DIR/.env.local" ]] || fail "no .env.local in the frontend. Copy its .env.example to .env.local."
command -v npm >/dev/null || fail "npm isn't installed. Install Node.js 24 first."
PYTHON="$(command -v python3.12 || true)"
[[ -x "$BACKEND_DIR/.venv/bin/python" || -n "$PYTHON" ]] || fail "Python 3.12 isn't installed."
for port in $API_PORT $WEB_PORT; do
  if lsof -iTCP:"$port" -sTCP:LISTEN -n -P >/dev/null 2>&1; then
    fail "port $port is busy. Stop whatever runs there (another copy of this script?) and try again."
  fi
done

# The backend's Python packages, in the repo's own .venv.
cd "$BACKEND_DIR"
[[ -x .venv/bin/python ]] || "$PYTHON" -m venv .venv
say "Checking the backend's packages…"
.venv/bin/pip install -q --disable-pip-version-check -r requirements.txt

# The database must already have every migration; this script never changes it.
current="$(.venv/bin/alembic current 2>/dev/null | grep -oE '^[0-9]+' | head -1 || true)"
head="$(.venv/bin/alembic heads 2>/dev/null | grep -oE '^[0-9]+' | head -1 || true)"
if [[ -z "$current" || "$current" != "$head" ]]; then
  fail "the database is on migration '${current:-unknown}', the code needs '$head'. Ask the team lead to run: .venv/bin/alembic upgrade head"
fi

# Keep uploaded files on this laptop unless .env says otherwise (no Supabase buckets needed).
if ! has_setting STORAGE_BACKEND; then
  export STORAGE_BACKEND=local
fi
has_setting E2B_API_KEY || say "Note: no E2B_API_KEY, so Run tests will say it isn't set up."
has_setting AI_PROVIDER || say "Note: the AI uses your Claude Code login (replies take 20 to 60 seconds). For a demo, set AI_PROVIDER=anthropic and ANTHROPIC_API_KEY."

# The frontend's packages.
cd "$FRONTEND_DIR"
say "Checking the frontend's packages…"
npm install --no-audit --no-fund >/dev/null 2>&1 || fail "npm install failed in $FRONTEND_DIR."
if $PROD; then
  say "Building the frontend…"
  npm run -s build >"$BACKEND_DIR/local-logs-build.txt" 2>&1 || fail "the frontend didn't build. See local-logs-build.txt."
  rm -f "$BACKEND_DIR/local-logs-build.txt"
fi

# Start both; Ctrl+C (or any failure) stops both.
mkdir -p "$LOG_DIR"
trap 'say ""; say "Stopping…"; kill 0' EXIT INT TERM

cd "$BACKEND_DIR"
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "$API_PORT" >"$LOG_DIR/backend.log" 2>&1 &
cd "$FRONTEND_DIR"
if $PROD; then
  npx next start -p "$WEB_PORT" >"$LOG_DIR/frontend.log" 2>&1 &
else
  npx next dev -p "$WEB_PORT" >"$LOG_DIR/frontend.log" 2>&1 &
fi

wait_for() {
  local name="$1" url="$2" log="$3"
  for _ in $(seq 1 90); do
    curl -fs -o /dev/null "$url" && return 0
    sleep 1
  done
  fail "the $name didn't start. The end of its log ($log):
$(tail -15 "$log")"
}
wait_for backend "http://127.0.0.1:$API_PORT/health" "$LOG_DIR/backend.log"
wait_for frontend "http://localhost:$WEB_PORT/" "$LOG_DIR/frontend.log"

say ""
say "Running:"
say "  App:  http://localhost:$WEB_PORT"
say "  API:  http://localhost:$API_PORT  (health: /health)"
say "  Logs: $LOG_DIR"
say "Press Ctrl+C to stop both."
wait
