"""prober.py against the stub device over real HTTP."""

from __future__ import annotations

import base64

import pytest
import requests

import prober


def _auth(headers):
    return base64.b64decode(headers["Authorization"].removeprefix("Basic ")).decode()


@pytest.mark.parametrize(
    ("fn", "path"),
    [
        (prober.get_firmware_version, "/api/v2.0/system/firmware"),
        (prober.get_system_info, "/api/v2.0/system/status"),
        (prober.get_storage_info, "/api/v2.0/system/storages/main/status"),
        (prober.get_recorder_info, "/api/v2.0/recorders/status"),
        (prober.get_channel_info, "/api/channels/status?publishers=true"),
        (prober.get_sources_status, "/api/sources/status?ids=D2P0.hdmi-a,D2P0.sdi"),
        (prober.get_rca_volume_status, "/api/sources/D2P0.analog-a/audiolevels"),
        (prober.get_xlr_volume_status, "/api/sources/D2P0.analog-b/audiolevels"),
    ],
)
def test_endpoint_paths_and_basic_auth(stub_device, fn, path):
    result = fn(stub_device.url, "admin", "s3cret")
    assert result == stub_device.responses[path]
    req_path, headers = stub_device.requests[-1]
    assert req_path == path
    assert _auth(headers) == "admin:s3cret"


def test_finished_events_counts_and_takes_last_start(stub_device):
    assert prober.get_finished_events(stub_device.url, "u", "p") == {
        "number": 2,
        "last_recording": 1700003600,
    }


def test_finished_events_empty(stub_device):
    stub_device.responses["/api/v2.0/schedule/events?status=finished"] = {"result": []}
    assert prober.get_finished_events(stub_device.url, "u", "p") == {
        "number": 0,
        "last_recording": None,
    }


def test_finished_events_null_result(stub_device):
    stub_device.responses["/api/v2.0/schedule/events?status=finished"] = {"result": None}
    assert prober.get_finished_events(stub_device.url, "u", "p")["number"] == 0


def test_scheduled_events_count(stub_device):
    assert prober.get_scheduled_events(stub_device.url, "u", "p") == 3


def test_scheduled_events_null_result(stub_device):
    stub_device.responses["/api/v2.0/schedule/events?status=scheduled"] = {"result": None}
    assert prober.get_scheduled_events(stub_device.url, "u", "p") == 0


@pytest.mark.parametrize("status", [401, 500])
def test_http_error_raises(stub_device, status):
    stub_device.statuses["/api/v2.0/system/status"] = status
    with pytest.raises(requests.exceptions.HTTPError):
        prober.get_system_info(stub_device.url, "u", "p")


def test_connection_error_raises():
    with pytest.raises(requests.exceptions.ConnectionError):
        prober.get_system_info("http://127.0.0.1:1", "u", "p")


def test_shared_session_is_used(stub_device):
    session = prober.new_session()
    try:
        assert session.verify is False
        prober.get_system_info(stub_device.url, "u", "p", session=session)
        prober.get_storage_info(stub_device.url, "u", "p", session=session)
    finally:
        session.close()
    assert len(stub_device.requests) == 2


def test_password_not_logged(stub_device, caplog):
    stub_device.statuses["/api/v2.0/system/status"] = 401
    with pytest.raises(requests.exceptions.HTTPError):
        prober.get_system_info(stub_device.url, "admin", "hunter2-secret")
    assert "hunter2-secret" not in caplog.text


def test_no_credentials_sends_no_auth_header(stub_device):
    # Without OpenBao and URL params both user and password are None; requests would
    # otherwise send "Basic None:None" (and refuse non-str credentials in 3.0).
    prober.get_system_info(stub_device.url, None, None)
    _, headers = stub_device.requests[-1]
    assert "Authorization" not in headers
