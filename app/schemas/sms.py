"""SMS / e-mail DTOs (Patient -> Messages, SMS/Email log; SMS-1…9, EMAIL-1).

The ``SmsMessageRead`` the generic ``/sms-messages`` resource returns is built
from the ORM model (so every SMS-3 column is on the wire automatically) and
specialised with the SMS-6 denormalised names.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, Field

from app.db.models import EmailMessage, SmsMessage, SmsTemplate
from app.schemas.factory import build_schemas
from app.schemas.messaging import UtcDateTime

# ── sms_messages ─────────────────────────────────────────────────────────────
# SMS-AUTO-4: the reply/action vocabularies are published as enums so Orval
# generates them. Values are stable (they mirror sms_service.REPLY_INTENTS /
# ACTIONS_TAKEN — a test pins the two together).
ReplyIntent = Literal["confirm", "reschedule", "cancel", "stop", "start", "help", "other"]
ActionTaken = Literal["appointment_confirmed", "appointment_cancelled", "added_to_call_list",
                      "opted_out", "opted_in", "none"]
_INTENT_ALIASES = {"decline": "cancel", "opt_out": "stop", "opt_in": "start"}
_INTENTS = set(ReplyIntent.__args__)  # type: ignore[attr-defined]
_ACTIONS = set(ActionTaken.__args__)  # type: ignore[attr-defined]


def _fold_intent(value: Any) -> Any:  # noqa: ANN401
    """Write side: accept the documented SMS-3 spellings (decline/opt_out/opt_in)."""
    if isinstance(value, str):
        v = value.strip().lower()
        return _INTENT_ALIASES.get(v, v) or None
    return value


def _read_intent(value: Any) -> Any:  # noqa: ANN401
    """Read side never 500s on a stored value outside the enum."""
    v = _fold_intent(value)
    return v if v is None or v in _INTENTS else "other"


def _fold_action(value: Any) -> Any:  # noqa: ANN401
    if isinstance(value, str):
        return value.strip().lower() or None
    return value


def _read_action(value: Any) -> Any:  # noqa: ANN401
    v = _fold_action(value)
    return v if v is None or v in _ACTIONS else None


_WriteIntent = Annotated[ReplyIntent | None, BeforeValidator(_fold_intent)]
_WriteAction = Annotated[ActionTaken | None, BeforeValidator(_fold_action)]

_SERVER_OWNED = ("twilio_sid", "reply_twilio_sid", "inbound_payload_hash",
                 "status_payload_hash", "updated_at", "action_taken_by")
_SmsCreate, _SmsUpdate, _SmsRead = build_schemas(
    SmsMessage, "SmsMessage",
    create_exclude=_SERVER_OWNED,
    update_exclude=(*_SERVER_OWNED, "tenant_id", "created_by"),
)


class SmsMessageCreate(_SmsCreate):  # type: ignore[valid-type, misc]
    reply_intent: _WriteIntent = None
    action_taken: _WriteAction = None


class SmsMessageUpdate(_SmsUpdate):  # type: ignore[valid-type, misc]
    """SMS-AUTO-2: staff (or the FE stopgap) record what was done with a reply
    by PATCHing ``action_taken`` (+ optional ``action_taken_at`` /
    ``action_appointment_id``); the server stamps ``action_taken_by`` and, unless
    ``needs_attention`` is sent, takes the reply out of the attention queue."""

    reply_intent: _WriteIntent = None
    action_taken: _WriteAction = None


class SmsMessageRead(_SmsRead):  # type: ignore[valid-type, misc]
    """SMS-6: denormalised so the inbox never fans out per row."""

    reply_intent: Annotated[ReplyIntent | None, BeforeValidator(_read_intent)] = None
    action_taken: Annotated[ActionTaken | None, BeforeValidator(_read_action)] = Field(
        None, description=(
            "SMS-AUTO-2: what was done with the reply. NULL = nothing yet (show the "
            "manual actions); 'none' = reviewed, deliberately no action."))
    action_taken_by_name: str | None = None

    patient_first_name: str | None = None
    patient_last_name: str | None = None
    patient_name: str | None = None
    patient_chart_no: str | None = None
    office_name: str | None = None
    template_name: str | None = None
    created_by_name: str | None = None


# ── sms_templates (SMS-5) ────────────────────────────────────────────────────
SmsTemplateCreate, SmsTemplateUpdate, SmsTemplateRead = build_schemas(
    SmsTemplate, "SmsTemplate",
    create_exclude=("created_by", "updated_by"),
    update_exclude=("tenant_id", "created_by", "updated_by"),
)

# ── email_messages (EMAIL-1) ─────────────────────────────────────────────────
EmailMessageCreate, EmailMessageUpdate, EmailMessageRead = build_schemas(
    EmailMessage, "EmailMessage",
    create_exclude=("provider_message_id", "status_payload_hash", "updated_at"),
    update_exclude=("provider_message_id", "status_payload_hash", "updated_at",
                    "tenant_id", "created_by"),
)


# ── SMS-1 send gateway ───────────────────────────────────────────────────────
class SmsSendRequest(BaseModel):
    patient_id: int
    office_id: int | None = None
    appointment_id: str | None = None
    to_phone: str = Field(..., description="E.164 (+1…); US 10-digit numbers are normalised")
    body: str = Field(..., min_length=1, max_length=1600)
    message_type: str = Field("manual", description="manual|appointment_reminder|appointment_confirmation|recall|balance|other")
    client_id: str | None = Field(None, max_length=40, description="Idempotency key — the same value never sends twice")
    template_id: int | None = None
    override_consent: bool = Field(
        False, description="SMS-8: required to send a *manual* text to a patient with no_auto_sms")


class SmsSubscriptionHealth(BaseModel):
    """The RingCentral webhook subscription that delivers replies and
    status changes (RC-BE-2)."""

    status: str = Field(..., description=(
        "not_configured | no_webhook_url | missing | outdated | expired | error | active"))
    subscription_id: str | None = None
    expires_at: UtcDateTime | None = None
    last_renewed_at: UtcDateTime | None = None
    last_event_at: UtcDateTime | None = Field(
        None, description="Last authenticated webhook delivery")
    event_filters: list[str] = Field(default_factory=list)
    verification_token: bool = Field(
        ..., description="A per-delivery verification token is registered")
    last_error: str | None = None


class SmsGatewayStatus(BaseModel):
    configured: bool
    mode: str = Field(..., description="live | log_only")
    webhook_validation: bool
    webhook_signing_ready: bool
    status_callback_url: str | None = None
    messaging_service_configured: bool
    quiet_hours: dict | None = None
    reminders_enabled: bool | None = None
    provider: str = Field("ringcentral", description="SMS provider behind the gateway")
    subscription: SmsSubscriptionHealth | None = None
    reply_keywords: dict[str, list[str]] = Field(
        default_factory=dict, description=(
            "SMS-AUTO-5: intent -> keywords the webhook classifies on "
            "(intents use the reply_intent vocabulary)"))
    reply_keyword_match: dict[str, str] = Field(
        default_factory=dict, description="intent -> first_word | whole_body")
    reply_fallback_days: int | None = Field(
        None, description=(
            "SMS-AUTO-3: a reply to a text with no appointment acts on the patient's single "
            "upcoming appointment within this many days"))
    auto_cancel_on_no: bool | None = Field(
        None, description="SMS-AUTO-1: a NO reply cancels the upcoming appointment (tenant default)")
    auto_cancel_on_no_offices: dict[str, bool] = Field(
        default_factory=dict, description="Per-office overrides of auto_cancel_on_no (office id -> value)")


class SmsSubscriptionEnsureResult(BaseModel):
    status: str = Field(..., description=(
        "not_configured | no_webhook_url | current | renewed | created | in_progress | error"))
    subscription_id: str | None = None
    expires_at: str | None = None
    message: str | None = None
    error_code: str | None = None


class SmsStatusSweepResult(BaseModel):
    status: str = Field(..., description="ok | not_configured | rate_limited")
    checked: int = 0
    updated: int = 0
    errors: int = 0
    retry_after: int | None = None


class SmsMaintenanceResult(BaseModel):
    subscription: SmsSubscriptionEnsureResult
    status_sweep: SmsStatusSweepResult


class SmsSenderResolution(BaseModel):
    office_id: int | None
    from_phone: str | None
    messaging_service_sid: str | None
    source: str = Field(..., description="office_specific|multi_office_shared|tenant_default|platform_default|none")


# ── SMS-5 render ─────────────────────────────────────────────────────────────
class SmsRenderRequest(BaseModel):
    patient_id: int
    body: str | None = Field(None, description="Raw body with {{merge_fields}}; or pass template_id")
    template_id: int | None = None
    appointment_id: str | None = None
    office_id: int | None = None


class SmsRenderResult(BaseModel):
    body: str
    unresolved_fields: list[str]
    context: dict[str, str]
    template_id: int | None = None
    message_type: str | None = None
    length: int
    segments: int


# ── SMS-6 inbox ──────────────────────────────────────────────────────────────
class SmsInboxOfficeSummary(BaseModel):
    office_id: int | None
    office_name: str | None
    unread_replies: int
    needs_attention: int
    unmatched: int
    failed: int


class SmsInboxSummary(BaseModel):
    unread_replies: int
    needs_attention: int
    unmatched: int
    failed: int
    offices: list[SmsInboxOfficeSummary]


class SmsMarkReadRequest(BaseModel):
    patient_id: int | None = None
    office_id: int | None = None


class SmsMarkReadResult(BaseModel):
    updated: int


# ── SMS-9 reminders ──────────────────────────────────────────────────────────
class SmsReminderRunRequest(BaseModel):
    dry_run: bool = False


class SmsReminderRunResult(BaseModel):
    tenants: int
    scanned: int
    sent: int
    failed: int
    skipped: dict[str, int]
    dry_run: bool
    items: list[dict]


# ── metadata ─────────────────────────────────────────────────────────────────
class SmsMetadata(BaseModel):
    message_types: list[str]
    sendable_message_types: list[str]
    send_statuses: list[str]
    reply_intents: list[str]
    reply_intent_aliases: dict[str, str]
    actions_taken: list[str]
    reply_keywords: dict[str, list[str]]
    reply_keyword_match: dict[str, str]
    directions: list[str]
    merge_fields: list[str]
    max_body_length: int
    stop_keywords: list[str]
    start_keywords: list[str]
    reply_window_hours: int
    default_reminder_body: str
    default_reminder_lead_hours: list[int]


# ── EMAIL-1 ──────────────────────────────────────────────────────────────────
class EmailSendRequest(BaseModel):
    patient_id: int
    office_id: int | None = None
    appointment_id: str | None = None
    to_email: str | None = Field(None, description="Defaults to the patient's e-mail")
    subject: str = Field(..., min_length=1, max_length=500)
    body_html: str | None = None
    body_text: str | None = None
    message_type: str = "manual"
    client_id: str | None = Field(None, max_length=40)
    override_consent: bool = False


class EmailGatewayStatus(BaseModel):
    configured: bool
    mode: str
    provider: str | None = None
    from_email: str | None = None
    webhook_validation: bool
    webhook_signing_ready: bool


class EmailMetadata(BaseModel):
    message_types: list[str]
    send_statuses: list[str]


class WebhookAck(BaseModel):
    ok: bool
    applied: int = 0


__all__ = [
    "SmsMessageCreate", "SmsMessageUpdate", "SmsMessageRead",
    "SmsTemplateCreate", "SmsTemplateUpdate", "SmsTemplateRead",
    "EmailMessageCreate", "EmailMessageUpdate", "EmailMessageRead",
    "SmsSendRequest", "SmsGatewayStatus", "SmsSenderResolution",
    "SmsRenderRequest", "SmsRenderResult", "SmsInboxSummary", "SmsInboxOfficeSummary",
    "SmsMarkReadRequest", "SmsMarkReadResult", "SmsReminderRunRequest", "SmsReminderRunResult",
    "SmsMetadata", "EmailSendRequest", "EmailGatewayStatus", "EmailMetadata", "WebhookAck",
    "date",
]
