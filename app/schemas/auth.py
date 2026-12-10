"""Auth request/response schemas."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from app.schemas.common import ORMModel
from app.core.datetimes import UtcDatetime


class LoginRequest(BaseModel):
    username: str = Field(..., description="Username or email", examples=["jdoe"])
    password: str = Field(..., examples=["s3cret"])


class RefreshRequest(BaseModel):
    refresh_token: str


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = Field(..., description="Access-token lifetime in seconds")
    # Session policy — the client drives automatic logoff from these, so the
    # values live server-side and change without a frontend release.
    idle_timeout_seconds: int = Field(
        ..., description="Sign the user out after this much inactivity (HIPAA automatic logoff)"
    )
    idle_warning_seconds: int = Field(
        ..., description="Show the 'still there?' warning this long before the idle logout"
    )
    session_expires_at: UtcDatetime = Field(
        ..., description="Absolute end of this login session; refresh is refused after it"
    )


class UserRead(ORMModel):
    id: int
    tenant_id: int
    email: str
    username: str
    first_name: str | None = None
    last_name: str | None = None
    phone: str | None = None
    role: str
    patient_access_level: str | None = None
    is_active: bool
    must_change_password: bool
    last_login_at: UtcDatetime | None = None
    # Authentication module (login dev-report §3): legacy onboarding state.
    is_legacy_user: bool = False
    legacy_activation_completed: bool = False
    password_created_at: UtcDatetime | None = None
    # Security -> Users (users_missing_fields dev-report): structural gaps 1-5.
    short_id: str | None = None
    report_access_provider_id: str | None = None
    custom_1: str | None = None
    custom_2: str | None = None
    signature_data: str | None = None
    image_url: str | None = None
    # OFF-SCOPE-3: last-selected working office + persistent default patient.
    current_office_id: int | None = None
    last_patient_id: int | None = None
    # Audit Information panel (users dev-report gap #8): created/updated actors.
    created_at: UtcDatetime
    created_by: int | None = None
    updated_at: UtcDatetime | None = None
    updated_by: int | None = None
    # Resolved display names for the *_by actor ids (None when unresolved).
    created_by_name: str | None = None
    updated_by_name: str | None = None


class SignupRequest(BaseModel):
    """Self-service registration: provisions a NEW tenant + its admin user.

    Deliberately does NOT inject users into an existing tenant (the security gate
    flagged in the plan). Joining an existing practice stays invite-only via
    ``POST /users``.
    """

    practice_name: str = Field(..., examples=["Bright Smiles Dental"])
    practice_code: str = Field(..., min_length=2, max_length=80, examples=["bright-smiles"])
    email: str = Field(..., examples=["owner@brightsmiles.com"])
    username: str = Field(..., min_length=3, max_length=50, examples=["owner"])
    password: str = Field(..., min_length=8)
    first_name: str | None = None
    last_name: str | None = None


class OfficeAssignment(BaseModel):
    office_id: int
    name: str | None = None
    office_code: str | None = None
    is_primary: bool = False
    # OFF-SCOPE-10: the switcher needs these without a second /offices fetch —
    # short_id for the compact chip, is_active to grey a retired office out,
    # office_group_id for regional grouping, timezone for the office's "today".
    short_id: str | None = None
    is_active: bool = True
    office_group_id: int | None = None
    timezone: str | None = None


class TenantBrief(ORMModel):
    id: int
    name: str
    code: str


class MeFull(BaseModel):
    """Composed identity context: the user + their tenant + assigned offices."""

    user: UserRead
    tenant: TenantBrief | None = None
    offices: list[OfficeAssignment] = []
    # PDP-1: persistent default patient, validated (null if missing/archived/cross-tenant),
    # so the session restores it without an extra round-trip.
    last_patient_id: int | None = None
    # OFF-SCOPE-3: the caller's remembered working office (validated: null if it
    # is no longer one of their assignments), so the switcher restores across
    # devices. Defaults to the primary assignment when none was stored.
    current_office_id: int | None = None
    # MP-7: the provider row linked to this user (My Schedule scoping); null if none.
    provider_id: str | None = None
    # EDIT-PLAN-5: the caller's effective right codes (union over their active
    # groups). ``permissions_enforced`` is False for a user in no group — the
    # server treats them as ungated (role-only) and the UI should too; an
    # admin / super_admin holds every code and lists the full catalog here.
    permissions: list[str] = Field(default_factory=list)
    permissions_enforced: bool = False
    groups: list[str] = Field(default_factory=list)
    # PWD-RBAC-2: may this caller reset *another* user's password (Security ->
    # Users -> Edit -> Reset Password)? Server-owned so the FE stops hard-coding
    # the role list. Their own password is always My Page -> change-password.
    can_reset_user_passwords: bool = False


# ── Persistent default patient (PDP-1/2) ─────────────────────────────────────
class LastPatientRead(BaseModel):
    patient_id: int | None = None


class LastPatientUpdate(BaseModel):
    patient_id: int | None = Field(None, description="Patient to set as default; null clears it")


# ── Forgot / reset password (login dev-report §2.1–2.3) ──────────────────────
class MessageResponse(BaseModel):
    message: str = Field(..., examples=["If the account exists, a reset link was sent."])


class ForgotPasswordRequest(BaseModel):
    email: str = Field(..., examples=["jdoe@practice.com"])


class ResetTokenValidateRequest(BaseModel):
    token: str


class ResetTokenValidateResponse(BaseModel):
    valid: bool
    email: str | None = Field(None, description="Account email, for display when valid")


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str = Field(..., min_length=8)


# ── Legacy activation (login dev-report §2.4–2.5) ────────────────────────────
class LegacyVerifyRequest(BaseModel):
    username_or_email: str


class LegacyVerifyResponse(BaseModel):
    eligible: bool
    legacy_activation_completed: bool = False
    verification_method: str | None = Field(
        None, description='One of "email" | "otp" | "magic_link"'
    )
    masked_email: str | None = None
    activation_token: str | None = Field(None, description="Returned only when eligible")


class LegacyCreatePasswordRequest(BaseModel):
    username_or_email: str
    new_password: str = Field(..., min_length=8)
    activation_token: str


class PasswordPolicyRule(BaseModel):
    code: str
    label: str


class PasswordPolicy(BaseModel):
    """PWD-RBAC-3: the complexity policy every password write enforces."""

    enforced: bool
    min_length: int
    rules: list[PasswordPolicyRule]
