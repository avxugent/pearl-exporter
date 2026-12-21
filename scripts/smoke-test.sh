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
trap 'kill "${pid:-}" "${stub:-}" "${pid2:-}" "${pid3:-}" 2>/dev/null; rm -rf "$LOG_DIR"' EXIT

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

wait_up() { # wait_up <port>
    for _ in $(seq 1 60); do
        curl -s -m 1 -o /dev/null "http://127.0.0.1:$1/healthz" && return
        sleep 0.5
    done
}

# No BAO_ADDR/VAULT_ADDR: the OpenBao lookup is skipped and URL params are used.
# No PEARL_* access settings: everything open (the stub lives on 127.0.0.1).
env -u BAO_ADDR -u VAULT_ADDR -u BAO_TOKEN -u VAULT_TOKEN \
    -u PEARL_AUTH_USERNAME -u PEARL_AUTH_PASSWORD -u PEARL_ALLOWED_CLIENTS \
    -u PEARL_ALLOWED_HOSTS -u PEARL_ALLOWED_PORTS \
    "$PYTHON" -m sanic pearl_exporter:app --host 127.0.0.1 --port "$PORT" --workers=2 \
    >"$LOG_DIR/exporter.log" 2>&1 &
pid=$!

wait_up "$PORT"

SECRET="smoke-s3cret-$$"
PROBE="$BASE/probe?target=http://127.0.0.1:${STUB_PORT}&user=admin&password=${SECRET}"
check    "healthz"                    200 "$BASE/healthz"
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

if grep -q "HTTP auth NOT configured" "$LOG_DIR/exporter.log"; then
    echo "ok   open-config warning logged"
else
    echo "FAIL no startup warning for the open config"
    fail=1
fi

# Access control (RECORD-1543): instance 2 only admits a foreign client IP; instance 3
# requires Basic auth and only probes rec*.ugent.be hosts (the image default pattern).
PORT2=$((PORT + 2))
PORT3=$((PORT + 3))
env -u BAO_ADDR -u VAULT_ADDR PEARL_ALLOWED_CLIENTS=203.0.113.0/24 \
    "$PYTHON" -m sanic pearl_exporter:app --host 127.0.0.1 --port "$PORT2" --single-process \
    >"$LOG_DIR/exporter2.log" 2>&1 &
pid2=$!
env -u BAO_ADDR -u VAULT_ADDR PEARL_AUTH_USERNAME=prom PEARL_AUTH_PASSWORD=smoke-pw \
    PEARL_ALLOWED_HOSTS='rec(test)?\d+\.(private\.)?ugent\.be' \
    "$PYTHON" -m sanic pearl_exporter:app --host 127.0.0.1 --port "$PORT3" --single-process \
    >"$LOG_DIR/exporter3.log" 2>&1 &
pid3=$!
wait_up "$PORT2"
wait_up "$PORT3"
B2="http://127.0.0.1:${PORT2}"
B3="http://127.0.0.1:${PORT3}"
check "client outside allowlist"         403 "$B2/metrics"
check "probe from disallowed client"     403 "$B2/probe?target=http://rec0409001.ugent.be"
check "healthz open to any client"       200 "$B2/healthz"
check "probe without credentials"        401 "$B3/probe?target=http://rec0409001.ugent.be"
check "probe with wrong credentials"     401 -u prom:wrong "$B3/"
check "index with credentials"           200 -u prom:smoke-pw "$B3/"
check "healthz open without credentials" 200 "$B3/healthz"
check "target outside allowed hosts"     403 -u prom:smoke-pw "$B3/probe?target=http://evil.example.com"
check "lookalike target"                 403 -u prom:smoke-pw "$B3/probe?target=http://rec1.ugent.be.evil.com"
check "target port outside 80/443"       403 -u prom:smoke-pw "$B3/probe?target=http://rec1.ugent.be:22"
check "target with userinfo"             400 -u prom:smoke-pw "$B3/probe?target=http://x@rec1.ugent.be"
kill -TERM "$pid2" "$pid3" 2>/dev/null
wait "$pid2" "$pid3" 2>/dev/null

# Half-configured auth must refuse to start. (The sanic CLI exits 0 even when loading
# the app fails, so check that it stopped without serving and logged the error.)
PORT4=$((PORT + 4))
env PEARL_AUTH_USERNAME=prom timeout 20 "$PYTHON" -m sanic pearl_exporter:app \
    --host 127.0.0.1 --port "$PORT4" --single-process >"$LOG_DIR/exporter4.log" 2>&1
rc=$?
if [ "$rc" = 124 ] || curl -s -m 1 -o /dev/null "http://127.0.0.1:${PORT4}/healthz"; then
    echo "FAIL half-configured auth: exporter kept running"
    fail=1
elif grep -q "must be set together" "$LOG_DIR/exporter4.log"; then
    echo "ok   half-configured auth refuses to start"
else
    echo "FAIL half-configured auth: stopped without the expected error"
    cat "$LOG_DIR/exporter4.log"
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
