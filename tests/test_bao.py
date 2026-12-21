"""bao.get_credentials with hvac mocked out -- no OpenBao needed."""

from __future__ import annotations

import pytest

import bao


class FakeClient:
    last = None
    last_path = None

    def __init__(self, **kwargs):
        FakeClient.last = kwargs
        self.secrets = self
        self.kv = self
        self.v1 = self
        self.v2 = self

    def read_secret(self, mount_point, path):
        FakeClient.last_path = (mount_point, path)
        return {"data": {"username": "u1", "password": "p1"}}

    def read_secret_version(self, mount_point, path):
        FakeClient.last_path = (mount_point, path)
        return {"data": {"data": {"username": "u2", "password": "p2"}}}


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(bao, "BAO_ADDR", "https://bao.example")
    monkeypatch.setattr(bao, "BAO_TOKEN", "tok-very-secret")
    monkeypatch.setattr(bao, "BAO_KV_MOUNT", "secret")
    monkeypatch.setattr(bao, "BAO_PATH_PREFIX", "pearl-mini")
    monkeypatch.setattr(bao, "BAO_KV_VERSION", "2")
    monkeypatch.setattr(bao, "BAO_NAMESPACE", None)
    monkeypatch.setattr(bao, "BAO_CACERT", None)
    monkeypatch.setattr(bao.hvac, "Client", FakeClient)


def test_kv2_lookup(configured):
    assert bao.get_credentials("pearl.local") == ("u2", "p2")
    assert FakeClient.last_path == ("secret", "pearl-mini/pearl.local")


def test_kv1_lookup(configured, monkeypatch):
    monkeypatch.setattr(bao, "BAO_KV_VERSION", "1")
    assert bao.get_credentials("pearl.local") == ("u1", "p1")
    assert FakeClient.last_path == ("secret", "pearl-mini/pearl.local")


def test_empty_prefix_gives_clean_path(configured, monkeypatch):
    monkeypatch.setattr(bao, "BAO_PATH_PREFIX", "")
    bao.get_credentials("pearl.local")
    assert FakeClient.last_path[1] == "pearl.local"


def test_client_settings(configured, monkeypatch):
    monkeypatch.setattr(bao, "BAO_NAMESPACE", "avx")
    monkeypatch.setattr(bao, "BAO_CACERT", "/etc/ssl/bao.pem")
    bao.get_credentials("pearl.local")
    assert FakeClient.last == {
        "url": "https://bao.example",
        "token": "tok-very-secret",
        "namespace": "avx",
        "verify": "/etc/ssl/bao.pem",
    }


def test_verify_defaults_to_true(configured):
    bao.get_credentials("pearl.local")
    assert FakeClient.last["verify"] is True


def test_unconfigured_returns_none(monkeypatch):
    monkeypatch.setattr(bao, "BAO_ADDR", None)
    assert bao.get_credentials("pearl.local") is None


def test_missing_token_returns_none(configured, monkeypatch):
    monkeypatch.setattr(bao, "BAO_TOKEN", None)
    assert bao.get_credentials("pearl.local") is None


def test_empty_hostname_returns_none(configured):
    assert bao.get_credentials("") is None


def test_failure_returns_none_and_never_logs_secret(configured, monkeypatch, caplog):
    def boom(**kw):
        raise RuntimeError("connection reset")

    monkeypatch.setattr(bao.hvac, "Client", boom)
    assert bao.get_credentials("pearl.local") is None
    assert "tok-very-secret" not in caplog.text


def test_secret_missing_keys_returns_none(configured, monkeypatch):
    monkeypatch.setattr(
        FakeClient,
        "read_secret_version",
        lambda self, mount_point, path: {"data": {"data": {"username": "u"}}},
    )
    assert bao.get_credentials("pearl.local") is None


def test_env_precedence(monkeypatch):
    import importlib

    monkeypatch.setenv("BAO_ADDR", "https://bao")
    monkeypatch.setenv("VAULT_ADDR", "https://vault")
    monkeypatch.delenv("BAO_TOKEN", raising=False)
    monkeypatch.setenv("VAULT_TOKEN", "vt")
    try:
        importlib.reload(bao)
        assert bao.BAO_ADDR == "https://bao"
        assert bao.BAO_TOKEN == "vt"
    finally:
        monkeypatch.undo()
        importlib.reload(bao)
