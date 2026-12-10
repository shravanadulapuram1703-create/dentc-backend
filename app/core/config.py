"""Application configuration (twelve-factor: all config from the environment).

A single, validated ``Settings`` instance is exported as ``settings`` and imported
everywhere. ``DATABASE_URL`` may be provided directly or assembled from the
discrete ``DB_*`` parts used by the migration tooling.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Literal
from urllib.parse import quote_plus

from pydantic import Field, computed_field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_log = logging.getLogger("app.config")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ── App ────────────────────────────────────────────────────────────────
    APP_NAME: str = "Dental PMS API"
    ENV: Literal["dev", "staging", "prod"] = "dev"
    DEBUG: bool = False
    API_V1_PREFIX: str = "/api/v1"

    # ── Database ───────────────────────────────────────────────────────────
    # Provide DATABASE_URL directly, or leave blank to assemble from DB_* parts.
    DATABASE_URL: str | None = None
    DB_HOST: str = "localhost"
    DB_PORT: int = 5432
    DB_NAME: str = "dental_pms"
    DB_USER: str = "postgres"
    DB_PASSWORD: str = ""

    # Connection-pool tuning (overridable via env).
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_POOL_TIMEOUT: int = 30
    DB_POOL_RECYCLE: int = 3600
    DB_STATEMENT_TIMEOUT_MS: int = 30_000
    DB_ECHO: bool = False

    # ── Auth / JWT ─────────────────────────────────────────────────────────
    JWT_SECRET_KEY: str = "change-me-in-production"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    REFRESH_TOKEN_EXPIRE_DAYS: int = 14

    # ── Session policy (HIPAA §164.312(a)(2)(iii) automatic logoff) ─────────
    # The access token is short-lived and silently renewed through
    # ``/auth/refresh``; these bound the *session* the renewals extend.
    #  * Idle: the client signs the user out after this much inactivity (the
    #    primary control, driven by real keyboard/mouse activity). The server
    #    backstops it: a refresh token presented more than
    #    ACCESS_TOKEN_EXPIRE_MINUTES + SESSION_IDLE_TIMEOUT_MINUTES after it was
    #    issued is refused (``session_idle_timeout``) — an active client rotates
    #    it roughly once per access-token lifetime.
    #  * Absolute: no session outlives this many hours from the login, however
    #    active (``session_expired``) — a forced re-authentication per shift.
    SESSION_IDLE_TIMEOUT_MINUTES: int = 15
    SESSION_IDLE_WARNING_SECONDS: int = 120
    SESSION_ABSOLUTE_MAX_HOURS: int = 12
    # A rotated refresh token stays usable this long, so two browser tabs that
    # hit an expired access token at the same moment both renew instead of the
    # loser being logged out. Logout always revokes immediately.
    REFRESH_REUSE_GRACE_SECONDS: int = 30

    # ── Login throttling (failed-attempt lockout → HTTP 423) ─────────────────
    # Redis-backed; degrades to "no lockout" when Redis is unavailable.
    LOGIN_MAX_FAILED_ATTEMPTS: int = 5
    LOGIN_LOCKOUT_MINUTES: int = 15

    # ── Password reset / legacy activation tokens ────────────────────────────
    # PWD-RBAC-3: complexity policy on every password write (app/core/password_policy.py).
    PASSWORD_POLICY_ENFORCED: bool = True
    PASSWORD_RESET_TOKEN_TTL_MINUTES: int = 60
    LEGACY_ACTIVATION_TOKEN_TTL_MINUTES: int = 1440  # 24h
    # Base URL the emailed reset link points at (frontend route).
    PASSWORD_RESET_URL_BASE: str = "http://localhost:5173/reset-password"

    # ── Email (Microsoft Graph transport — preferred) ────────────────────────
    # App-only (client-credentials) sending via Graph ``sendMail``. Preferred over
    # SMTP because it works with Entra Security Defaults enabled, needs no mailbox
    # password, and is unaffected by the Dec-2026 SMTP basic-auth retirement.
    # All three of tenant/client/secret must be set to activate this transport.
    GRAPH_TENANT_ID: str | None = None
    GRAPH_CLIENT_ID: str | None = None
    GRAPH_CLIENT_SECRET: str | None = None
    # Mailbox to send as. Falls back to EMAIL_FROM. The app registration should be
    # scoped (Exchange application access policy) so it can *only* send as this one.
    GRAPH_SENDER: str | None = None
    GRAPH_TIMEOUT_SECONDS: int = 15
    # Keep a copy in the mailbox's Sent Items. Off by default — reset mails are
    # high-volume and low-value to retain.
    GRAPH_SAVE_TO_SENT_ITEMS: bool = False

    # ── Email (SMTP transport — legacy fallback) ─────────────────────────────
    # Used only when Graph is not configured. When neither is configured the
    # integration stays in log-only mode (links written to the logs) so dev works
    # without creds.
    SMTP_HOST: str | None = None
    SMTP_PORT: int = 587
    SMTP_USER: str | None = None
    SMTP_PASSWORD: str | None = None
    SMTP_USE_TLS: bool = True  # STARTTLS on port 587; set False + SMTP_USE_SSL for 465
    SMTP_USE_SSL: bool = False  # implicit TLS (port 465)
    SMTP_TIMEOUT_SECONDS: int = 10
    # From-address shown to recipients. Falls back to SMTP_USER when unset.
    EMAIL_FROM: str | None = None
    EMAIL_FROM_NAME: str = "Dental PMS"

    # ── Redis (token store / blacklist) ────────────────────────────────────
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_DB: int = 0
    REDIS_PASSWORD: str | None = None
    REDIS_ENABLED: bool = True

    # ── CORS ───────────────────────────────────────────────────────────────
    # Explicit allowed origins (exact match). With credentials enabled, the
    # browser rejects a "*" response, so list real origins here. Local dev ports
    # are allowed by default; set CORS_ORIGINS in prod for any non-Cloud-Run host.
    CORS_ORIGINS: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://localhost:3000",
            "http://localhost:8080",
            "https://reckondental.com",
            "https://www.reckondental.com",
        ]
    )
    # Regex fallback for origins that vary per deploy (e.g. Cloud Run URLs carry a
    # project-number hash). Matches any *.run.app frontend and any reckondental.com
    # subdomain by default. Set to a tighter pattern (or "" to disable) in production.
    CORS_ORIGIN_REGEX: str | None = r"https://([a-z0-9-]+\.)*(run\.app|reckondental\.com)"

    # ── Encryption (EIN, AI-assist secret, …) ────────────────────────────────
    # A urlsafe-base64 32-byte Fernet key. If unset, derived from JWT_SECRET_KEY.
    ENCRYPTION_KEY: str | None = None

    # ── Uploads (account logo) ───────────────────────────────────────────────
    UPLOAD_DIR: str = "uploads"
    UPLOAD_URL_BASE: str = "/uploads"
    LOGO_MAX_BYTES: int = 2 * 1024 * 1024  # 2 MB
    LOGO_ALLOWED_TYPES: list[str] = Field(default_factory=lambda: ["image/jpeg", "image/png"])
    # NOTE-DOC-3: ``UPLOAD_DIR`` holds BOTH branding assets (logos, watermarks) and
    # PHI (patient documents, claim/progress-note attachments). Only these subdirs
    # are mounted as public static files; everything else under UPLOAD_DIR is
    # reachable exclusively through an authenticated, tenant-checked ``/content``
    # endpoint. Adding a subdir here makes it world-readable — do not add a PHI one.
    UPLOAD_PUBLIC_SUBDIRS: list[str] = Field(
        default_factory=lambda: ["logos", "office_logos", "provider_watermarks"]
    )

    # ── Imaging / object storage (GCS) ───────────────────────────────────────
    # DICOM originals + derived (thumbnail/web) buckets. When both are unset the
    # imaging serving layer runs in "proxy" mode (streams through the API) so dev
    # works without cloud creds; when set and signing credentials are available it
    # issues short-lived V4 signed URLs straight to GCS.
    GCS_BUCKET_ORIGINALS: str | None = None
    GCS_BUCKET_DERIVED: str | None = None
    # Path to a service-account JSON key for GCS. If unset, Application Default
    # Credentials are used (the norm on Cloud Run). Set this for local dev.
    GCS_CREDENTIALS_PATH: str | None = None
    GCS_ORIGINALS_PREFIX: str = "dicom"
    GCS_DERIVED_PREFIX: str = "v1"
    # TTL of the GCS signed URL the browser is redirected to (short — it's a
    # direct-to-bucket PHI link).
    IMAGING_SIGNED_URL_TTL_SECONDS: int = 900  # 15 min
    # TTL of the stable, browser-facing asset token embedded in <img src> URLs.
    # Longer, so an open gallery keeps working; the token authorises one asset.
    IMAGING_ASSET_TOKEN_TTL_SECONDS: int = 24 * 3600
    # "auto" = signed URLs when GCS signing works, else proxy; force with gcs|proxy.
    IMAGING_URL_MODE: Literal["auto", "gcs", "proxy"] = "auto"
    # Log every imaging binary read to audit_logs (HIPAA access trail).
    IMAGING_AUDIT_READS: bool = True

    # ── Patient documents / consent forms (object storage, LTR-1) ────────────
    # The practice keeps every consent PDF in a cloud bucket, not on the app
    # server's disk (a Cloud Run container restart loses local uploads and nothing
    # else in the estate can find them). When GCS_BUCKET_DOCUMENTS is set,
    # ``patient-documents`` writes there; leave it unset and uploads stay on the
    # local filesystem so dev/tests work without cloud creds.
    GCS_BUCKET_DOCUMENTS: str | None = None          # e.g. "reco-documents"
    # Object-key prefix per document class. Every patient file lives under a
    # single ``documents/`` root so the bucket has one shape rather than three
    # top-level branches::
    #
    #     gs://<bucket>/documents/notes/{tenant}/{patient}/{uuid}{ext}
    #     gs://<bucket>/documents/consent-forms/{tenant}/{patient}/{uuid}.pdf
    #     gs://<bucket>/documents/general/{tenant}/{patient}/{uuid}{ext}
    #
    # Which one an upload takes is decided by ``document_store.prefix_for``:
    # the upload *context* wins, then the document type, then the default.
    GCS_NOTES_PREFIX: str = "documents/notes"
    GCS_CONSENT_FORMS_PREFIX: str = "documents/consent-forms"
    GCS_DOCUMENTS_PREFIX: str = "documents/general"
    # IMG-DOC-1: every owning module (``patient_documents.context``) gets its own
    # folder under the same root, so radiographs are physically apart from
    # insurance cards (retention, a later DICOM lift, access audits). ``note``,
    # ``consent`` and ``documents`` keep the three prefixes above; this maps the
    # rest. Override per environment as JSON, e.g.
    # GCS_CONTEXT_PREFIXES='{"imaging": "documents/imaging"}'.
    GCS_CONTEXT_PREFIXES: dict[str, str] = Field(
        default_factory=lambda: {
            "imaging": "documents/imaging",
            "patient_photo": "documents/patient-photos",
            "letter": "documents/letters",
            "progress_note": "documents/progress-notes",
            "restorative": "documents/restorative",
            "treatment_plan": "documents/treatment-plans",
        }
    )
    # IMG-DOC-4 cut-over switch. Off: ``document_type`` is stored as written
    # (today's Imaging gallery and Documents tab match on the free-text label,
    # so folding to codes before they read ``/definitions`` would break them).
    # On: picker contexts fold code/label/alias to the definitions code and 422
    # ``invalid_document_type`` on anything else. Flip it together with the FE
    # release and ``scripts/backfill_document_context.py --fold-types --apply``.
    DOCUMENT_TYPE_VOCABULARY_ENFORCED: bool = False
    # IMG-DOC-6: unknown query params on ``GET /patient-documents`` are a 422
    # (``?context=note`` returning everything with a 200 is how IMG-DOC hid).
    # Kill switch in case an older client sends a stray param.
    DOCUMENT_LIST_REJECT_UNKNOWN_PARAMS: bool = True
    # The document_type values routed to the consent-forms prefix. ``CF`` is the
    # code the Notes screen sends for "Consent Form" (NOTE-DOC-4). Note this only
    # applies when there is no upload context — a consent uploaded *from a note*
    # is filed with the note (see ``prefix_for``).
    CONSENT_DOCUMENT_TYPES: list[str] = Field(
        default_factory=lambda: ["consent-form", "consent_form", "consent", "CF"]
    )
    # ── Patient-document upload rules (NOTE-DOC-5) ───────────────────────────
    # Enforced server-side by ``app.core.filestore.validate_upload`` on every
    # binary upload route, and published verbatim by
    # ``GET /patient-documents/limits`` so the UI states the same numbers.
    DOCUMENT_MAX_BYTES: int = 10 * 1024 * 1024  # 10 MB
    DOCUMENT_ALLOWED_TYPES: list[str] = Field(
        default_factory=lambda: [
            "application/pdf",
            "image/jpeg",
            "image/png",
            "image/gif",
            "image/tiff",
            "image/bmp",
            "image/webp",
        ]
    )
    # Browsers and scanners routinely send ``application/octet-stream`` (or a
    # wrong type) for a perfectly good PDF, so the extension is the second half
    # of the check — a file passes when BOTH its extension and its declared type
    # are acceptable, and an unhelpful declared type defers to the extension.
    DOCUMENT_ALLOWED_EXTENSIONS: list[str] = Field(
        default_factory=lambda: [
            ".pdf", ".jpg", ".jpeg", ".png", ".gif", ".tif", ".tiff", ".bmp", ".webp",
        ]
    )
    # TTL of the GCS signed URL handed to the browser for a document (PHI link).
    DOCUMENT_SIGNED_URL_TTL_SECONDS: int = 900  # 15 min
    # "auto" = signed URL when GCS signing works, else the API proxy; force with
    # gcs|proxy (proxy always returns the /patient-documents/{id}/content URL).
    DOCUMENT_URL_MODE: Literal["auto", "gcs", "proxy"] = "auto"
    # Absolute, browser-reachable origin of THIS API. Used to fully-qualify
    # ``file_url`` (LTR-1 ask #2 — the frontend cannot resolve a server-relative
    # path against a different origin). Unset = relative URLs, as before.
    PUBLIC_API_BASE_URL: str | None = None

    # ── Letters (server-side merge/render, LTR-5) ────────────────────────────
    # Cap on how many patients one batch letter run may cover in a request.
    LETTERS_BATCH_MAX_PATIENTS: int = 500

    # ── Direct Messaging ─────────────────────────────────────────────────────
    # Presence key TTL. Must exceed the client's 30s heartbeat with headroom, or a
    # slightly late ping flaps the user to offline (requirements §12).
    MESSAGING_PRESENCE_TTL_SECONDS: int = 45
    # Windows after which a message can no longer be changed (§29).
    MESSAGING_EDIT_WINDOW_SECONDS: int = 15 * 60
    MESSAGING_DELETE_WINDOW_SECONDS: int = 60 * 60
    # Message history page size (§17).
    MESSAGING_HISTORY_DEFAULT_LIMIT: int = 30
    MESSAGING_HISTORY_MAX_LIMIT: int = 100
    # Conversations included in the WS `sync` warm-up snapshot on connect.
    MESSAGING_SYNC_CONVERSATION_LIMIT: int = 50

    # ── AppointNow (external online booking) ─────────────────────────────────
    # AN-8: how long a public request soft-holds its slot against concurrent
    # requests before availability treats the slot as free again.
    APPOINTNOW_HOLD_TTL_MINUTES: int = 15
    # AN-3 anti-abuse: per-IP/office throttle on the public intake write.
    APPOINTNOW_RATE_LIMIT_MAX: int = 10
    APPOINTNOW_RATE_LIMIT_WINDOW_MINUTES: int = 10
    # AN-3: Cloudflare Turnstile. When the secret is unset, verification is skipped
    # (dev/tests); when set, a missing/invalid token is a 403 on the public write.
    APPOINTNOW_TURNSTILE_SECRET: str | None = None
    APPOINTNOW_TURNSTILE_VERIFY_URL: str = (
        "https://challenges.cloudflare.com/turnstile/v0/siteverify"
    )
    # AN-2: short TTL on the cached availability response (public, cacheable).
    APPOINTNOW_AVAILABILITY_CACHE_SECONDS: int = 30
    # AN-26: the public Details step's third Yes/No acknowledgement ("Payment").
    # Required (422 ``acknowledgement_required``) like the other two; the switch
    # exists only so an embed that predates the payment wording can be kept
    # booking while it is updated.
    APPOINTNOW_REQUIRE_PAYMENT_ACK: bool = True
    # AN-27: payment-required confirmation flow. A link's life (Stripe Checkout
    # accepts 30 min .. 24 h) is also how long the slot stays soft-held while the
    # patient pays.
    APPOINTNOW_PAYMENT_CURRENCY: str = "usd"
    APPOINTNOW_PAYMENT_LINK_TTL_MINUTES: int = 1440
    # Where Checkout sends the patient afterwards. ``{office_code}``,
    # ``{request_id}`` and ``{result}`` (success|cancel) are substituted.
    APPOINTNOW_PAYMENT_RETURN_URL: str | None = None

    # ── Stripe (AppointNow payment links, AN-27) ─────────────────────────────
    # Unset => no hosted links: the request still moves to ``awaiting_payment``
    # with provider ``manual`` and staff record the payment they took by phone /
    # terminal (``…/mark-paid``). The webhook refuses everything without its
    # secret — never accepted unsigned.
    STRIPE_SECRET_KEY: str | None = None           # SECRET
    STRIPE_WEBHOOK_SECRET: str | None = None       # SECRET (whsec_…)
    STRIPE_API_BASE_URL: str = "https://api.stripe.com"
    STRIPE_TIMEOUT_SECONDS: int = 15
    STRIPE_WEBHOOK_TOLERANCE_SECONDS: int = 300

    # ── Jira (Help Center → support tickets, HELP-1/2/3) ─────────────────────
    # The server holds the Jira secret; the browser never sees it. When
    # JIRA_BASE_URL + JIRA_EMAIL + JIRA_API_TOKEN are all set, support tickets are
    # mirrored to Jira Cloud (REST v3). Leave any of them unset to stay in the
    # zero-config "local" mode (tickets persist with a LOCAL-<id> key, no outbound
    # call) so dev/tests work without Atlassian creds.
    JIRA_BASE_URL: str | None = None            # e.g. https://your-site.atlassian.net
    JIRA_EMAIL: str | None = None               # Atlassian account email (Basic-auth user)
    JIRA_API_TOKEN: str | None = None           # Atlassian API token (the SECRET)
    # Default project the issue is filed in when the FE omits project_key.
    JIRA_PROJECT_KEY: str = "SUP"
    # Fallbacks when the FE omits issue_type / priority.
    JIRA_DEFAULT_ISSUE_TYPE: str = "Bug"
    JIRA_DEFAULT_PRIORITY: str = "Medium"
    # FE issue-type name → Jira issue-type name, for projects that don't have every
    # FE type (e.g. a team-managed board with no "Support"/"Improvement"/"New
    # Feature"). JSON object in env, e.g.
    #   JIRA_ISSUE_TYPE_MAP={"Support":"Task","Improvement":"Story","New Feature":"Story"}
    # Unmapped names pass through unchanged; a create that still 400s on issuetype
    # falls back to JIRA_DEFAULT_ISSUE_TYPE so a ticket is never lost.
    JIRA_ISSUE_TYPE_MAP: dict[str, str] = Field(default_factory=dict)
    # Many Jira projects don't expose the Priority field on the create screen —
    # sending it then 400s the whole create. Set false to omit it.
    JIRA_INCLUDE_PRIORITY: bool = True
    # Optional: file every issue as this Atlassian accountId (a single service
    # account). When unset, Jira uses the token owner as reporter; the real
    # end-user is always captured in the issue's Environment block regardless.
    JIRA_REPORTER_ACCOUNT_ID: str | None = None
    # When true, "My Tickets" (HELP-2) refreshes each Jira-backed ticket's live
    # status on read and persists the mapped Open|In Progress|Done value.
    JIRA_STATUS_SYNC: bool = True
    # Per-call timeout for the outbound Atlassian REST calls.
    JIRA_TIMEOUT_SECONDS: int = 15

    # ── RingCentral SMS (replaces Twilio; Patient -> Messages; SMS-1/2/7/8) ───
    # JWT auth flow (verified live 2026-10-01): the server exchanges
    # RC_USER_JWT for a short-lived (1h) access token at POST
    # /restapi/oauth/token, cached and re-exchanged on expiry. JWT auth issues
    # no refresh_token — there is nothing to rotate besides the JWT itself.
    # When RC_APP_CLIENT_ID/_SECRET/RC_USER_JWT aren't all set, the gateway
    # runs in "log only" mode: sends persist as ``queued`` and nothing reaches
    # a carrier.
    RC_APP_CLIENT_ID: str | None = None
    RC_APP_CLIENT_SECRET: str | None = None     # SECRET
    RC_USER_JWT: str | None = None              # SECRET — long-lived; see ringcentral_client.py
    RC_SERVER_URL: str = "https://platform.ringcentral.com"
    RC_TIMEOUT_SECONDS: int = 15
    # Tenant/office rows (account_communications / office_phone_assignments)
    # override this platform default (SMS-7 resolution order). Must be a
    # number with the "SmsSender" feature on this RingCentral account (TCR
    # campaign registration required — GET .../extension/~/phone-number).
    # RingCentral has no Messaging-Service-style pool/sticky-sender concept:
    # a send always goes from one specific number.
    RC_DEFAULT_FROM: str | None = None
    # SMS-2 inbound/status delivery: RingCentral uses a Subscription resource
    # (POST /restapi/v1.0/subscription, eventFilters=[.../message-store]),
    # not a fixed per-number callback URL like Twilio's StatusCallback.
    # Subscriptions expire and must be renewed (see sms_service.
    # ensure_subscription, run from the same scheduler as the SMS-9
    # reminders job + POST /sms/maintenance/run + app start-up). WebHook
    # subscriptions may live up to 315360000 s (10 years, rc-platform.yml
    # UpdateSubscriptionRequest.expiresIn); 30 days keeps a dead URL from
    # lingering. Renewal fires once only RC_SUBSCRIPTION_RENEW_BEFORE_SECONDS
    # of that remains.
    RC_SUBSCRIPTION_EXPIRES_IN_SECONDS: int = 2592000
    RC_SUBSCRIPTION_RENEW_BEFORE_SECONDS: int = 604800
    # RingCentral's subscription-creation handshake (a "Validation-Token"
    # header we must echo back) only proves the URL is reachable and under
    # our control at creation/renewal time — it is not confirmed to be a
    # per-delivery signature the way Twilio's X-Twilio-Signature is (nothing
    # in RC's docs describes one). The real, ongoing trust boundary is this
    # secret, embedded in the webhook URL we register: a request missing or
    # mismatching it is rejected before anything is read. Only ever unset
    # for local tunnel testing.
    RC_WEBHOOK_SECRET: str | None = None
    # RC-BE-3: registered as deliveryMode.verificationToken on every
    # subscription; RingCentral echoes it in a ``Verification-Token`` header
    # on each delivery and the webhook rejects a mismatch. Unset → derived
    # from RC_WEBHOOK_SECRET (see ringcentral_client.webhook_verification_token).
    RC_WEBHOOK_VERIFICATION_TOKEN: str | None = None   # SECRET
    # RC-BE-1: the message-store feed carries no status, so outbound rows still
    # ``queued``/``sent`` are read back from RingCentral (GET message-store/{id},
    # usage group Light). Rows older than this are left alone (many carriers
    # never send a delivery receipt); at most this many are read per pass.
    RC_STATUS_SWEEP_MAX_AGE_HOURS: int = 24
    RC_STATUS_SWEEP_LIMIT: int = 20
    # RC-BE-2: create/renew the webhook subscription when the app starts.
    RC_ENSURE_SUBSCRIPTION_ON_STARTUP: bool = True
    # SMS-8: per-tenant outbound throttle. Redis-backed; disabled when Redis
    # is off.
    SMS_RATE_LIMIT_PER_MINUTE: int = 60
    # SMS-2: an inbound text within this window of an unanswered outbound one is
    # stored as *its reply* (legacy row shape) rather than a stand-alone row.
    SMS_REPLY_WINDOW_HOURS: int = 72
    # SMS-2 step 3: optional auto-reply text on a recognised confirmation
    # keyword, sent as its own outbound message (RingCentral has no TwiML-style
    # synchronous auto-reply — unlike Twilio, this is a real second API call,
    # not a response body). Empty = no auto-reply sent.
    SMS_CONFIRMATION_AUTO_REPLY: str | None = None
    # SMS-9: a reminder whose send-by moment is older than this is skipped
    # rather than blasted late after an outage.
    SMS_REMINDER_CATCHUP_HOURS: int = 6
    # SMS-AUTO-1: platform default for "a NO reply cancels the appointment"
    # when neither the office (offices.sms_auto_cancel_on_no) nor the tenant
    # (account_communications.sms_auto_cancel_on_no) says otherwise.
    SMS_AUTO_CANCEL_ON_NO: bool = True
    # SMS-AUTO-3: a YES/NO/R to a text with no appointment_id acts on the
    # patient's *single* upcoming appointment starting within this many days;
    # zero or several candidates → needs_attention, never a guess.
    SMS_REPLY_FALLBACK_DAYS: int = 7

    # ── PROC-7c: supporting-records readiness ───────────────────────────────
    # A perio chart older than this (months, counted back from the date of
    # service) no longer satisfies ``requires_perio_chart``. None = any dated
    # exam on/before the DOS counts. Overridable per call (?perio_max_age_months=).
    SUPPORTING_RECORDS_PERIO_MAX_AGE_MONTHS: int | None = None
    # When true, ``POST /insurance-claims/{id}/submit`` is a 422
    # ``supporting_records_missing`` while any procedure on the claim still
    # lacks a required record (``allow_missing_records`` overrides per call).
    # False turns the check into report-only (the readiness endpoints still work).
    SUPPORTING_RECORDS_ENFORCE_ON_SUBMIT: bool = True
    # SMS-10: retention for message bodies (None = keep). Enforced by
    # ``scripts/purge_sms_messages.py``, never by a request path.
    SMS_RETENTION_DAYS: int | None = None

    # ── Pricing hierarchy (docs/pricing/pricing_hierarchy_architecture.md) ───
    # The tiered, date-aware fee resolver. **Off by default through R1/R2**: the
    # pointers it walks (office UCR / office default / patient list / carrier
    # assignments) are backfilled from the Denticon export by
    # ``scripts/backfill_pricing_hierarchy.py``, and until that has run and been
    # reviewed the only tier with data is the pair of legacy practice-wide
    # assignment rows. Switching this on before the backfill would silently
    # re-price every charge. With it off, ``resolve_procedure_fee`` keeps its
    # previous order and the new columns are written but not yet consulted.
    PRICING_ENGINE_V2: bool = True
    # TX-MAX-1: a treatment-plan item create / re-price / re-order / delete
    # re-nets the whole plan (deductible once, annual max across the lines) in
    # the same request. Ops kill switch; only acts while PRICING_ENGINE_V2 is on.
    TX_PLAN_AUTO_RENET: bool = True
    # A charge whose code no reachable fee schedule prices. The per-office
    # ``offices.unpriced_charge_policy`` wins; this is the fallback when an office
    # has not chosen. ``flag`` posts at 0.00 and records it as unpriced (plus a
    # pricing-health finding); ``refuse`` is a 422. ``flag`` is the default because
    # 206 codes on real historical charges are priced by no schedule at all, so
    # refusing on day one would stop charge entry at the chair.
    PRICING_UNPRICED_POLICY: str = "flag"

    # ── SendGrid e-mail (EMAIL-1) ────────────────────────────────────────────
    SENDGRID_API_KEY: str | None = None          # SECRET
    SENDGRID_FROM_EMAIL: str | None = None       # verified sender
    SENDGRID_FROM_NAME: str | None = None
    # Event-webhook signature verification (ECDSA public key from the SendGrid
    # console). When unset, the webhook is accepted unsigned only if
    # SENDGRID_WEBHOOK_VALIDATE is false.
    SENDGRID_WEBHOOK_PUBLIC_KEY: str | None = None
    SENDGRID_WEBHOOK_VALIDATE: bool = True
    SENDGRID_TIMEOUT_SECONDS: int = 15
    SENDGRID_API_BASE_URL: str = "https://api.sendgrid.com"

    # ── Office scope (OFF-SCOPE-1/2/11) ──────────────────────────────────────
    # The office is the user's working context, not a security fence (the tenant
    # is the fence). When enforced, a caller may not target an office outside
    # their ``user_offices`` (403 ``office_not_assigned``) and an operational
    # day-data list with no office target narrows to their assigned offices.
    # A caller holding ``offices:view_all`` or with zero assignments is never
    # narrowed or blocked (migration safety valve). A kill switch for ops.
    OFFICE_SCOPE_ENFORCED: bool = True
    # OFF-SCOPE-11: require ``office_id`` on point-of-service creates (payments,
    # adjustments, claims, notes, prescriptions, recalls, treatment plans, sms,
    # time clock, …). Off by default: it fires for *every* caller regardless of
    # privilege (a record must say where it happened), so turning it on before
    # the frontend always supplies an office (body value or ``X-Office-ID``)
    # would 422 legitimate creates. The default write-stamp from ``X-Office-ID``
    # applies whether or not this is on.
    OFFICE_REQUIRE_POS_OFFICE: bool = False
    # OFF-QA-7: staff appointment create/move into a closed slot (office closed
    # that weekday, outside hours, over lunch, closing holiday) is a 409
    # ``office_closed`` unless ``allow_outside_office_hours``. Hours only bind an
    # office that has *saved* its weekly schedule. Kill switch for ops.
    OFFICE_HOURS_ENFORCED: bool = True

    # ── Reports & Analytics engine (docs/reports/module-plan 02 §12.4) ───────
    # The public engine routers are ALWAYS mounted so the OpenAPI document (and
    # the generated Orval client) is identical in every environment; while this
    # flag is off a router-level dependency answers 404 ``reports_engine_disabled``.
    REPORTS_ENGINE_ENABLED: bool = False
    # ``api`` (public service) | ``report_worker`` (internal routes only) | ``all``
    # (both in one process — accepted only when ENV = dev; refused at start-up
    # elsewhere because internal routes would sit on the unauthenticated API).
    SERVICE_ROLE: Literal["api", "report_worker", "all"] = "api"
    # Artifact storage: unset resolves to ``local`` under ENV = dev, else ``gcs``.
    REPORT_STORAGE_BACKEND: Literal["local", "gcs"] | None = None
    # Reports bucket; falls back to GCS_BUCKET_DOCUMENTS until ENG-46 (P2).
    GCS_BUCKET_REPORTS: str | None = None
    # ENG-56: client slug prefixed to Redis Pub/Sub channel names so services of
    # different clients sharing one Redis instance never see each other's
    # envelopes. Empty keeps today's channel names (msg:{tenant}:{user}).
    REDIS_NAMESPACE: str = ""
    # SEC-05 / BD-01: the engine's office rule is strict — a user with zero
    # ``user_offices`` rows gets no office data in reports (unlike the rest of the
    # app). True restores tenant-wide access for such users on a client whose
    # assignments are not set up yet (shadow window only, 08 §4.1 S-4).
    REPORT_UNGATED_OFFICE_ACCESS: bool = False

    # ── Logging ────────────────────────────────────────────────────────────
    LOG_LEVEL: str = "INFO"
    LOG_JSON: bool = False

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def _split_cors(cls, v: object) -> object:
        if isinstance(v, str):
            v = [o.strip() for o in v.split(",") if o.strip()]
        if isinstance(v, list):
            # Security: we always send `allow_credentials=True`. Starlette then
            # special-cases a `"*"` origin by reflecting *whatever* Origin the
            # request carried — effectively "allow any origin with credentials"
            # (a CSRF / data-exposure risk). Strip wildcards so only the explicit
            # allow-list + CORS_ORIGIN_REGEX can ever match. This neutralises a
            # stale `CORS_ORIGINS=*` env var without needing a redeploy env edit.
            cleaned = [o.strip() for o in v if isinstance(o, str) and o.strip() and o.strip() != "*"]
            if len(cleaned) != len([o for o in v if str(o).strip()]):
                _log.warning(
                    "CORS_ORIGINS contained a '*' wildcard; ignoring it because "
                    "allow_credentials is enabled. Use an explicit allow-list "
                    "(and CORS_ORIGIN_REGEX for per-deploy origins) instead."
                )
            return cleaned
        return v

    @model_validator(mode="after")
    def _service_role_guard(self) -> Settings:
        # ENG-01 fail-closed: SERVICE_ROLE=all would mount the worker-only
        # /internal/reports/* routes on the public, unauthenticated API service.
        if self.SERVICE_ROLE == "all" and self.ENV != "dev":
            raise ValueError("SERVICE_ROLE=all is accepted only when ENV=dev")
        return self

    @property
    def report_storage_backend(self) -> str:
        """Resolved artifact storage backend (02 §7.5)."""
        if self.REPORT_STORAGE_BACKEND:
            return self.REPORT_STORAGE_BACKEND
        return "local" if self.ENV == "dev" else "gcs"

    @property
    def report_bucket(self) -> str | None:
        return self.GCS_BUCKET_REPORTS or self.GCS_BUCKET_DOCUMENTS

    @computed_field  # type: ignore[prop-decorator]
    @property
    def sqlalchemy_database_uri(self) -> str:
        if self.DATABASE_URL:
            return self.DATABASE_URL
        password = quote_plus(self.DB_PASSWORD)
        return (
            f"postgresql+psycopg2://{self.DB_USER}:{password}"
            f"@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}"
        )

    @property
    def is_prod(self) -> bool:
        return self.ENV == "prod"


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
