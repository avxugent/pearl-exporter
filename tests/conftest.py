"""Shared fixtures: a stub Pearl device serving canned API responses over real HTTP.

The payloads are shaped from what prober.py / pearl_exporter.run_probe parse, **not**
captured from a physical Pearl Mini. If the device API drifts, these will not notice.
"""

from __future__ import annotations

import copy
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

# The exporter is a set of flat modules at the repo root, not a package.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Keyed by request path *including* the query string, exactly as prober.py builds it.
SAMPLE_RESPONSES = {
    "/api/v2.0/system/firmware": {
        "status": "ok",
        "result": {
            "version": "4.24.3",
            "revision": "abc123",
            "product_id": 87,
            "product_name": "Pearl Mini",
        },
    },
    "/api/v2.0/system/status": {
        "status": "ok",
        "result": {"uptime": 3600, "cpuload": 42, "cpuload_high": True, "cputemp": 55.5},
    },
    "/api/v2.0/system/storages/main/status": {
        "status": "ok",
        "result": {"total": 1000, "free": 400},
    },
    "/api/v2.0/recorders/status": {
        "status": "ok",
        "result": [
            {"id": "1", "status": {"state": "started"}},
            {"id": "m1", "status": {"state": "stopped"}},
        ],
    },
    "/api/channels/status?publishers=true": {
        "status": "ok",
        "result": [
            {
                "id": "1",
                "status": {"state": "started", "nosignal": 0, "bitrate": 8000, "duration": 120},
            },
        ],
    },
    "/api/sources/status?ids=D2P0.hdmi-a,D2P0.sdi": {
        "status": "ok",
        "result": [
            {
                "id": "D2P0.hdmi-a",
                "status": {"video": {"resolution": "1920x1080", "actual_fps": 30}},
            },
            {"id": "D2P0.sdi", "status": {"video": {"resolution": "1280x720", "actual_fps": 25}}},
        ],
    },
    "/api/sources/D2P0.analog-a/audiolevels": {
        "status": "ok",
        "result": {"peak": [-12.0, -13.0], "rms": [-20.0, -21.0]},
    },
    "/api/sources/D2P0.analog-b/audiolevels": {
        "status": "ok",
        "result": {"peak": [-6.0, -7.0], "rms": [-16.0, -17.0]},
    },
    "/api/v2.0/schedule/events?status=finished": {
        "status": "ok",
        "result": [{"start": 1700000000}, {"start": 1700003600}],
    },
    "/api/v2.0/schedule/events?status=scheduled": {
        "status": "ok",
        "result": [{"start": 1800000000}, {"start": 1800003600}, {"start": 1800007200}],
    },
}


class StubDevice:
    """Programmable stub: edit .responses / .statuses, inspect .requests."""

    def __init__(self) -> None:
        self.responses: dict[str, object] = copy.deepcopy(SAMPLE_RESPONSES)
        self.statuses: dict[str, int] = {}  # path -> HTTP status override
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.port = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


@pytest.fixture
def stub_device():
    dev = StubDevice()
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            with lock:
                dev.requests.append((self.path, dict(self.headers)))
            if self.path in dev.responses:
                status = dev.statuses.get(self.path, 200)
                payload = json.dumps(dev.responses[self.path]).encode()
            else:
                status, payload = 404, b'{"status": "error"}'
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    dev.port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield dev
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
