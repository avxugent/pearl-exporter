#!/usr/bin/env bash
# Smoke test: start the real exporter process (sanic CLI, multiple workers, as in the
# Docker image) against a stub Pearl device and check the endpoints, that credentials
# never reach the log, and clean shutdown. Needs only the deps from requirements.txt --
# no real device and no OpenBao.
#
#   scripts/smoke-test.sh            # uses `python` on PATH
#   PYTHON=.venv/bin/python scripts/smoke-test.sh
set -u

PYTHON="${PYTHON:-python}"
PORT="${PORT:-18000}"
STUB_PORT="${STUB_PORT:-18001}"
BASE="http://127.0.0.1:${PORT}"
cd "$(dirname "$0")/.."
LOG_DIR="$(mktemp -d)"
trap 'kill "${pid:-}" "${stub:-}" 2>/dev/null; rm -rf "$LOG_DIR"' EXIT

fail=0
check() { # check <description> <expected-http-code> <curl args...>
    local desc="$1" want="$2"
    shift 2
    local got
    got=$(curl -s -m 20 -o /dev/null -w '%{http_code}' "$@")
    if [ "$got" = "$want" ]; then
        echo "ok   $desc ($got)"
    else
        echo "FAIL $desc: expected $want, got $got"
        fail=1
    fi
}
contains() { # contains <description> <needle> <url>
    if curl -s -m 20 "$3" | grep -qF -- "$2"; then
        echo "ok   $1"
    else
        echo "FAIL $1: '$2' not found in $3"
        fail=1
    fi
}

# Stub device: a minimal answer for every Pearl API path the exporter calls.
"$PYTHON" - "$STUB_PORT" >"$LOG_DIR/stub.log" 2>&1 <<'PY' &
import json, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
R = {
    "/api/v2.0/system/firmware": {"version": "4.24.3", "revision": "r", "product_id": 87,
                                  "product_name": "Pearl Mini"},
    "/api/v2.0/system/status": {"uptime": 60, "cpuload": 10, "cpuload_high": False,
                                "cputemp": 48},
    "/api/v2.0/system/storages/main/status": {"total": 100, "free": 50},
    "/api/v2.0/recorders/status": [{"id": "1", "status": {"state": "started"}}],
    "/api/channels/status?publishers=true": [{"id": "1", "status": {"state": "started"}}],
    "/api/sources/status?ids=D2P0.hdmi-a,D2P0.sdi": [],
    "/api/sources/D2P0.analog-a/audiolevels": {"peak": [-1, -2], "rms": [-3, -4]},
    "/api/sources/D2P0.analog-b/audiolevels": {"peak": [-1, -2], "rms": [-3, -4]},
    "/api/v2.0/schedule/events?status=finished": [{"start": 1700000000}],
    "/api/v2.0/schedule/events?status=scheduled": [],
}
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        ok = self.path in R
        body = json.dumps({"status": "ok", "result": R[self.path]} if ok else {}).encode()
        self.send_response(200 if ok else 404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a): pass
ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
PY
stub=$!

# No BAO_ADDR/VAULT_ADDR: the OpenBao lookup is skipped and URL params are used.
env -u BAO_ADDR -u VAULT_ADDR -u BAO_TOKEN -u VAULT_TOKEN \
    "$PYTHON" -m sanic pearl_exporter:app --host 127.0.0.1 --port "$PORT" --workers=2 \
    >"$LOG_DIR/exporter.log" 2>&1 &
pid=$!

for _ in $(seq 1 60); do
    curl -s -m 1 -o /dev/null "$BASE/" && break
    sleep 0.5
done

SECRET="smoke-s3cret-$$"
PROBE="$BASE/probe?target=http://127.0.0.1:${STUB_PORT}&user=admin&password=${SECRET}"
check    "index page"                 200 "$BASE/"
check    "self-metrics"               200 "$BASE/metrics"
check    "unknown path"               404 "$BASE/nope"
check    "probe without target"       400 "$BASE/probe"
check    "probe against stub device"  200 "$PROBE"
contains "probe_success is 1"         'probe_success 1.0' "$PROBE"
contains "system info exported"       'pearl_system_info{' "$PROBE"
contains "finished events exported"   'pearl_finished_events 1.0' "$PROBE"
contains "dead device reports 0"      'probe_success 0.0' "$BASE/probe?target=http://127.0.0.1:1"

if grep -qF -- "$SECRET" "$LOG_DIR/exporter.log"; then
    echo "FAIL password from the probe URL appears in the exporter log"
    fail=1
else
    echo "ok   password never logged"
fi
if grep -qF "credential source: url-param" "$LOG_DIR/exporter.log"; then
    echo "ok   credential source logged"
else
    echo "FAIL credential source not logged"
    fail=1
fi

# SIGTERM must stop the server (manager and workers) promptly.
kill -TERM "$pid"
for _ in $(seq 1 20); do
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.5
done
if kill -0 "$pid" 2>/dev/null; then
    echo "FAIL SIGTERM: server still running after 10s"
    kill -9 "$pid"
    fail=1
else
    echo "ok   SIGTERM shuts down cleanly"
fi

[ "$fail" = 0 ] || { echo "--- exporter log"; cat "$LOG_DIR/exporter.log"; }
exit "$fail"
