from bluezard.auth import auth_allowed
from bluezard.config import settings


def test_auth_disabled_allows_requests(monkeypatch):
    monkeypatch.setattr(settings, "token", None)
    assert auth_allowed("192.0.2.10", {}, {})


def test_remote_requires_token(monkeypatch):
    monkeypatch.setattr(settings, "token", "secret")
    monkeypatch.setattr(settings, "require_token", True)
    assert not auth_allowed("127.0.0.1", {}, {})
    assert auth_allowed("127.0.0.1", {"X-Bluezard-Token": "secret"}, {})
    assert auth_allowed("192.0.2.10", {"Authorization": "Bearer secret"}, {})
    assert auth_allowed("192.0.2.10", {}, {"bluezard_token": "secret"})
    assert not auth_allowed("192.0.2.10", {"X-Bluezard-Token": "wrong"}, {})


def test_localhost_exemption(monkeypatch):
    monkeypatch.setattr(settings, "token", "secret")
    monkeypatch.setattr(settings, "require_token", False)
    assert auth_allowed("127.0.0.1", {}, {})
    assert not auth_allowed("192.0.2.10", {}, {})
