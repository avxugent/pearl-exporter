"""HTTP endpoints through Sanic's test client; device and OpenBao are stubbed."""

from __future__ import annotations

import base64
import logging

import pytest

import bao
import pearl_exporter

app = pearl_exporter.app


def _get(path):
    _, resp = app.test_client.get(path)
    return resp


def _auth(headers):
    return base64.b64decode(headers["Authorization"].removeprefix("Basic ")).decode()


@pytest.fixture
def no_bao(monkeypatch):
    monkeypatch.setattr(bao, "get_credentials", lambda hostname: None)


def test_index():
    resp = _get("/")
    assert resp.status == 200
    assert "Pearl Exporter" in resp.text


def test_metrics_endpoint():
    resp = _get("/metrics")
    assert resp.status == 200
    assert resp.headers["content-type"].startswith("text/plain")


def test_probe_without_target_is_400():
    resp = _get("/probe")
    assert resp.status == 400


def test_probe_with_openbao_credentials(stub_device, monkeypatch):
    seen = []

    def fake_lookup(hostname):
        seen.append(hostname)
        return ("bao-user", "bao-pass")

    monkeypatch.setattr(bao, "get_credentials", fake_lookup)
    # URL params must be ignored when OpenBao answers.
    resp = _get(f"/probe?target={stub_device.url}&user=url-user&password=url-pass")

    assert resp.status == 200
    assert "probe_success 1.0" in resp.text
    assert "pearl_cpu_temp 55.5" in resp.text
    assert seen == ["127.0.0.1"]
    assert {_auth(h) for _, h in stub_device.requests} == {"bao-user:bao-pass"}


def test_probe_falls_back_to_url_params(stub_device, no_bao):
    resp = _get(f"/probe?target={stub_device.url}&user=url-user&password=url-pass")
    assert resp.status == 200
    assert "probe_success 1.0" in resp.text
    assert {_auth(h) for _, h in stub_device.requests} == {"url-user:url-pass"}


@pytest.mark.parametrize(
    ("target", "hostname"),
    [
        ("http://pearl.local", "pearl.local"),
        ("https://pearl.local:8443/", "pearl.local"),
        ("pearl.local", "pearl.local"),
        ("pearl.local:8080", "pearl.local"),
        ("http://user:pw@Pearl.Local", "pearl.local"),
    ],
)
def test_hostname_parsed_for_openbao_lookup(monkeypatch, target, hostname):
    seen = []
    monkeypatch.setattr(bao, "get_credentials", lambda h: seen.append(h))
    monkeypatch.setattr(
        pearl_exporter, "run_probe", lambda *a: pearl_exporter.CollectorRegistry()
    )
    assert _get(f"/probe?target={target}").status == 200
    assert seen == [hostname]


def test_unreachable_target_still_returns_200_with_failure(no_bao):
    resp = _get("/probe?target=http://127.0.0.1:1")
    assert resp.status == 200
    assert "probe_success 0.0" in resp.text


# The test client itself logs each request URL (sanic.root, httpx), so only look at the
# exporter's own loggers plus Sanic's access log. scripts/smoke-test.sh checks the real
# process output end to end.
OWN_LOGGERS = {"pearl_exporter", "prober", "bao", "sanic.access"}


def _own_log(caplog):
    return "\n".join(r.getMessage() for r in caplog.records if r.name in OWN_LOGGERS)


def test_credentials_never_logged(stub_device, monkeypatch, caplog):
    monkeypatch.setattr(bao, "get_credentials", lambda h: ("bao-user", "bao-s3cret"))
    with caplog.at_level(logging.DEBUG):
        _get(f"/probe?target={stub_device.url}")
    assert "openbao" in _own_log(caplog)
    assert "bao-s3cret" not in _own_log(caplog)


def test_url_param_source_logged_without_password(stub_device, no_bao, caplog):
    with caplog.at_level(logging.DEBUG):
        _get(f"/probe?target={stub_device.url}&user=u&password=url-s3cret")
    assert "url-param" in _own_log(caplog)
    assert "url-s3cret" not in _own_log(caplog)
