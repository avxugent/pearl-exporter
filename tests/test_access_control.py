"""access.py and its wiring into the Sanic app (RECORD-1543)."""

from __future__ import annotations

import base64
import logging

import pytest

import access
import bao
import pearl_exporter

app = pearl_exporter.app

# What the Docker image ships as PEARL_ALLOWED_HOSTS (keep in sync with the Dockerfile).
SHIPPED_HOSTS = r"rec(test)?\d+\.(private\.)?ugent\.be"


def _basic(user, password):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


# ── load() ───────────────────────────────────────────────────────────────────


def test_defaults_are_open():
    cfg = access.load({})
    assert cfg.auth_header is None
    assert cfg.allowed_clients == ()
    assert cfg.allowed_hosts == ()
    assert cfg.allowed_ports == (80, 443)


def test_full_config():
    cfg = access.load(
        {
            "PEARL_AUTH_USERNAME": "prom",
            "PEARL_AUTH_PASSWORD": "pw",
            "PEARL_ALLOWED_CLIENTS": " 10.0.0.1 , 10.1.0.0/24,2001:db8::/32 ",
            "PEARL_ALLOWED_HOSTS": r"rec\d+\.ugent\.be, pearl\.local",
            "PEARL_ALLOWED_PORTS": "443",
        }
    )
    assert cfg.auth_header == _basic("prom", "pw").encode()
    assert [str(n) for n in cfg.allowed_clients] == ["10.0.0.1/32", "10.1.0.0/24", "2001:db8::/32"]
    assert [p.pattern for p in cfg.allowed_hosts] == [r"rec\d+\.ugent\.be", r"pearl\.local"]
    assert cfg.allowed_ports == (443,)


@pytest.mark.parametrize(
    "env",
    [
        {"PEARL_AUTH_USERNAME": "only-user"},
        {"PEARL_AUTH_PASSWORD": "only-password"},
        {"PEARL_ALLOWED_CLIENTS": "10.0.0.300"},
        {"PEARL_ALLOWED_HOSTS": "rec(unclosed"},
        {"PEARL_ALLOWED_PORTS": "http"},
    ],
)
def test_bad_values_fail_at_startup(env):
    with pytest.raises(ValueError):
        access.load(env)


# ── client_allowed() / authorized() ──────────────────────────────────────────


@pytest.mark.parametrize(
    ("ip", "allowed"),
    [
        ("10.0.0.1", True),
        ("10.1.0.77", True),
        ("::ffff:10.0.0.1", True),  # dual-stack socket view of an IPv4 client
        ("2001:db8::5", True),
        ("[2001:db8::5]", True),
        ("10.0.0.2", False),
        ("192.0.2.1", False),
        ("not-an-ip", False),
        ("", False),
    ],
)
def test_client_allowed(ip, allowed):
    cfg = access.load({"PEARL_ALLOWED_CLIENTS": "10.0.0.1,10.1.0.0/24,2001:db8::/32"})
    assert access.client_allowed(cfg, ip) is allowed


def test_client_allowed_when_unset():
    assert access.client_allowed(access.load({}), "203.0.113.9")


def test_authorized():
    cfg = access.load({"PEARL_AUTH_USERNAME": "prom", "PEARL_AUTH_PASSWORD": "pw"})
    assert access.authorized(cfg, _basic("prom", "pw"))
    assert not access.authorized(cfg, _basic("prom", "wrong"))
    assert not access.authorized(cfg, None)
    assert not access.authorized(cfg, "Bearer x")
    assert access.authorized(access.load({}), None)


# ── parse_target() / target_allowed() ────────────────────────────────────────


@pytest.mark.parametrize(
    ("target", "url", "hostname", "port"),
    [
        ("http://pearl.local", "http://pearl.local", "pearl.local", 80),
        ("https://pearl.local", "https://pearl.local", "pearl.local", 443),
        ("HTTPS://Pearl.Local:8443/", "https://pearl.local:8443", "pearl.local", 8443),
        ("pearl.local", "http://pearl.local", "pearl.local", 80),
        ("10.0.0.5:8080", "http://10.0.0.5:8080", "10.0.0.5", 8080),
        ("http://[2001:db8::1]:8080", "http://[2001:db8::1]:8080", "2001:db8::1", 8080),
    ],
)
def test_parse_target(target, url, hostname, port):
    assert access.parse_target(target) == access.Target(url, hostname, port)


@pytest.mark.parametrize(
    "target",
    [
        "ftp://pearl.local",
        "file:///etc/passwd",
        "http://user:pw@pearl.local",
        "http://evil.com@rec0409001.ugent.be",
        "http://rec0409001.ugent.be#@evil.com",
        "http://rec0409001.ugent.be?x=1",
        "http://rec0409001.ugent.be/api",
        "http://rec0409001.ugent.be\\@evil.com",
        "http://rec0409001.ugent.be :80",
        "http://",
        "http://pearl.local:99999",
        "http://pearl.local:abc",
    ],
)
def test_parse_target_rejects(target):
    with pytest.raises(ValueError):
        access.parse_target(target)


@pytest.mark.parametrize(
    "host",
    [
        "rec0409001.ugent.be",
        "rec6033002.private.ugent.be",
        "rec151003.private.ugent.be",  # 6 digits
        "rec060213.ugent.be",
        "rectest001.ugent.be",  # AVx Lab
    ],
)
def test_shipped_pattern_matches_sam_hostnames(host):
    cfg = access.load({"PEARL_ALLOWED_HOSTS": SHIPPED_HOSTS})
    assert access.target_allowed(cfg, access.parse_target(f"http://{host}"))
    assert access.target_allowed(cfg, access.parse_target(f"https://{host}"))


@pytest.mark.parametrize(
    "target",
    [
        "http://evil.example.com",
        "http://rec0409001.ugent.be.evil.com",  # lookalike suffix
        "http://xrec0409001.ugent.be",  # lookalike prefix
        "http://rec.ugent.be",
        "http://proj0503001.ugent.be",
        "http://rec0409001.ugent.be:22",  # port outside 80/443
        "http://10.0.0.5",
    ],
)
def test_shipped_pattern_rejects(target):
    cfg = access.load({"PEARL_ALLOWED_HOSTS": SHIPPED_HOSTS})
    assert not access.target_allowed(cfg, access.parse_target(target))


def test_target_allowed_when_unset():
    assert access.target_allowed(access.load({}), access.parse_target("http://anything:22"))


# ── HTTP wiring ──────────────────────────────────────────────────────────────


@pytest.fixture
def configure(monkeypatch):
    def _configure(**env):
        monkeypatch.setattr(pearl_exporter, "ACCESS", access.load(env))

    return _configure


@pytest.fixture
def bao_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(bao, "get_credentials", lambda h: calls.append(h))
    return calls


def _get(path, headers=None):
    _, resp = app.test_client.get(path, headers=headers or {})
    return resp


@pytest.mark.parametrize("path", ["/", "/metrics", "/probe?target=http://127.0.0.1:1"])
def test_client_outside_allowlist_gets_403(configure, path):
    configure(PEARL_ALLOWED_CLIENTS="203.0.113.0/24")  # test client connects from 127.0.0.1
    assert _get(path).status == 403


def test_client_inside_allowlist(configure, bao_calls):
    configure(PEARL_ALLOWED_CLIENTS="127.0.0.1")
    assert _get("/").status == 200


def test_forwarded_header_is_not_trusted(configure):
    configure(PEARL_ALLOWED_CLIENTS="203.0.113.7")
    assert _get("/", headers={"X-Forwarded-For": "203.0.113.7"}).status == 403


@pytest.mark.parametrize("path", ["/", "/metrics", "/probe?target=http://127.0.0.1:1"])
def test_auth_required(configure, path):
    configure(PEARL_AUTH_USERNAME="prom", PEARL_AUTH_PASSWORD="pw")
    resp = _get(path)
    assert resp.status == 401
    assert resp.headers["www-authenticate"].startswith("Basic realm=")
    assert _get(path, headers={"Authorization": _basic("prom", "nope")}).status == 401


def test_auth_accepted(configure, stub_device, bao_calls):
    configure(PEARL_AUTH_USERNAME="prom", PEARL_AUTH_PASSWORD="pw")
    resp = _get(f"/probe?target={stub_device.url}", headers={"Authorization": _basic("prom", "pw")})
    assert resp.status == 200
    assert "probe_success" in resp.text


def test_client_check_runs_before_auth(configure):
    configure(
        PEARL_ALLOWED_CLIENTS="203.0.113.0/24",
        PEARL_AUTH_USERNAME="prom",
        PEARL_AUTH_PASSWORD="pw",
    )
    assert _get("/", headers={"Authorization": _basic("prom", "pw")}).status == 403


def test_healthz_is_always_open(configure):
    configure(
        PEARL_ALLOWED_CLIENTS="203.0.113.0/24",
        PEARL_AUTH_USERNAME="prom",
        PEARL_AUTH_PASSWORD="pw",
    )
    resp = _get("/healthz")
    assert resp.status == 200
    assert resp.text == "OK"


@pytest.mark.parametrize(
    "target",
    ["http://evil.example.com", "http://rec0409001.ugent.be.evil.com", "http://rec0409001.ugent.be:22"],
)
def test_disallowed_target_gets_403_without_openbao_lookup(configure, bao_calls, target):
    configure(PEARL_ALLOWED_HOSTS=SHIPPED_HOSTS)
    assert _get(f"/probe?target={target}").status == 403
    assert bao_calls == []


@pytest.mark.parametrize(
    "target", ["http://user:pw@pearl.local", "ftp://pearl.local", "http://pearl.local/x?y=1"]
)
def test_malformed_target_gets_400_without_openbao_lookup(bao_calls, target):
    assert _get(f"/probe?target={target}").status == 400
    assert bao_calls == []


def test_allowed_target_is_probed_at_canonical_url(configure, stub_device, bao_calls):
    configure(PEARL_ALLOWED_HOSTS=r"127\.0\.0\.1", PEARL_ALLOWED_PORTS=str(stub_device.port))
    resp = _get(f"/probe?target=127.0.0.1:{stub_device.port}/")
    assert resp.status == 200
    assert "probe_success 1.0" in resp.text
    assert bao_calls == ["127.0.0.1"]
    assert stub_device.requests  # the stub was actually reached


# ── startup log ──────────────────────────────────────────────────────────────


def test_startup_warns_when_open(configure, caplog):
    import asyncio

    configure()
    asyncio.run(pearl_exporter.log_access_settings(app))
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 3
    assert any("auth NOT configured" in w for w in warnings)


def test_startup_logs_settings_without_password(configure, caplog):
    import asyncio

    configure(
        PEARL_AUTH_USERNAME="prom",
        PEARL_AUTH_PASSWORD="startup-s3cret",
        PEARL_ALLOWED_CLIENTS="10.0.0.0/8",
        PEARL_ALLOWED_HOSTS=SHIPPED_HOSTS,
    )
    caplog.set_level(logging.INFO)
    asyncio.run(pearl_exporter.log_access_settings(app))
    assert not [r for r in caplog.records if r.levelname == "WARNING"]
    assert "10.0.0.0/8" in caplog.text
    assert "startup-s3cret" not in caplog.text
