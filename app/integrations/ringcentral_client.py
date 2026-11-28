"""RingCentral SMS (Messaging) client — the *only* place the RingCentral
secrets are used. Replaces :mod:`twilio_client` (SMS-1/2/7/8).

Isolating every outbound RingCentral call here means the rest of the app
(and the whole test suite) works with **no RingCentral configured**:
:func:`is_configured` returns False and the SMS service falls back to
durable "log only" storage (``send_status="queued"``). Flip it on by setting
``RC_APP_CLIENT_ID`` + ``RC_APP_CLIENT_SECRET`` + ``RC_USER_JWT`` — no code
change.

Auth, send, and subscription-create request/error shapes below were
confirmed against the real live API on 2026-10-01. The shape of a
*successful* send response and of a delivered notification is written
against RingCentral's published OpenAPI spec (``rc-platform.yml``
1.0.60, schemas ``GetSMSMessageInfoResponse`` / ``GetMessageInfoResponse`` /
``InstantMessageEventBody`` / ``MessageEventBody``) because this account's
numbers have no TCR-approved campaign yet (every real send 403s with
``FeatureNotAvailable``). Re-check against a real payload once TCR clears.

Phase 1 hardening (docs/ringcentral/RINGCENTRAL_INTEGRATION_PLAN.md):

* **RC-BE-4** — the access token is shared across workers/instances through
  Redis (RingCentral allows only ~5 parallel sessions per user and the Auth
  usage group is 5 requests/min, so every instance exchanging the JWT on its
  own invalidates the others). A 401 drops the cached token and retries once;
  a 429 records a penalty window per usage-plan group and *no request is sent
  until it passes* (RingCentral restarts the penalty clock on every request
  made during the window).
* **RC-BE-1** — :data:`SMS_EVENT_FILTERS`: inbound texts arrive on the
  *instant* SMS feed (full message body); the plain message-store feed only
  carries change counts, so outbound status is read back with
  :func:`get_message`.
* **RC-BE-3** — every subscription is created with a ``verificationToken``;
  RingCentral echoes it in a ``Verification-Token`` header on each delivery.
* **RC-BE-8** — :func:`canonical_status` maps RingCentral's Title-Case
  ``messageStatus`` onto the app's provider-neutral vocabulary.

The official ``ringcentral`` SDK is deliberately not a dependency: the
surface used here is small enough that plain ``httpx`` keeps the call shapes
explicit and auditable.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
from typing import Any

import httpx

from app.core.config import settings
from app.core.logging import get_logger
from app.integrations import redis_store

logger = get_logger(__name__)

# ── Status vocabulary (RC-BE-8) ──────────────────────────────────────────────
#: The app's provider-neutral outbound/inbound status vocabulary — what lands
#: in ``sms_messages.send_status`` and what ``GET /sms/metadata`` publishes.
SEND_STATUSES = ("queued", "sent", "delivered", "undelivered", "failed", "received")

#: RingCentral ``MessageStatusEnum`` (Queued, Sent, Delivered, DeliveryFailed,
#: SendingFailed, Received) → app vocabulary. ``SendingFailed`` = RingCentral
#: never handed it to a carrier; ``DeliveryFailed`` = the carrier could not
#: deliver it (the Twilio-era ``undelivered``). The canonical names map to
#: themselves so stored values round-trip.
_CANONICAL = {
    "queued": "queued",
    "sending": "queued",
    "sent": "sent",
    "delivered": "delivered",
    "deliveryfailed": "undelivered",
    "undelivered": "undelivered",
    "sendingfailed": "failed",
    "failed": "failed",
    "received": "received",
}


def canonical_status(raw: str | None) -> str | None:
    """RingCentral ``messageStatus`` → app ``send_status`` (None when unknown/empty)."""
    key = (raw or "").strip().lower()
    if not key:
        return None
    return _CANONICAL.get(key)


#: A stale/out-of-order notification must never regress a row. Ranks cover
#: the canonical names plus the raw lowercased RingCentral names rows may
#: hold from before the canonical mapping (2026-10 → 2026-11).
_STATUS_RANK = {
    "queued": 0, "sending": 1, "sent": 2,
    "delivered": 3, "undelivered": 3, "failed": 3, "received": 3,
    "deliveryfailed": 3, "sendingfailed": 3,
}


def status_rank(status: str | None) -> int:
    return _STATUS_RANK.get((status or "").lower(), -1)


# ── Event filters (RC-BE-1) ──────────────────────────────────────────────────
#: Inbound SMS with the full message (id, from, to[], subject, direction …) —
#: ``InstantMessageEventBody``.
INSTANT_SMS_FILTER = "/restapi/v1.0/account/~/extension/~/message-store/instant?type=SMS"
#: Change summary only (``MessageEventBody``: extensionId, lastUpdated,
#: changes[{type, newCount, updatedCount, newMessageIds}]) — no message
#: fields. Used as the trigger to read outbound status back.
MESSAGE_STORE_FILTER = "/restapi/v1.0/account/~/extension/~/message-store"
SMS_EVENT_FILTERS: tuple[str, ...] = (INSTANT_SMS_FILTER, MESSAGE_STORE_FILTER)


class RingCentralError(Exception):
    """A RingCentral REST call failed. Carries RingCentral's own
    ``errorCode`` (a string, e.g. "MSG-242" or "SUB-521"), a short safe
    message, the HTTP status and — for 429s — ``retry_after`` seconds.
    Credentials are never included."""

    def __init__(
        self, message: str, *, error_code: str | None = None, status_code: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code
        self.status_code = status_code
        self.retry_after = retry_after


def is_configured() -> bool:
    """True when RingCentral can actually authenticate: app credentials plus
    a user JWT."""
    return bool(settings.RC_APP_CLIENT_ID and settings.RC_APP_CLIENT_SECRET and settings.RC_USER_JWT)


def _base_url() -> str:
    return settings.RC_SERVER_URL.rstrip("/")


def _http(method: str, url: str, **kwargs: Any) -> httpx.Response:  # noqa: ANN401
    """The single network seam (tests replace this)."""
    return httpx.request(method, url, timeout=settings.RC_TIMEOUT_SECONDS, **kwargs)


def _fingerprint() -> str:
    """Stable, non-secret key for this credential set — so two deployments
    (or a JWT rotation) never share a cached token."""
    raw = f"{_base_url()}|{settings.RC_APP_CLIENT_ID}|{settings.RC_USER_JWT}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _short_error(resp: httpx.Response) -> tuple[str, str | None]:
    """Best-effort ``(message, error_code)`` from a RingCentral error body.
    Confirmed shape (live, 2026-10-01): ``{"errorCode": "...", "message":
    "...", "errors": [{"errorCode": "...", "message": "..."}]}``."""
    try:
        data = resp.json()
        msg = str(data.get("message") or "")[:300]
        code = data.get("errorCode")
        if not msg and data.get("errors"):
            first = data["errors"][0] if data["errors"] else {}
            msg = str(first.get("message") or "")[:300]
            code = code or first.get("errorCode")
        return (msg or f"RingCentral HTTP {resp.status_code}"), code
    except Exception:  # noqa: BLE001 — fall back to raw text
        return (resp.text or resp.reason_phrase or f"RingCentral HTTP {resp.status_code}")[:300], None


# ── Access token (RC-BE-4) ───────────────────────────────────────────────────
# JWT auth issues a short-lived access token (1h) and — unless the app has
# "Issue refresh tokens" on — no refresh token; rotation = re-exchanging the
# JWT. Layer 1 is this process, layer 2 is Redis (shared by every worker and
# instance). A Redis NX lock makes sure only one of them exchanges at a time.
_token_lock = threading.Lock()
_cached_token: str | None = None
_cached_expiry: float = 0.0
_cached_fingerprint: str | None = None
#: Refresh this many seconds before actual expiry, so a request that starts
#: right before expiry doesn't race a still-valid-but-about-to-die token.
_TOKEN_REFRESH_MARGIN_S = 60
_LOCK_TTL_S = 30
_LOCK_WAIT_S = 5.0


def _token_key() -> str:
    return f"rc:token:{_fingerprint()}"


def _exchange_jwt_for_token() -> tuple[str, float]:
    """POST /restapi/oauth/token with grant_type=...jwt-bearer. Confirmed
    live 2026-10-01: Basic auth (client_id:client_secret), form body,
    returns {token_type, access_token, expires_in, scope, owner_id}."""
    _raise_if_penalised("Auth")
    try:
        resp = _http(
            "POST", f"{_base_url()}/restapi/oauth/token",
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": settings.RC_USER_JWT,
            },
            auth=(settings.RC_APP_CLIENT_ID or "", settings.RC_APP_CLIENT_SECRET or ""),
            headers={"Accept": "application/json"},
        )
    except httpx.HTTPError as exc:
        raise RingCentralError(f"RingCentral auth unreachable: {type(exc).__name__}") from exc
    if resp.status_code == 429:
        _record_penalty("Auth", resp)
    if resp.status_code >= 400:
        msg, code = _short_error(resp)
        logger.warning("RingCentral auth failed (%s %s): %s", resp.status_code, code, msg)
        raise RingCentralError(msg, error_code=code, status_code=resp.status_code,
                               retry_after=_retry_after(resp) if resp.status_code == 429 else None)
    data = resp.json()
    token = data.get("access_token")
    if not token:
        raise RingCentralError("RingCentral auth response had no access_token")
    expires_in = int(data.get("expires_in") or 3600)
    return token, time.time() + expires_in


def _read_shared_token() -> tuple[str, float] | None:
    raw = redis_store.cache_get(_token_key())
    if not raw:
        return None
    try:
        data = json.loads(raw)
        token, expiry = str(data["t"]), float(data["e"])
    except (ValueError, KeyError, TypeError):
        return None
    if time.time() >= expiry - _TOKEN_REFRESH_MARGIN_S:
        return None
    return token, expiry


def _write_shared_token(token: str, expiry: float) -> None:
    ttl = int(expiry - time.time() - _TOKEN_REFRESH_MARGIN_S)
    if ttl > 0:
        redis_store.cache_set(_token_key(), json.dumps({"t": token, "e": expiry}), ttl)


def _remember(token: str, expiry: float) -> str:
    global _cached_token, _cached_expiry, _cached_fingerprint
    _cached_token, _cached_expiry, _cached_fingerprint = token, expiry, _fingerprint()
    return token


def _access_token() -> str:
    """Return a valid access token: this process → Redis → one locked JWT
    exchange shared by everyone."""
    with _token_lock:
        if (_cached_token and _cached_fingerprint == _fingerprint()
                and time.time() < _cached_expiry - _TOKEN_REFRESH_MARGIN_S):
            return _cached_token
        shared = _read_shared_token()
        if shared:
            return _remember(*shared)
        lock_key = f"{_token_key()}:lock"
        got_lock = redis_store.cache_set_if_absent(lock_key, "1", _LOCK_TTL_S)
        if got_lock is False:
            # Another worker is exchanging right now — wait for its token
            # rather than open a competing session.
            deadline = time.time() + _LOCK_WAIT_S
            while time.time() < deadline:
                time.sleep(0.25)
                shared = _read_shared_token()
                if shared:
                    return _remember(*shared)
        try:
            token, expiry = _exchange_jwt_for_token()
            _write_shared_token(token, expiry)
            return _remember(token, expiry)
        finally:
            if got_lock:
                redis_store.cache_delete(lock_key)


def _drop_token() -> None:
    """Forget the cached token everywhere (after a 401)."""
    global _cached_token, _cached_expiry
    with _token_lock:
        _cached_token, _cached_expiry = None, 0.0
    redis_store.cache_delete(_token_key())


# ── Rate-limit penalty windows (RC-BE-4) ─────────────────────────────────────
_penalty_until: dict[str, float] = {}
_DEFAULT_RETRY_AFTER_S = 30


def _penalty_key(group: str) -> str:
    return f"rc:penalty:{_fingerprint()}:{group}"


def _retry_after(resp: httpx.Response) -> int:
    try:
        return max(1, int(float(resp.headers.get("Retry-After") or _DEFAULT_RETRY_AFTER_S)))
    except ValueError:
        return _DEFAULT_RETRY_AFTER_S


def _record_penalty(group: str, resp: httpx.Response) -> None:
    seconds = _retry_after(resp)
    actual = resp.headers.get("X-Rate-Limit-Group") or group
    until = time.time() + seconds
    for g in {group, actual}:
        _penalty_until[g] = until
        redis_store.cache_set(_penalty_key(g), str(until), seconds)
    logger.warning("RingCentral rate limit hit (group=%s); pausing calls for %ss", actual, seconds)


def _raise_if_penalised(group: str) -> None:
    until = _penalty_until.get(group, 0.0)
    shared = redis_store.cache_get(_penalty_key(group))
    if shared:
        try:
            until = max(until, float(shared))
        except ValueError:
            pass
    remaining = until - time.time()
    if remaining > 0:
        raise RingCentralError(
            f"RingCentral rate limit — retry in {int(remaining) + 1}s",
            error_code="rate_limited", status_code=429, retry_after=int(remaining) + 1,
        )


def _request(
    method: str, path: str, *, group: str, json_body: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None, allow_404: bool = False,
) -> dict[str, Any] | None:
    """One authenticated REST call. ``group`` is the operation's usage-plan
    group from the spec (``x-throttling-group``) — the penalty bucket a 429
    lands in. Returns the parsed JSON body (``{}`` for an empty 2xx; ``None``
    for a tolerated 404)."""
    if not is_configured():
        raise RingCentralError("RingCentral is not configured")
    _raise_if_penalised(group)
    url = f"{_base_url()}{path}"
    for attempt in (1, 2):
        token = _access_token()
        try:
            resp = _http(
                method, url, json=json_body, params=params,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise RingCentralError(f"RingCentral unreachable: {type(exc).__name__}") from exc
        if resp.status_code == 401 and attempt == 1:
            # Token invalidated (session limit, password change, revoke …):
            # drop it everywhere and re-exchange exactly once.
            logger.info("RingCentral 401 on %s %s — refreshing the access token", method, path)
            _drop_token()
            continue
        break
    remaining = resp.headers.get("X-Rate-Limit-Remaining")
    if remaining is not None:
        logger.debug("RingCentral %s %s group=%s remaining=%s", method, path,
                     resp.headers.get("X-Rate-Limit-Group"), remaining)
    if resp.status_code == 429:
        _record_penalty(group, resp)
        msg, code = _short_error(resp)
        raise RingCentralError(msg, error_code=code or "rate_limited", status_code=429,
                               retry_after=_retry_after(resp))
    if resp.status_code == 404 and allow_404:
        return None
    if resp.status_code >= 400:
        msg, code = _short_error(resp)
        logger.warning("RingCentral %s %s rejected (%s %s): %s",
                       method, path, resp.status_code, code, msg)
        raise RingCentralError(msg, error_code=code, status_code=resp.status_code)
    if not resp.content:
        return {}
    try:
        return resp.json()
    except ValueError:
        return {}


# ── Messaging ────────────────────────────────────────────────────────────────
def send_message(*, to: str, body: str, from_phone: str | None = None) -> dict[str, Any]:
    """Create an outbound SMS (``POST /restapi/v1.0/account/~/extension/~/sms``,
    usage group Medium). Returns ``{"id", "status", "num_segments",
    "error_code", "error_message"}`` — ``status`` is RingCentral's raw
    ``messageStatus``; the caller maps it with :func:`canonical_status`.

    Raises :class:`RingCentralError` on any failure. ``from_phone`` must be a
    specific SMS-enabled number assigned to the JWT owner's extension (a
    number without the SmsSender feature 403s with "FeatureNotAvailable")."""
    sender = from_phone or settings.RC_DEFAULT_FROM
    if sender:
        # Hand-typed env/DB values ("+1412364-6523", "(412) 364-6523") → E.164.
        from app.services.sms_phone import normalize_e164  # noqa: PLC0415

        sender = normalize_e164(sender) or sender
    if not is_configured():
        raise RingCentralError("RingCentral is not configured")
    if not sender:
        raise RingCentralError("No sender: no from_phone resolved and RC_DEFAULT_FROM is unset")
    payload = {
        "from": {"phoneNumber": sender},
        "to": [{"phoneNumber": to}],
        "text": body,
    }
    data = _request("POST", "/restapi/v1.0/account/~/extension/~/sms", group="Medium",
                    json_body=payload) or {}
    return {
        "id": data.get("id"),
        "status": data.get("messageStatus"),
        "num_segments": data.get("segmentCount"),
        "error_code": data.get("deliveryErrorCode"),
        "error_message": None,
    }


def get_message(message_id: str | int) -> dict[str, Any] | None:
    """``GET …/extension/~/message-store/{id}`` (usage group Light) — the
    message's current ``messageStatus`` / ``deliveryErrorCode`` /
    ``segmentCount``. ``None`` when RingCentral no longer has it."""
    return _request("GET", f"/restapi/v1.0/account/~/extension/~/message-store/{message_id}",
                    group="Light", allow_404=True)


def list_sms_enabled_numbers() -> list[dict[str, Any]]:
    """Phone numbers on this extension with the SmsSender feature (confirmed
    live shape, 2026-10-01). Best-effort — returns [] on failure; this is an
    admin/diagnostic helper, not part of the send path."""
    try:
        data = _request("GET", "/restapi/v1.0/account/~/extension/~/phone-number",
                        group="Light") or {}
    except RingCentralError as exc:
        logger.warning("RingCentral phone-number list failed: %s", exc.message)
        return []
    records = data.get("records") or []
    return [r for r in records if "SmsSender" in (r.get("features") or [])]


# ── Webhook subscription (SMS-2 / RC-BE-1..3) ────────────────────────────────
def create_subscription(
    *, webhook_url: str, event_filters: tuple[str, ...] | list[str] = SMS_EVENT_FILTERS,
    expires_in: int | None = None, verification_token: str | None = None,
) -> dict[str, Any]:
    """``POST /restapi/v1.0/subscription`` (Medium). Request shape confirmed
    live 2026-10-01. Returns the ``SubscriptionInfo`` resource (``id``,
    ``expirationTime``, ``status`` …)."""
    delivery: dict[str, Any] = {"transportType": "WebHook", "address": webhook_url}
    if verification_token:
        delivery["verificationToken"] = verification_token
    payload = {
        "eventFilters": list(event_filters),
        "deliveryMode": delivery,
        "expiresIn": expires_in or settings.RC_SUBSCRIPTION_EXPIRES_IN_SECONDS,
    }
    return _request("POST", "/restapi/v1.0/subscription", group="Medium", json_body=payload) or {}


def renew_subscription(subscription_id: str) -> dict[str, Any] | None:
    """``POST /restapi/v1.0/subscription/{id}/renew`` (Light, no body) —
    extends the lifetime without touching filters or delivery mode. ``None``
    when the subscription no longer exists (deleted or expired), so the
    caller re-creates it."""
    return _request("POST", f"/restapi/v1.0/subscription/{subscription_id}/renew",
                    group="Light", allow_404=True)


def delete_subscription(subscription_id: str) -> None:
    """``DELETE /restapi/v1.0/subscription/{id}`` (Medium); a 404 is fine."""
    _request("DELETE", f"/restapi/v1.0/subscription/{subscription_id}",
             group="Medium", allow_404=True)


def generate_webhook_secret() -> str:
    """A fresh opaque secret for embedding in our registered webhook URL."""
    return secrets.token_urlsafe(32)


def validate_webhook_secret(provided: str | None) -> bool:
    """True when ``provided`` matches RC_WEBHOOK_SECRET. With the secret
    unset this always returns True (local tunnel testing only)."""
    expected = settings.RC_WEBHOOK_SECRET
    if not expected:
        return True
    if not provided:
        return False
    return secrets.compare_digest(provided, expected)


#: RingCentral rejects a longer ``deliveryMode.verificationToken`` with 400
#: InvalidParameter (found live 2026-11-26: 40 chars rejected, 16/32 accepted;
#: the spec states no limit).
MAX_VERIFICATION_TOKEN_LENGTH = 32


def webhook_verification_token() -> str | None:
    """The ``deliveryMode.verificationToken`` registered on every
    subscription (RC-BE-3). ``RC_WEBHOOK_VERIFICATION_TOKEN`` when set,
    otherwise derived from ``RC_WEBHOOK_SECRET`` (so one secret is enough to
    run); None when neither is set (local tunnel testing). Always at most
    :data:`MAX_VERIFICATION_TOKEN_LENGTH` characters."""
    explicit = (settings.RC_WEBHOOK_VERIFICATION_TOKEN or "").strip()
    if explicit:
        if len(explicit) > MAX_VERIFICATION_TOKEN_LENGTH:
            logger.warning("RC_WEBHOOK_VERIFICATION_TOKEN is longer than %s characters; "
                           "using its first %s", MAX_VERIFICATION_TOKEN_LENGTH,
                           MAX_VERIFICATION_TOKEN_LENGTH)
        return explicit[:MAX_VERIFICATION_TOKEN_LENGTH]
    if settings.RC_WEBHOOK_SECRET:
        return hmac.new(settings.RC_WEBHOOK_SECRET.encode(), b"rc-verification-token",
                        hashlib.sha256).hexdigest()[:MAX_VERIFICATION_TOKEN_LENGTH]
    return None


def validate_verification_token(provided: str | None) -> bool:
    """True when the delivery's ``Verification-Token`` header matches."""
    expected = webhook_verification_token()
    if not expected:
        return True
    if not provided:
        return False
    return secrets.compare_digest(provided, expected)


def token_digest(token: str | None) -> str:
    """SHA-256 over the credential fingerprint + verification token — stored
    on the subscription row so a rotated token **or a different RingCentral
    user/JWT** forces a re-create (a subscription's ``~`` extension is the
    user that created it; after a JWT switch the old one would keep watching
    the previous user's messages). Never stores the token itself."""
    return hashlib.sha256(f"{_fingerprint()}|{token or ''}".encode()).hexdigest()
