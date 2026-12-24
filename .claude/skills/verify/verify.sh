#!/usr/bin/env bash
# Run a private copy of the freight app from this checkout, on real data it cannot change.
# Usage: verify.sh up | restart-api RUN | build RUN | errors RUN | down RUN   (see SKILL.md)
set -euo pipefail

APP=freight
LIVE=/home/lbzgiu/quant/freight
BACKEND=backend
PG_DB=market_data
W=$(git -C "$(dirname "$(readlink -f "$0")")" rev-parse --show-toplevel)
PY=${VERIFY_PYTHON:-$LIVE/$BACKEND/.venv/bin/python}

# The live DuckDB files, opened read-only exactly as the live API opens them (the analytics
# file is 2.3 GB: too big to copy). A checkout without backend/data gets them this way too.
prepare() {
    local d=$LIVE/backend/data
    API_ENV=("ANALYTICS_DB=$d/freight_analytics.duckdb" "REGISTRY_DB=$d/vessel_registry.duckdb"
        "MST_DB=$d/mst.duckdb" "PORT_LIST_DB=$d/port_list.duckdb" "GFW_DB=$d/gfw.duckdb"
        "ROUTES_SNAPSHOT=$d/routes.json")
}
describe() { :; }

die() { echo "STOP: $*" >&2; exit 1; }
free_port() { python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])'; }
load() { [ -f "${1:-}/env.sh" ] || die "give the run folder that 'up' printed"; . "$1/env.sh"; }

# Run a command the way the API runs: the home folder is read-only (enforced by the kernel),
# only the run folder can be written, and PostgreSQL refuses writes.
sandboxed() {
    local opts=(--uid="$(id -u)" --gid="$(id -g)" --slice=batch.slice --collect --quiet
        --working-directory="$W/$BACKEND"
        -p ReadOnlyPaths=/home -p "ReadWritePaths=$RUN" -p MemoryMax=2G -p Nice=5)
    local kv
    for kv in "${API_ENV[@]}" "PATH=$PATH" "PYTHONPATH=$W/$BACKEND" PYTHONDONTWRITEBYTECODE=1 \
        "PGOPTIONS=-c default_transaction_read_only=on"; do
        opts+=("--setenv=$kv")
    done
    while [ "$1" != -- ]; do opts+=("$1"); shift; done
    shift
    sudo -n systemd-run "${opts[@]}" -- "$@"
}

wait_for() {
    local i
    for i in $(seq 90); do curl -sf -o /dev/null "$1" && return 0; sleep 1; done
    tail -n 20 "$2" >&2
    die "$1 did not answer within 90 s"
}

# The browser must talk to this run's API: a marked request has to land in its log.
probe() {
    local mark="probe-$RANDOM$RANDOM" i
    curl -s -o /dev/null "http://127.0.0.1:$WEB_PORT/api/$mark" || true
    for i in 1 2 3 4 5; do grep -q "$mark" "$RUN/api.log" && return 0; sleep 1; done
    die "the page's /api does not reach this run's API (see API_PROXY_TARGET in vite.config.ts)"
}

start_web() {
    (cd "$W/frontend" && batch-run --name "$APP-verify-web-$ID" --mem 2G --no-alert \
        --log "$RUN/web.log" -- env "API_PROXY_TARGET=http://127.0.0.1:$API_PORT" \
        ./node_modules/.bin/vite "$@" --host 127.0.0.1 --port "$WEB_PORT" --strictPort) >/dev/null 2>&1
    wait_for "http://127.0.0.1:$WEB_PORT/" "$RUN/web.log"
    probe
}

up() {
    [ -x "$PY" ] || die "no Python at $PY"
    [ -n "${VERIFY_PYTHON:-}" ] || cmp -s "$W/$BACKEND/pyproject.toml" "$LIVE/$BACKEND/pyproject.toml" ||
        die "the Python dependencies changed: build a venv for this checkout and pass VERIFY_PYTHON=<venv>/bin/python"
    RUN=$(mktemp -d "$HOME/.cache/$APP-verify.XXXXXX")
    ID=$(basename "$RUN" | cut -d. -f2 | tr 'A-Z' 'a-z')
    API_PORT=$(free_port); WEB_PORT=$(free_port)
    mkdir -p "$RUN/shots"
    prepare
    # Plain assignments, not `declare -p`: those would stay local to load().
    printf '%s=%q\n' W "$W" RUN "$RUN" ID "$ID" API_PORT "$API_PORT" WEB_PORT "$WEB_PORT" > "$RUN/env.sh"
    echo "RUN=$RUN"
    [ -d "$W/frontend/node_modules" ] || (cd "$W/frontend" && npm ci --no-audit --no-fund --silent)

    sandboxed --wait --pipe -- "$PY" - "$LIVE/$BACKEND/.verify-write-test" "$W/$BACKEND" "$PG_DB" <<'PYEOF' ||
import sys
import app
import psycopg2
live, src, pg = sys.argv[1:]
assert app.__file__.startswith(src + "/"), f"would run {app.__file__}, not {src}"
try:
    open(live, "w").close()
except OSError:
    pass
else:
    sys.exit(f"the live folder is writable ({live})")
try:
    psycopg2.connect(dbname=pg).cursor().execute("create table verify_write_test (i int)")
except psycopg2.errors.ReadOnlySqlTransaction:
    print("OK: this checkout's code; live files and PostgreSQL refuse writes")
else:
    sys.exit("PostgreSQL accepts writes")
PYEOF
        die "safety check failed, nothing was started"

    sandboxed --unit="batch-$APP-verify-api-$ID" -p "StandardOutput=append:$RUN/api.log" \
        -p "StandardError=append:$RUN/api.log" -- \
        "$PY" -m uvicorn app.main:app --host 127.0.0.1 --port "$API_PORT"
    wait_for "http://127.0.0.1:$API_PORT/api/health" "$RUN/api.log"
    start_web
    echo "OK: open http://127.0.0.1:$WEB_PORT/ (its /api goes to :$API_PORT)"
    describe
}

restart_api() {
    load "$1"
    sudo -n systemctl restart "batch-$APP-verify-api-$ID"
    wait_for "http://127.0.0.1:$API_PORT/api/health" "$RUN/api.log"
    echo "OK: the API runs the current code"
}

# Serve the production build instead of the dev server, on the same port. Never touches dist/.
build() {
    load "$1"
    cd "$W/frontend"
    npx tsc -b
    npx vite build --outDir "$RUN/dist" --emptyOutDir
    sudo -n systemctl stop "batch-$APP-verify-web-$ID"
    start_web preview --outDir "$RUN/dist"
    echo "OK: http://127.0.0.1:$WEB_PORT/ now serves the production build"
}

log_errors() {
    load "$1"
    if grep -nE '" 5[0-9]{2}( |$)|^Traceback|^ERROR' "$RUN/api.log"; then
        die "errors in $RUN/api.log"
    fi
    echo "OK: no 5xx and no traceback in the API log"
}

down() {
    load "$1"
    sudo -n systemctl stop "batch-$APP-verify-web-$ID" "batch-$APP-verify-api-$ID" 2>/dev/null || true
    [ -z "$(systemctl list-units "batch-$APP-verify-*-$ID*" --no-legend)" ] || die "a unit is still running"
    echo "OK: stopped. Screenshots stay in $RUN/shots until you delete $RUN"
}

case "${1:-}" in
    up) up ;;
    restart-api) restart_api "${2:-}" ;;
    build) build "${2:-}" ;;
    errors) log_errors "${2:-}" ;;
    down) down "${2:-}" ;;
    *) echo "usage: $0 up | restart-api RUN | build RUN | errors RUN | down RUN" >&2; exit 2 ;;
esac
