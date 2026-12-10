"""Session policy: silent refresh, absolute + idle limits, rotation grace."""

from __future__ import annotations

import time
import uuid

from jose import jwt

from app.api.deps import get_current_user, get_tenant_id
from app.core.config import settings
from app.integrations import redis_store

PREFIX = "/api/v1"


def _clear_auth_overrides():
    from app.main import app

    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(get_tenant_id, None)


def _login(client) -> dict:
    _clear_auth_overrides()
    resp = client.post(f"{PREFIX}/auth/login", json={"username": "admin", "password": "test1234"})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _claims(token: str) -> dict:
    return jwt.get_unverified_claims(token)


def _refresh_token(sub: str, *, iat: int, auth_time: int | None) -> str:
    payload = {
        "sub": sub,
        "type": "refresh",
        "jti": uuid.uuid4().hex,
        "iat": iat,
        "exp": int(time.time()) + 3600,
        "tenant_id": 1,
    }
    if auth_time is not None:
        payload["auth_time"] = auth_time
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def test_login_publishes_session_policy(client):
    tokens = _login(client)
    assert tokens["idle_timeout_seconds"] == settings.SESSION_IDLE_TIMEOUT_MINUTES * 60
    assert tokens["idle_warning_seconds"] == settings.SESSION_IDLE_WARNING_SECONDS
    assert tokens["session_expires_at"]
    refresh = _claims(tokens["refresh_token"])
    access = _claims(tokens["access_token"])
    assert refresh["auth_time"] == access["auth_time"]
    # The refresh token never outlives the absolute session.
    assert refresh["exp"] <= refresh["auth_time"] + settings.SESSION_ABSOLUTE_MAX_HOURS * 3600


def test_refresh_rotates_and_keeps_login_time(client):
    tokens = _login(client)
    auth_time = _claims(tokens["refresh_token"])["auth_time"]
    resp = client.post(f"{PREFIX}/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert resp.status_code == 200, resp.text
    renewed = resp.json()
    assert renewed["access_token"] != tokens["access_token"]
    assert _claims(renewed["refresh_token"])["auth_time"] == auth_time
    me = client.get(
        f"{PREFIX}/auth/me", headers={"Authorization": f"Bearer {renewed['access_token']}"}
    )
    assert me.status_code == 200


def test_refresh_refused_past_absolute_limit(client):
    sub = str(_claims(_login(client)["access_token"])["sub"])
    now = int(time.time())
    too_old = now - settings.SESSION_ABSOLUTE_MAX_HOURS * 3600 - 60
    token = _refresh_token(sub, iat=now, auth_time=too_old)
    resp = client.post(f"{PREFIX}/auth/refresh", json={"refresh_token": token})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "session_expired"


def test_refresh_refused_after_idle_backstop(client):
    sub = str(_claims(_login(client)["access_token"])["sub"])
    now = int(time.time())
    backstop = (settings.ACCESS_TOKEN_EXPIRE_MINUTES + settings.SESSION_IDLE_TIMEOUT_MINUTES) * 60
    token = _refresh_token(sub, iat=now - backstop - 60, auth_time=now - backstop - 60)
    resp = client.post(f"{PREFIX}/auth/refresh", json={"refresh_token": token})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "session_idle_timeout"


def test_legacy_refresh_token_without_auth_time_still_renews(client):
    sub = str(_claims(_login(client)["access_token"])["sub"])
    now = int(time.time())
    resp = client.post(
        f"{PREFIX}/auth/refresh",
        json={"refresh_token": _refresh_token(sub, iat=now - 60, auth_time=None)},
    )
    assert resp.status_code == 200, resp.text
    assert _claims(resp.json()["refresh_token"])["auth_time"] == now - 60


def test_logout_accepts_reason(client):
    tokens = _login(client)
    resp = client.post(
        f"{PREFIX}/auth/logout",
        json={"refresh_token": tokens["refresh_token"], "reason": "idle_timeout"},
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    )
    assert resp.status_code == 204, resp.text


def test_logout_rejects_unknown_reason(client):
    tokens = _login(client)
    resp = client.post(
        f"{PREFIX}/auth/logout",
        json={"reason": "bogus"},
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    )
    assert resp.status_code == 422


class _FakeRedis:
    def __init__(self):
        self.ttls: dict[str, int] = {}

    def setex(self, key, ttl, _value):
        self.ttls[key] = ttl

    def exists(self, key):
        return 1 if key in self.ttls else 0

    def ttl(self, key):
        return self.ttls.get(key, -2)

    def expire(self, key, ttl):
        if key in self.ttls:
            self.ttls[key] = ttl

    def delete(self, key):
        self.ttls.pop(key, None)


def test_rotation_grace_shortens_but_never_extends(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(redis_store, "_get_client", lambda: fake)
    redis_store.store_refresh_token(7, "abc", 86_400)
    redis_store.revoke_refresh_token(7, "abc", grace_seconds=30)
    assert redis_store.is_refresh_token_valid(7, "abc")  # still usable by a racing tab
    assert fake.ttl("refresh_token:7:abc") == 30
    fake.ttls["refresh_token:7:abc"] = 5
    redis_store.revoke_refresh_token(7, "abc", grace_seconds=30)
    assert fake.ttl("refresh_token:7:abc") == 5  # a replay within grace cannot extend it
    redis_store.revoke_refresh_token(7, "abc")
    assert not redis_store.is_refresh_token_valid(7, "abc")  # logout revokes at once
