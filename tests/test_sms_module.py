"""Patient SMS (RingCentral) module — SMS-1…10 + EMAIL-1 (docs/sms/SMS_BACKEND_DEVREPORT.md)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest

from app.core.config import settings
from app.db.models import (
    AccountCommunications,
    Appointment,
    Office,
    OfficePhoneAssignment,
    Patient,
    Provider,
    SmsMessage,
)
from app.integrations import ringcentral_client
from app.integrations.ringcentral_client import RingCentralError
from app.services import sms_service
from app.services.sms_phone import normalize_e164, phone_variants

# Secret unset by default (settings.RC_WEBHOOK_SECRET), so any path segment
# works here — mirrors the old TWILIO_WEBHOOK_VALIDATE=False test posture.
# One URL for both directions now (RingCentral delivers inbound + status
# through the same message-store Subscription feed).
WEBHOOK_URL = "http://testserver/api/v1/sms/webhooks/ringcentral/test-secret"
OFFICE_NUMBER = "+14125550100"
PATIENT_CELL = "(210) 793-6174"          # legacy storage spelling
PATIENT_E164 = "+12107936174"


def _inbound_event(message_id, *, body, from_phone=PATIENT_E164, to_phone=OFFICE_NUMBER):
    """One RingCentral message-store notification body, inbound direction."""
    return {"body": {
        "id": message_id, "direction": "Inbound",
        "from": {"phoneNumber": from_phone}, "to": [{"phoneNumber": to_phone}],
        "subject": body, "messageStatus": "Received",
    }}


def _status_event(message_id, status_, *, error_code=None, error_message=None):
    """One RingCentral message-store notification body, outbound direction
    (a status change on a message we sent)."""
    event = {"id": message_id, "direction": "Outbound", "messageStatus": status_}
    if error_code is not None:
        event["errorCode"] = error_code
    if error_message is not None:
        event["errorMessage"] = error_message
    return {"body": event}


@pytest.fixture
def seed(db_session):
    tid = db_session._tenant_id
    office = Office(tenant_id=tid, office_code="SMSO", name="Moon Township", phone="(412) 555-0100",
                    timezone="America/New_York")
    db_session.add(office)
    db_session.commit()
    db_session.refresh(office)
    provider = Provider(id="PRV-S1", tenant_id=tid, office_id=office.id, name="Dr. Bell", title="Dr.")
    patient = Patient(tenant_id=tid, first_name="Yolanda", last_name="Diaz", chart_no="CH-S1",
                      cell_phone=PATIENT_CELL, home_office_id=office.id, email="yolanda@example.com")
    db_session.add_all([provider, patient])
    db_session.commit()
    db_session.refresh(patient)
    appt = Appointment(
        id="APPT-S1", patient_id=patient.id, provider_id="PRV-S1", office_id=office.id,
        date=date(2026, 9, 10), start_time=time(9, 30), end_time=time(10, 0), duration=30,
        status="Scheduled",
    )
    db_session.add(appt)
    db_session.add(OfficePhoneAssignment(tenant_id=tid, office_id=office.id,
                                         assignment_type="office_specific", phone_number=OFFICE_NUMBER))
    # Quiet hours are judged against the wall clock in the office timezone, so
    # the suite would fail every evening without an always-open window here.
    comm = AccountCommunications(tenant_id=tid, sms_quiet_hours_start=0, sms_quiet_hours_end=24)
    db_session.add(comm)
    db_session.commit()
    return {"office": office, "patient": patient, "appt": appt, "tid": tid, "comm": comm}


@pytest.fixture
def ringcentral_live(monkeypatch):
    """Configured RingCentral with the REST call stubbed out."""
    monkeypatch.setattr(settings, "RC_APP_CLIENT_ID", "rc-client-id")
    monkeypatch.setattr(settings, "RC_APP_CLIENT_SECRET", "rc-client-secret")
    monkeypatch.setattr(settings, "RC_USER_JWT", "rc-jwt")
    calls: list[dict] = []

    def fake_send(**kwargs):
        calls.append(kwargs)
        return {"id": len(calls), "status": "Queued", "num_segments": 1,
                "error_code": None, "error_message": None}

    monkeypatch.setattr(ringcentral_client, "send_message", fake_send)
    return calls


def _send_payload(seed, **over):
    body = {"patient_id": seed["patient"].id, "office_id": seed["office"].id,
            "appointment_id": "APPT-S1", "to_phone": PATIENT_E164,
            "body": "Hi Yolanda, see you Thursday.", "message_type": "manual",
            "client_id": "sms_abc123"}
    body.update(over)
    return body


# ── phone helpers ─────────────────────────────────────────────────────────────
def test_normalize_and_variants():
    assert normalize_e164("(210) 793-6174") == PATIENT_E164
    assert normalize_e164("12107936174") == PATIENT_E164
    assert normalize_e164(PATIENT_E164) == PATIENT_E164
    assert normalize_e164("12345") is None
    assert PATIENT_CELL in phone_variants(PATIENT_E164)
    assert "2107936174" in phone_variants(PATIENT_E164)


def test_infer_message_type():
    assert sms_service.infer_message_type("Reminder: your appointment is tomorrow", None) == "appointment_reminder"
    assert sms_service.infer_message_type("Please confirm your visit", None) == "appointment_confirmation"
    assert sms_service.infer_message_type("Your balance of $40 is due", None) == "balance"
    assert sms_service.infer_message_type(None, "ok thanks") == "inbound_reply"


# ── SMS-1: gateway ────────────────────────────────────────────────────────────
def test_send_probe_is_post_only_and_gateway_reports_log_only(client, seed):
    assert client.get("/api/v1/sms/send").status_code == 405  # FE probe: 405 == route exists
    r = client.get("/api/v1/sms/gateway")
    assert r.status_code == 200
    assert r.json()["configured"] is False and r.json()["mode"] == "log_only"
    assert r.json()["quiet_hours"] == {"start_hour": 0, "end_hour": 24}  # seed's always-open window


def test_send_persists_queued_in_log_only_mode(client, db_session, seed):
    r = client.post("/api/v1/sms/send", json=_send_payload(seed))
    assert r.status_code == 201, r.text
    row = r.json()
    assert row["send_status"] == "queued" and row["direction"] == "outbound"
    assert row["from_phone"] == OFFICE_NUMBER            # SMS-7: office_specific assignment
    assert row["sent_phone"] == PATIENT_E164 and row["sent_at"] is not None
    assert row["patient_name"] == "Yolanda Diaz" and row["office_name"] == "Moon Township"
    assert row["created_by"] == db_session._admin.id  # SMS-10
    assert row["client_id"] == "sms_abc123" and row["appointment_id"] == "APPT-S1"

    # Idempotent: same client_id → 409 carrying the existing row.
    r2 = client.post("/api/v1/sms/send", json=_send_payload(seed))
    assert r2.status_code == 409
    err = r2.json()["error"]
    assert err["code"] == "duplicate_client_id"
    assert err["details"]["sms_message"]["id"] == row["id"]
    # It also appears in the patient's log via the generic resource.
    lst = client.get(f"/api/v1/sms-messages?patient_id={seed['patient'].id}").json()
    assert lst["meta"]["total"] == 1


def test_send_validation(client, seed):
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, to_phone="123", client_id="c1"))
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_phone"
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, message_type="inbound_reply", client_id="c2"))
    assert r.status_code == 422 and r.json()["error"]["code"] == "sms_invalid_message_type"
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, patient_id=999999, client_id="c3"))
    assert r.status_code == 404


def test_sender_resolution_order(client, db_session, seed):
    r = client.get(f"/api/v1/sms/sender?office_id={seed['office'].id}").json()
    assert r["from_phone"] == OFFICE_NUMBER and r["source"] == "office_specific"
    # Another office with no assignment → tenant default → none.
    other = Office(tenant_id=seed["tid"], office_code="SMS2", name="Greentree")
    db_session.add(other)
    db_session.commit()
    r = client.get(f"/api/v1/sms/sender?office_id={other.id}").json()
    assert r["from_phone"] is None and r["source"] == "none"
    seed["comm"].sms_from_phone = "412-555-0199"
    db_session.commit()
    r = client.get(f"/api/v1/sms/sender?office_id={other.id}").json()
    assert r["from_phone"] == "+14125550199" and r["source"] == "tenant_default"
    # No RingCentral equivalent of Twilio's Messaging Service — always None now.
    assert r["messaging_service_sid"] is None


# ── SMS-8: consent + quiet hours ─────────────────────────────────────────────
def test_consent_enforced(client, db_session, seed):
    seed["patient"].no_auto_sms = True
    db_session.commit()
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, message_type="appointment_reminder", client_id="k1"))
    assert r.status_code == 400 and r.json()["error"]["code"] == "patient_opted_out"
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, message_type="manual", client_id="k2"))
    assert r.status_code == 400 and r.json()["error"]["code"] == "consent_override_required"
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, message_type="manual", client_id="k3",
                                                          override_consent=True))
    assert r.status_code == 201


def test_quiet_hours_refuse_automated_only(client, db_session, seed):
    seed["comm"].sms_quiet_hours_start = 0
    seed["comm"].sms_quiet_hours_end = 0  # empty window: always quiet
    db_session.commit()
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, message_type="recall", client_id="q1"))
    assert r.status_code == 422 and r.json()["error"]["code"] == "sms_quiet_hours"
    assert "next_allowed_at" in r.json()["error"]["details"]
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, message_type="manual", client_id="q2"))
    assert r.status_code == 201


def test_quiet_hours_window_math(seed):
    office = seed["office"]  # America/New_York
    comm = AccountCommunications(tenant_id=seed["tid"], sms_quiet_hours_start=8, sms_quiet_hours_end=21)
    # 02:00 UTC in September = 22:00 EDT → quiet; next allowed is 08:00 the next day.
    nxt = sms_service._quiet_hours_violation(comm, office, datetime(2026, 9, 10, 2, 0, tzinfo=UTC))
    assert nxt is not None and nxt.hour == 8 and nxt.date() == date(2026, 9, 10)
    # 15:00 UTC = 11:00 EDT → allowed.
    assert sms_service._quiet_hours_violation(comm, office, datetime(2026, 9, 10, 15, 0, tzinfo=UTC)) is None


# ── SMS-1 with RingCentral configured ─────────────────────────────────────────
def test_send_live_records_provider_id(client, db_session, seed, ringcentral_live):
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, client_id="live1"))
    assert r.status_code == 201, r.text
    assert r.json()["twilio_sid"] == "1" and r.json()["segments"] == 1
    assert ringcentral_live[0]["to"] == PATIENT_E164 and ringcentral_live[0]["from_phone"] == OFFICE_NUMBER
    assert client.get("/api/v1/sms/gateway").json()["mode"] == "live"


def test_send_live_rejection_persists_failed_and_502(client, db_session, seed, monkeypatch, ringcentral_live):
    def boom(**kwargs):
        raise RingCentralError("The 'to' number is not a valid phone number.",
                               error_code="MSG-101", status_code=400)

    monkeypatch.setattr(ringcentral_client, "send_message", boom)
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, client_id="bad1"))
    assert r.status_code == 502
    err = r.json()["error"]
    assert err["code"] == "ringcentral_error" and err["details"]["code"] == "MSG-101"
    row = db_session.get(SmsMessage, err["details"]["sms_message"]["id"])
    assert row.send_status == "failed" and row.error_code == "MSG-101"


# ── SMS-2: webhooks ──────────────────────────────────────────────────────────
def test_webhook_secret_enforced_when_configured(client, seed, monkeypatch):
    monkeypatch.setattr(settings, "RC_WEBHOOK_SECRET", "real-secret")
    event = _inbound_event("rc-in1", body="hello")
    r = client.post("http://testserver/api/v1/sms/webhooks/ringcentral/wrong-secret", json=event)
    assert r.status_code == 403 and r.json()["error"]["code"] == "ringcentral_webhook_secret_invalid"
    # RC-BE-3: with a secret set, every delivery must also carry the
    # verification token registered on the subscription (derived from it).
    good = "http://testserver/api/v1/sms/webhooks/ringcentral/real-secret"
    r = client.post(good, json=event)
    assert r.status_code == 403 and r.json()["error"]["code"] == "ringcentral_webhook_token_invalid"
    r = client.post(good, json=event, headers={"Verification-Token": "nope"})
    assert r.status_code == 403
    token = ringcentral_client.webhook_verification_token()
    assert token and token != "real-secret" and len(token) <= ringcentral_client.MAX_VERIFICATION_TOKEN_LENGTH
    r = client.post(good, json=event, headers={"Verification-Token": token})
    assert r.status_code == 200


def test_webhook_validation_token_handshake_echoed(client, seed, monkeypatch):
    """RingCentral's subscription-validation request: whatever Validation-Token
    it sends comes back unchanged (JSON content type) — but only on the URL
    carrying the right secret, so the route is no open echo service."""
    r = client.post(WEBHOOK_URL, headers={"Validation-Token": "rc-handshake-abc"})
    assert r.status_code == 200
    assert r.headers["Validation-Token"] == "rc-handshake-abc"
    assert r.headers["content-type"].startswith("application/json")
    monkeypatch.setattr(settings, "RC_WEBHOOK_SECRET", "real-secret")
    r = client.post(WEBHOOK_URL, headers={"Validation-Token": "rc-handshake-abc"})
    assert r.status_code == 403


def test_inbound_reply_attaches_and_confirms_appointment(client, db_session, seed):
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, message_type="appointment_reminder",
                                                          client_id="rem1"))
    assert r.status_code == 201
    out_id = r.json()["id"]
    event = _inbound_event("rc-reply1", body="C", from_phone="2107936174")
    r = client.post(WEBHOOK_URL, json=event)
    assert r.status_code == 200
    row = db_session.get(SmsMessage, out_id)
    db_session.refresh(row)
    assert row.reply_text == "C" and row.reply_phone == PATIENT_E164 and row.is_read is False
    assert row.reply_intent == "confirm" and row.needs_attention is False
    assert row.reply_twilio_sid == "rc-reply1"
    appt = db_session.get(Appointment, "APPT-S1")
    db_session.refresh(appt)
    assert appt.status == "Confirmed" and appt.confirmed_on is not None
    # Idempotent: RingCentral retries with the same id → no second row.
    client.post(WEBHOOK_URL, json=event)
    assert db_session.query(SmsMessage).count() == 1
    # A second text from the same number is now stand-alone (the outbound row has a reply).
    event2 = _inbound_event("rc-reply2", body="see you then", from_phone="2107936174")
    r = client.post(WEBHOOK_URL, json=event2)
    assert r.status_code == 200
    rows = db_session.query(SmsMessage).order_by(SmsMessage.id).all()
    assert len(rows) == 2
    standalone = rows[1]
    assert standalone.sent_text is None and standalone.direction == "inbound"
    assert standalone.send_status == "received" and standalone.message_type == "inbound_reply"
    assert standalone.patient_id == seed["patient"].id and standalone.from_phone == OFFICE_NUMBER


def test_inbound_reschedule_and_cancel_flags(client, db_session, seed):
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, message_type="appointment_reminder", client_id="r1"))
    out_id = r.json()["id"]
    client.post(WEBHOOK_URL, json=_inbound_event("rc-r", body="R please"))
    appt = db_session.get(Appointment, "APPT-S1")
    db_session.refresh(appt)
    assert appt.add_to_call_list is True and appt.status == "Scheduled"
    row = db_session.get(SmsMessage, out_id)
    db_session.refresh(row)
    assert row.reply_intent == "reschedule" and row.needs_attention is True

    assert row.action_taken == "added_to_call_list" and row.action_appointment_id == "APPT-S1"

    # New outbound, then "no" to an appointment that has already passed (the
    # seed's is in September) → flagged for staff, NOT cancelled (SMS-AUTO-1
    # only acts on an upcoming appointment), and the reason is recorded.
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, message_type="appointment_reminder", client_id="r2"))
    out2 = r.json()["id"]
    client.post(WEBHOOK_URL, json=_inbound_event("rc-n", body="No, cancel it"))
    row2 = db_session.get(SmsMessage, out2)
    db_session.refresh(row2)
    assert row2.reply_intent == "cancel" and row2.needs_attention is True
    assert row2.action_taken is None and "passed" in (row2.action_error or "")
    db_session.refresh(appt)
    assert appt.status == "Scheduled" and not appt.is_cancelled


def test_inbound_stop_and_start_keywords(client, db_session, seed):
    r = client.post(WEBHOOK_URL, json=_inbound_event("rc-stop", body="STOP"))
    assert r.status_code == 200
    patient = db_session.get(Patient, seed["patient"].id)
    db_session.refresh(patient)
    assert patient.no_auto_sms is True and patient.sms_opt_out_at is not None
    row = db_session.query(SmsMessage).one()
    assert row.message_type == "opt_out" and row.reply_intent == "stop" and row.direction == "inbound"
    # Automated sends now refused …
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, message_type="recall", client_id="s1"))
    assert r.status_code == 400
    # … until START.
    client.post(WEBHOOK_URL, json=_inbound_event("rc-start", body="start"))
    db_session.refresh(patient)
    assert patient.no_auto_sms is False and patient.sms_opt_in_at is not None
    rows = db_session.query(SmsMessage).order_by(SmsMessage.id).all()
    assert rows[-1].message_type == "opt_in"


def test_inbound_unmatched_family_number(client, db_session, seed):
    sibling = Patient(tenant_id=seed["tid"], first_name="Marco", last_name="Diaz", chart_no="CH-S2",
                      phone="210-793-6174")
    db_session.add(sibling)
    db_session.commit()
    client.post(WEBHOOK_URL, json=_inbound_event("rc-fam", body="hi"))
    row = db_session.query(SmsMessage).one()
    assert row.patient_id is None
    assert sorted(row.candidate_patient_ids) == sorted([seed["patient"].id, sibling.id])
    # Once one of them has received a text from this office, the next reply resolves.
    client.post("/api/v1/sms/send", json=_send_payload(seed, patient_id=sibling.id, client_id="fam1"))
    client.post(WEBHOOK_URL, json=_inbound_event("rc-fam2", body="ok"))
    out = db_session.query(SmsMessage).filter(SmsMessage.client_id == "fam1").one()
    db_session.refresh(out)
    assert out.reply_text == "ok" and out.patient_id == sibling.id
    # Inbox filters (SMS-6).
    unmatched = client.get("/api/v1/sms-messages?unmatched=true").json()
    assert unmatched["meta"]["total"] == 1 and unmatched["items"][0]["id"] == row.id


def test_inbound_unknown_number_is_acknowledged(client, db_session, seed):
    r = client.post(WEBHOOK_URL, json=_inbound_event("rc-x", body="hi", to_phone="+19995550000"))
    assert r.status_code == 200 and db_session.query(SmsMessage).count() == 0


def test_status_webhook_idempotent(client, db_session, seed, ringcentral_live):
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, client_id="st1"))
    sid = r.json()["twilio_sid"]
    r = client.post(WEBHOOK_URL, json=_status_event(sid, "Delivered"))
    assert r.status_code == 200
    row = db_session.query(SmsMessage).one()
    db_session.refresh(row)
    assert row.send_status == "delivered" and row.delivered_on is not None
    first_delivered = row.delivered_on
    # Late/out-of-order "Sent" must not regress; duplicate "Delivered" keeps the stamp.
    client.post(WEBHOOK_URL, json=_status_event(sid, "Sent"))
    client.post(WEBHOOK_URL, json=_status_event(sid, "Delivered"))
    db_session.refresh(row)
    assert row.send_status == "delivered" and row.delivered_on == first_delivered
    assert row.status_payload_hash and len(row.status_payload_hash) == 64
    # Failure carries the error.
    client.post(WEBHOOK_URL, json=_status_event(
        sid, "DeliveryFailed", error_code="MSG-410", error_message="Unreachable destination"))
    db_session.refresh(row)
    # RC-BE-8: RingCentral's DeliveryFailed lands as the canonical "undelivered".
    assert row.send_status == "undelivered" and row.error_code == "MSG-410"
    # Unknown id is a no-op, still 2xx (RingCentral must not retry).
    assert client.post(WEBHOOK_URL, json=_status_event("rc-nope", "Delivered")).status_code == 200


# ── RingCentral Phase 1 (docs/ringcentral/RINGCENTRAL_INTEGRATION_PLAN.md) ──
def test_webhook_secret_is_redacted_from_logged_paths():
    from app.core.logging import redact_path

    assert redact_path("/api/v1/sms/webhooks/ringcentral/s3cr3t-Value") == (
        "/api/v1/sms/webhooks/ringcentral/***")
    assert redact_path("/api/v1/patients/7") == "/api/v1/patients/7"


def test_canonical_status_mapping():
    """RC-BE-8: RingCentral MessageStatusEnum → app vocabulary."""
    cs = ringcentral_client.canonical_status
    assert cs("Queued") == "queued" and cs("Sent") == "sent" and cs("Delivered") == "delivered"
    assert cs("DeliveryFailed") == "undelivered" and cs("SendingFailed") == "failed"
    assert cs("Received") == "received" and cs("") is None and cs("Bogus") is None
    # Pre-canonical rows still rank as terminal.
    assert ringcentral_client.status_rank("deliveryfailed") == ringcentral_client.status_rank("failed")
    assert set(sms_service.metadata()["send_statuses"]) == {
        "queued", "sent", "delivered", "undelivered", "failed", "received"}


def test_send_live_stores_canonical_status(client, db_session, seed, monkeypatch, ringcentral_live):
    monkeypatch.setattr(ringcentral_client, "send_message", lambda **kw: {
        "id": 991, "status": "SendingFailed", "num_segments": 2,
        "error_code": None, "error_message": None})
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, client_id="canon1"))
    assert r.status_code == 201
    assert r.json()["send_status"] == "failed" and r.json()["segments"] == 2


def test_instant_sms_event_routes_inbound(client, db_session, seed):
    """RC-BE-1: an inbound text arrives on the instant feed with the full
    InstantMessageEventBody and the notification's own ``event`` URI."""
    r = client.post("/api/v1/sms/send", json=_send_payload(
        seed, message_type="appointment_reminder", client_id="inst1"))
    out_id = r.json()["id"]
    notification = {
        "uuid": "u-1", "subscriptionId": "sub-1", "timestamp": "2026-11-26T15:00:00.000Z",
        "event": "/restapi/v1.0/account/123/extension/456/message-store/instant?type=SMS",
        "body": {
            "id": "rc-inst-1", "type": "SMS", "direction": "Inbound", "messageStatus": "Received",
            "from": {"phoneNumber": PATIENT_E164}, "to": [{"phoneNumber": OFFICE_NUMBER}],
            "subject": "Yes", "readStatus": "Unread", "creationTime": "2026-11-26T15:00:00.000Z",
        },
    }
    assert client.post(WEBHOOK_URL, json=notification).status_code == 200
    row = db_session.get(SmsMessage, out_id)
    db_session.refresh(row)
    assert row.reply_text == "Yes" and row.reply_intent == "confirm"
    assert row.reply_twilio_sid == "rc-inst-1"


def test_message_store_change_reads_status_back(client, db_session, seed, monkeypatch, ringcentral_live):
    """RC-BE-1: the message-store feed carries only change counts, so an SMS
    change makes the backend read pending outbound rows back from RingCentral."""
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, client_id="chg1"))
    sid = r.json()["twilio_sid"]
    fetched: list[str] = []

    def fake_get(message_id):
        fetched.append(str(message_id))
        return {"id": message_id, "direction": "Outbound", "messageStatus": "Delivered",
                "segmentCount": 1}

    monkeypatch.setattr(ringcentral_client, "get_message", fake_get)
    summary = lambda kind: {  # noqa: E731
        "event": "/restapi/v1.0/account/123/extension/456/message-store",
        "body": {"extensionId": "456", "lastUpdated": "2026-11-26T15:00:00.000Z",
                 "changes": [{"type": kind, "updatedCount": 1}]},
    }
    # A Fax/VoiceMail change does not trigger a read-back.
    assert client.post(WEBHOOK_URL, json=summary("Fax")).status_code == 200
    assert fetched == []
    assert client.post(WEBHOOK_URL, json=summary("SMS")).status_code == 200
    assert fetched == [sid]
    row = db_session.query(SmsMessage).one()
    db_session.refresh(row)
    assert row.send_status == "delivered" and row.delivered_on is not None
    # Delivered is terminal → the next change reads nothing.
    client.post(WEBHOOK_URL, json=summary("SMS"))
    assert fetched == [sid]


def test_status_sweep_bounds_and_rate_limit(db_session, seed, monkeypatch, ringcentral_live):
    tid = seed["tid"]
    now = datetime.now(UTC).replace(tzinfo=None)
    for i, age_h in enumerate((1, 2, 30)):
        db_session.add(SmsMessage(
            tenant_id=tid, patient_id=seed["patient"].id, direction="outbound", send_status="sent",
            sent_text=f"t{i}", sent_phone=PATIENT_E164, twilio_sid=f"sw{i}",
            sent_at=now - timedelta(hours=age_h)))
    db_session.commit()
    calls: list[str] = []

    def fake_get(message_id):
        calls.append(message_id)
        if len(calls) == 1:
            return {"id": message_id, "messageStatus": "DeliveryFailed", "deliveryErrorCode": "SMS-UP-410"}
        raise RingCentralError("Too many requests", error_code="CMN-301", status_code=429, retry_after=42)

    monkeypatch.setattr(ringcentral_client, "get_message", fake_get)
    out = sms_service.sweep_pending_statuses(db_session)
    # The 30 h-old row is outside the window; the sweep stops at the 429.
    assert calls == ["sw1", "sw0"]
    assert out["status"] == "rate_limited" and out["retry_after"] == 42 and out["updated"] == 1
    row = db_session.query(SmsMessage).filter_by(twilio_sid="sw1").one()
    assert row.send_status == "undelivered" and row.error_code == "SMS-UP-410" and row.error_message


def test_ensure_subscription_lifecycle(client, db_session, seed, monkeypatch, ringcentral_live):
    """RC-BE-2/3: create with both filters + verification token, stay current,
    renew near expiry, and re-create when the filters are outdated."""
    from app.db.models import RingCentralSubscription

    monkeypatch.setattr(settings, "PUBLIC_API_BASE_URL", "https://api.example.test")
    monkeypatch.setattr(settings, "RC_WEBHOOK_SECRET", "s3cret")
    log: list[tuple] = []

    def fake_create(**kw):
        log.append(("create", tuple(kw["event_filters"]), kw["verification_token"]))
        return {"id": f"sub-{len(log)}", "expirationTime": "2099-01-01T00:00:00.000Z"}

    monkeypatch.setattr(ringcentral_client, "create_subscription", fake_create)
    monkeypatch.setattr(ringcentral_client, "renew_subscription", lambda sid: (
        log.append(("renew", sid)) or {"id": sid, "expirationTime": "2099-06-01T00:00:00.000Z"}))
    monkeypatch.setattr(ringcentral_client, "delete_subscription", lambda sid: log.append(("delete", sid)))

    r = client.get("/api/v1/sms/gateway")
    assert r.json()["subscription"]["status"] == "missing"

    first = sms_service.ensure_subscription(db_session)
    assert first["status"] == "created"
    assert log[0] == ("create", ringcentral_client.SMS_EVENT_FILTERS,
                      ringcentral_client.webhook_verification_token())
    assert ringcentral_client.INSTANT_SMS_FILTER in log[0][1]
    assert sms_service.ensure_subscription(db_session)["status"] == "current"

    row = db_session.query(RingCentralSubscription).one()
    row.expires_at = datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1)
    db_session.commit()
    assert sms_service.ensure_subscription(db_session)["status"] == "renewed"
    assert log[-1] == ("renew", first["subscription_id"])

    # A pre-RC-BE-1 subscription (message-store only) is deleted and re-created.
    row.event_filters = [ringcentral_client.MESSAGE_STORE_FILTER]
    db_session.commit()
    health = client.get("/api/v1/sms/gateway").json()["subscription"]
    assert health["status"] == "outdated" and health["verification_token"] is True
    assert sms_service.ensure_subscription(db_session)["status"] == "created"
    assert log[-2] == ("delete", first["subscription_id"]) and log[-1][0] == "create"

    # A delivery stamps last_event_at; health is active.
    token = ringcentral_client.webhook_verification_token()
    url = "http://testserver/api/v1/sms/webhooks/ringcentral/s3cret"
    client.post(url, json=_inbound_event("rc-h1", body="hi"), headers={"Verification-Token": token})
    health = client.get("/api/v1/sms/gateway").json()["subscription"]
    assert health["status"] == "active" and health["last_event_at"].endswith("Z")

    # Admin endpoints.
    assert client.post("/api/v1/sms/subscription/ensure").json()["status"] == "current"
    out = client.post("/api/v1/sms/maintenance/run").json()
    assert out["subscription"]["status"] == "current" and out["status_sweep"]["status"] == "ok"


def test_ensure_subscription_recreates_after_jwt_switch(db_session, seed, monkeypatch, ringcentral_live):
    """A different RingCentral user (new JWT) must get its own subscription —
    the old one watches the previous user's message store."""
    monkeypatch.setattr(settings, "PUBLIC_API_BASE_URL", "https://api.example.test")
    created: list[str] = []
    monkeypatch.setattr(ringcentral_client, "create_subscription", lambda **kw: (
        created.append("c") or {"id": f"sub-{len(created)}", "expirationTime": "2099-01-01T00:00:00Z"}))
    monkeypatch.setattr(ringcentral_client, "delete_subscription", lambda sid: None)
    assert sms_service.ensure_subscription(db_session)["status"] == "created"
    assert sms_service.ensure_subscription(db_session)["status"] == "current"
    monkeypatch.setattr(settings, "RC_USER_JWT", "jwt-of-another-user")
    assert sms_service.subscription_health(db_session)["status"] == "outdated"
    assert sms_service.ensure_subscription(db_session)["status"] == "created" and len(created) == 2


def test_ensure_subscription_records_error(db_session, seed, monkeypatch, ringcentral_live):
    from app.db.models import RingCentralSubscription

    monkeypatch.setattr(settings, "PUBLIC_API_BASE_URL", "https://api.example.test")
    monkeypatch.setattr(ringcentral_client, "create_subscription", lambda **kw: {
        "id": "sub-x", "expirationTime": "2099-01-01T00:00:00Z"})
    sms_service.ensure_subscription(db_session)

    def boom(sid):
        raise RingCentralError("WebHook is not reachable", error_code="SUB-521", status_code=400)

    monkeypatch.setattr(ringcentral_client, "renew_subscription", boom)
    row = db_session.query(RingCentralSubscription).one()
    row.expires_at = datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=5)
    db_session.commit()
    out = sms_service.ensure_subscription(db_session)
    assert out["status"] == "error" and out["error_code"] == "SUB-521"
    assert sms_service.subscription_health(db_session)["status"] == "error"


# ── RC-BE-4: token sharing, 401 refresh, 429 penalty ─────────────────────────
class _Resp:
    def __init__(self, status_code, data=None, headers=None):
        self.status_code = status_code
        self._data = data or {}
        self.headers = headers or {}
        self.content = b"{}" if data is not None else b""
        self.text = ""
        self.reason_phrase = ""

    def json(self):
        return self._data


@pytest.fixture
def rc_http(monkeypatch):
    monkeypatch.setattr(settings, "RC_APP_CLIENT_ID", "cid")
    monkeypatch.setattr(settings, "RC_APP_CLIENT_SECRET", "csecret")
    monkeypatch.setattr(settings, "RC_USER_JWT", "jwt-1")
    monkeypatch.setattr(ringcentral_client, "_cached_token", None)
    monkeypatch.setattr(ringcentral_client, "_cached_expiry", 0.0)
    monkeypatch.setattr(ringcentral_client, "_penalty_until", {})
    calls: list[tuple] = []
    script: list = []

    def fake_http(method, url, **kw):
        calls.append((method, url.split("platform.ringcentral.com")[-1],
                      (kw.get("headers") or {}).get("Authorization")))
        return script.pop(0)

    monkeypatch.setattr(ringcentral_client, "_http", fake_http)
    return calls, script


def _token(n):
    return _Resp(200, {"access_token": f"tok-{n}", "expires_in": 3600})


def test_token_reused_and_refreshed_once_on_401(rc_http):
    calls, script = rc_http
    script += [_token(1), _Resp(200, {"id": 1, "messageStatus": "Queued"}),
               _Resp(200, {"id": 2, "messageStatus": "Queued"})]
    ringcentral_client.send_message(to="+12107936174", body="a", from_phone="+14125550100")
    ringcentral_client.send_message(to="+12107936174", body="b", from_phone="+14125550100")
    assert [c[1] for c in calls] == ["/restapi/oauth/token", "/restapi/v1.0/account/~/extension/~/sms",
                                     "/restapi/v1.0/account/~/extension/~/sms"]
    # Token invalidated server-side (session limit): one re-exchange, one retry.
    calls.clear()
    script += [_Resp(401, {"errorCode": "TokenInvalid", "message": "Invalid token"}), _token(2),
               _Resp(200, {"id": 3, "messageStatus": "Sent"})]
    out = ringcentral_client.send_message(to="+12107936174", body="c", from_phone="+14125550100")
    assert out["id"] == 3 and out["status"] == "Sent"
    assert [c[2] for c in calls] == ["Bearer tok-1", None, "Bearer tok-2"]


def test_429_opens_a_penalty_window_without_more_requests(rc_http):
    calls, script = rc_http
    script += [_token(1), _Resp(429, {"errorCode": "CMN-301", "message": "Request rate exceeded"},
                                headers={"Retry-After": "45", "X-Rate-Limit-Group": "Medium"})]
    with pytest.raises(RingCentralError) as exc:
        ringcentral_client.send_message(to="+12107936174", body="a", from_phone="+14125550100")
    assert exc.value.status_code == 429 and exc.value.retry_after == 45
    n = len(calls)
    # Inside the window: refused locally, nothing sent (RingCentral would
    # restart the penalty clock on any request).
    with pytest.raises(RingCentralError) as exc:
        ringcentral_client.send_message(to="+12107936174", body="b", from_phone="+14125550100")
    assert exc.value.error_code == "rate_limited" and len(calls) == n
    # Other usage groups are unaffected.
    script += [_Resp(200, {"id": 5, "messageStatus": "Delivered"})]
    assert ringcentral_client.get_message(5)["messageStatus"] == "Delivered"


def test_subscription_payload_carries_both_filters_and_token(rc_http, monkeypatch):
    calls, script = rc_http
    sent: dict = {}

    def capture(method, url, **kw):
        sent.update(kw.get("json") or {})
        calls.append((method, url))
        return script.pop(0)

    script += [_token(1), _Resp(200, {"id": "sub-9", "expirationTime": "2099-01-01T00:00:00Z"})]
    monkeypatch.setattr(ringcentral_client, "_http", capture)
    ringcentral_client.create_subscription(webhook_url="https://x.test/hook", verification_token="vt")
    assert sent["eventFilters"] == list(ringcentral_client.SMS_EVENT_FILTERS)
    assert sent["deliveryMode"] == {"transportType": "WebHook", "address": "https://x.test/hook",
                                    "verificationToken": "vt"}
    # Renew uses the body-less /renew endpoint; a vanished subscription → None.
    script += [_Resp(404, {"errorCode": "SUB-504", "message": "Not found"})]
    assert ringcentral_client.renew_subscription("sub-9") is None
    assert calls[-1] == ("POST", "https://platform.ringcentral.com/restapi/v1.0/subscription/sub-9/renew")


# ── SMS-6: inbox ─────────────────────────────────────────────────────────────
def test_inbox_filters_summary_and_mark_read(client, db_session, seed):
    client.post("/api/v1/sms/send", json=_send_payload(seed, message_type="appointment_reminder", client_id="i1"))
    client.post(WEBHOOK_URL, json=_inbound_event("rc-i1", body="n"))
    client.post(WEBHOOK_URL, json=_inbound_event("rc-i2", body="also"))
    lst = client.get("/api/v1/sms-messages?unread_replies=true").json()
    assert lst["meta"]["total"] == 2
    assert all(i["patient_first_name"] == "Yolanda" for i in lst["items"])
    today = datetime.now(UTC).date().isoformat()  # sent_at is naive UTC
    assert client.get(f"/api/v1/sms-messages?date_from={today}&date_to={today}").json()["meta"]["total"] == 2
    assert client.get("/api/v1/sms-messages?date_to=2000-01-01").json()["meta"]["total"] == 0
    assert client.get(f"/api/v1/sms-messages?office_id={seed['office'].id}&direction=inbound").json()["meta"]["total"] == 1
    assert client.get("/api/v1/sms-messages?needs_attention=true").json()["meta"]["total"] == 2
    assert client.get("/api/v1/sms-messages?search=Diaz").json()["meta"]["total"] == 2

    s = client.get("/api/v1/sms/inbox/summary").json()
    assert s["unread_replies"] == 2 and s["needs_attention"] == 2 and s["unmatched"] == 0
    assert s["offices"][0]["office_name"] == "Moon Township"
    r = client.post("/api/v1/sms/inbox/mark-read", json={"patient_id": seed["patient"].id})
    assert r.json()["updated"] == 2
    assert client.get("/api/v1/sms/inbox/summary").json()["unread_replies"] == 0


def test_generic_post_normalises_fe_fallback_row(client, seed):
    """The FE's log-only fallback posts a bare row; the CRUD stamps the SMS-3 columns."""
    r = client.post("/api/v1/sms-messages", json={
        "patient_id": seed["patient"].id, "sent_text": "Reminder: your appointment is Thursday",
        "sent_phone": "(210) 793-6174", "send_status": "Success",
    })
    assert r.status_code == 201, r.text
    row = r.json()
    assert row["direction"] == "outbound" and row["sent_at"] is not None
    assert row["message_type"] == "appointment_reminder" and row["send_status"] == "delivered"
    assert row["sent_phone"] == PATIENT_E164
    r = client.patch(f"/api/v1/sms-messages/{row['id']}", json={"is_read": True})
    assert r.status_code == 200 and r.json()["updated_at"] is not None
    r = client.post("/api/v1/sms-messages", json={"patient_id": seed["patient"].id, "sent_text": "x",
                                                  "message_type": "bogus"})
    assert r.status_code == 422


# ── SMS-5: templates + render ────────────────────────────────────────────────
def test_templates_and_render(client, seed):
    r = client.post("/api/v1/sms-templates", json={
        "name": "Reminder 48h", "message_type": "appointment_reminder",
        "body": "Hi {{patient_first_name}}, see {{provider_name}} at {{office_name}} on "
                "{{appointment_datetime}}. Call {{office_phone}}. {{unknown_field}}",
    })
    assert r.status_code == 201, r.text
    tpl = r.json()
    assert tpl["tenant_id"] == seed["tid"] and tpl["is_active"] is True
    r = client.post("/api/v1/sms/render", json={"patient_id": seed["patient"].id,
                                                 "template_id": tpl["id"], "appointment_id": "APPT-S1"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["body"] == ("Hi Yolanda, see Dr. Bell at Moon Township on Thu, Sep 10 at 9:30 AM. "
                           "Call (412) 555-0100.")
    assert out["unresolved_fields"] == ["unknown_field"] and out["segments"] == 1
    assert out["message_type"] == "appointment_reminder"
    assert client.get("/api/v1/sms-templates?message_type=appointment_reminder").json()["meta"]["total"] == 1
    meta = client.get("/api/v1/sms/metadata").json()
    assert "patient_first_name" in meta["merge_fields"] and "stop" in meta["stop_keywords"]


# ── SMS-9: reminders ─────────────────────────────────────────────────────────
def test_run_reminders_dedupes_and_respects_consent(client, db_session, seed):
    tid = seed["tid"]
    seed["comm"].sms_reminders_enabled = True
    seed["comm"].sms_reminder_lead_hours = [48, 2]
    seed["comm"].sms_quiet_hours_start, seed["comm"].sms_quiet_hours_end = 8, 21
    db_session.commit()
    # 15:00 UTC on Sep 8 = 11:00 EDT (inside quiet-hours window). The 48 h lead
    # for APPT-S1 (Sep 10 09:30 EDT) is due from Sep 8 09:30 EDT → due now.
    now = datetime(2026, 9, 8, 15, 0, tzinfo=UTC)
    summary = sms_service.run_reminders(db_session, tenant_id=tid, now=now)
    assert summary["sent"] == 1 and summary["failed"] == 0, summary
    assert summary["skipped"].get("not_due") == 1  # the 2 h lead
    row = db_session.query(SmsMessage).one()
    assert row.message_type == "appointment_reminder" and row.reminder_lead_hours == 48
    assert row.client_id == "rem_APPT-S1_48" and row.sent_text.startswith("Hi Yolanda")
    assert row.created_by is None
    # Second run: nothing new.
    summary = sms_service.run_reminders(db_session, tenant_id=tid, now=now + timedelta(minutes=30))
    assert summary["sent"] == 0 and summary["skipped"].get("already_sent") == 1
    # 08:00 EDT on the day: the 48 h reminder is stale (catch-up window) and is
    # skipped rather than blasted late; the 2 h reminder is genuinely due, but
    # the patient has since opted out, so it is skipped too.
    seed["patient"].no_auto_sms = True
    db_session.commit()
    late = sms_service.run_reminders(db_session, tenant_id=tid, now=datetime(2026, 9, 10, 12, 0, tzinfo=UTC))
    assert late["sent"] == 0 and late["skipped"].get("too_late") == 1
    assert late["skipped"].get("opted_out") == 1
    seed["patient"].no_auto_sms = False
    db_session.commit()
    sent2 = sms_service.run_reminders(db_session, tenant_id=tid, now=datetime(2026, 9, 10, 12, 0, tzinfo=UTC))
    assert sent2["sent"] == 1
    assert db_session.query(SmsMessage).filter(SmsMessage.reminder_lead_hours == 2).count() == 1
    # The API entry point (admin).
    r = client.post("/api/v1/sms/reminders/run", json={"dry_run": True})
    assert r.status_code == 200 and r.json()["dry_run"] is True


# ── SMS-10: retention ────────────────────────────────────────────────────────
def test_purge_expired_blanks_bodies(db_session, seed):
    old = SmsMessage(tenant_id=seed["tid"], patient_id=seed["patient"].id, sent_text="old text",
                     sent_phone=PATIENT_E164, direction="outbound", send_status="delivered",
                     sent_at=datetime(2020, 1, 1, 12, 0), created_at=datetime(2020, 1, 1, 12, 0))
    db_session.add(old)
    db_session.commit()
    assert sms_service.purge_expired(db_session, days=365, dry_run=True)["affected"] == 1
    assert sms_service.purge_expired(db_session, days=365, dry_run=False)["affected"] == 1
    db_session.refresh(old)
    assert old.sent_text == "" and old.send_status == "delivered"
    assert sms_service.purge_expired(db_session, days=None)["affected"] == 0


# ── EMAIL-1 ──────────────────────────────────────────────────────────────────
def test_email_send_log_only_and_webhook(client, db_session, seed, monkeypatch):
    assert client.get("/api/v1/email/gateway").json()["mode"] == "log_only"
    r = client.post("/api/v1/email/send", json={
        "patient_id": seed["patient"].id, "subject": "Your statement",
        "body_html": "<p>Hi</p>", "message_type": "statement", "client_id": "em1",
    })
    assert r.status_code == 201, r.text
    row = r.json()
    assert row["to_email"] == "yolanda@example.com" and row["send_status"] == "queued"
    assert client.post("/api/v1/email/send", json={
        "patient_id": seed["patient"].id, "subject": "x", "body_text": "y", "client_id": "em1",
    }).status_code == 409
    assert client.get(f"/api/v1/email-messages?patient_id={seed['patient'].id}").json()["meta"]["total"] == 1

    monkeypatch.setattr(settings, "SENDGRID_WEBHOOK_VALIDATE", False)
    r = client.post("/api/v1/email/webhooks/sendgrid", json=[
        {"event": "delivered", "email_message_id": str(row["id"])},
        {"event": "open", "email_message_id": str(row["id"])},
        {"event": "delivered", "sg_message_id": "unknown.filter"},
    ])
    assert r.status_code == 200 and r.json()["applied"] == 2
    got = client.get(f"/api/v1/email-messages/{row['id']}").json()
    assert got["send_status"] == "open" and got["delivered_at"] and got["opened_at"]
    monkeypatch.setattr(settings, "SENDGRID_WEBHOOK_VALIDATE", True)
    assert client.post("/api/v1/email/webhooks/sendgrid", json=[]).status_code == 403


# ── SMS-AUTO-1…7: automatic reply actions ────────────────────────────────────
def _future_appt(db_session, seed, appt_id="APPT-F1", days=3, hour=10):
    day = datetime.now(UTC).date() + timedelta(days=days)
    appt = Appointment(
        id=appt_id, patient_id=seed["patient"].id, provider_id="PRV-S1",
        office_id=seed["office"].id, date=day, start_time=time(hour, 0),
        end_time=time(hour, 30), duration=30, status="scheduled",
    )
    db_session.add(appt)
    db_session.commit()
    return appt


@pytest.fixture
def published(monkeypatch):
    from app.services import messaging_events

    events: list[dict] = []
    monkeypatch.setattr(messaging_events, "publish_tenant", lambda tid, env: events.append(env))
    return events


def test_classify_reply_keywords_match_frontend():
    c = sms_service.classify_reply
    assert c("OK", answers_appointment=True) == ("confirm", False)
    assert c("okay see you", answers_appointment=True)[0] == "confirm"
    assert c("D", answers_appointment=True)[0] == "cancel"
    assert c("Declined.", answers_appointment=True)[0] == "cancel"
    assert c("R", answers_appointment=True)[0] == "reschedule"
    # A bare CANCEL is a carrier opt-out whatever it answers; flagged when it
    # answered an appointment text, since the patient may have meant that.
    assert c("CANCEL", answers_appointment=True) == ("stop", True)
    assert c("cancel", answers_appointment=False) == ("stop", False)
    # Opt-out is whole-body; "Stop by ..." is not one.
    assert c("Stop by Tuesday?", answers_appointment=True) == ("other", True)
    # Without an appointment YES/NO mean nothing actionable.
    assert c("yes", answers_appointment=False) == ("other", True)


def test_no_reply_auto_cancels_upcoming_appointment(client, db_session, seed, published):
    _future_appt(db_session, seed)
    r = client.post("/api/v1/sms/send", json=_send_payload(
        seed, appointment_id="APPT-F1", message_type="appointment_reminder", client_id="no1"))
    out_id = r.json()["id"]
    client.post(WEBHOOK_URL, json=_inbound_event("rc-no1", body="No"))
    appt = db_session.get(Appointment, "APPT-F1")
    db_session.refresh(appt)
    assert appt.status == "Cancelled" and appt.is_cancelled is True
    assert appt.cancellation_reason == "Patient declined via SMS" and appt.add_to_call_list is True
    row = db_session.get(SmsMessage, out_id)
    db_session.refresh(row)
    assert row.reply_intent == "cancel" and row.action_taken == "appointment_cancelled"
    assert row.action_taken_at is not None and row.action_taken_by is None
    assert row.action_appointment_id == "APPT-F1" and row.needs_attention is False
    # SMS-AUTO-7: the scheduler hears about it.
    action = [e for e in published if e["type"] == "sms.action"]
    assert action and action[-1]["action_taken"] == "appointment_cancelled"
    assert action[-1]["appointment_id"] == "APPT-F1" and action[-1]["source"] == "webhook"
    inbound = [e for e in published if e["type"] == "sms.inbound"][-1]
    assert inbound["action_taken"] == "appointment_cancelled"
    # Read model carries it (and the Literal enum).
    item = client.get(f"/api/v1/sms-messages/{out_id}").json()
    assert item["action_taken"] == "appointment_cancelled" and item["reply_intent"] == "cancel"
    lst = client.get("/api/v1/sms-messages?action_taken=appointment_cancelled").json()
    assert lst["meta"]["total"] == 1


def test_auto_cancel_setting_tenant_off_office_override(client, db_session, seed):
    seed["comm"].sms_auto_cancel_on_no = False
    db_session.commit()
    _future_appt(db_session, seed)
    gw = client.get("/api/v1/sms/gateway").json()
    assert gw["auto_cancel_on_no"] is False and gw["auto_cancel_on_no_offices"] == {}
    r = client.post("/api/v1/sms/send", json=_send_payload(
        seed, appointment_id="APPT-F1", message_type="appointment_reminder", client_id="off1"))
    out_id = r.json()["id"]
    client.post(WEBHOOK_URL, json=_inbound_event("rc-off1", body="no"))
    appt = db_session.get(Appointment, "APPT-F1")
    db_session.refresh(appt)
    assert appt.is_cancelled is not True
    row = db_session.get(SmsMessage, out_id)
    db_session.refresh(row)
    assert row.action_taken is None and row.needs_attention is True and row.action_error is None

    # The office turns it back on -> the next NO cancels.
    office = db_session.get(Office, seed["office"].id)
    office.sms_auto_cancel_on_no = True
    db_session.commit()
    gw = client.get("/api/v1/sms/gateway").json()
    assert gw["auto_cancel_on_no_offices"] == {str(office.id): True}
    client.post("/api/v1/sms/send", json=_send_payload(
        seed, appointment_id="APPT-F1", message_type="appointment_reminder", client_id="off2"))
    client.post(WEBHOOK_URL, json=_inbound_event("rc-off2", body="N"))
    db_session.refresh(appt)
    assert appt.is_cancelled is True


def test_reply_without_appointment_falls_back_to_single_upcoming(client, db_session, seed):
    _future_appt(db_session, seed)
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, appointment_id=None, client_id="fb1"))
    out_id = r.json()["id"]
    client.post(WEBHOOK_URL, json=_inbound_event("rc-fb1", body="Yes"))
    row = db_session.get(SmsMessage, out_id)
    db_session.refresh(row)
    assert row.reply_intent == "confirm" and row.action_taken == "appointment_confirmed"
    assert row.action_appointment_id == "APPT-F1" and row.appointment_id is None
    appt = db_session.get(Appointment, "APPT-F1")
    db_session.refresh(appt)
    assert appt.status == "Confirmed" and appt.confirmed_on is not None

    # Two upcoming appointments -> never a guess.
    _future_appt(db_session, seed, appt_id="APPT-F2", days=5)
    r = client.post("/api/v1/sms/send", json=_send_payload(seed, appointment_id=None, client_id="fb2"))
    out2 = r.json()["id"]
    client.post(WEBHOOK_URL, json=_inbound_event("rc-fb2", body="no"))
    row2 = db_session.get(SmsMessage, out2)
    db_session.refresh(row2)
    assert row2.reply_intent == "other" and row2.needs_attention is True and row2.action_taken is None
    for aid in ("APPT-F1", "APPT-F2"):
        a = db_session.get(Appointment, aid)
        db_session.refresh(a)
        assert a.is_cancelled is not True


def test_staff_record_action_via_patch(client, db_session, seed, published):
    client.post("/api/v1/sms/send", json=_send_payload(seed, message_type="appointment_reminder", client_id="st1"))
    client.post(WEBHOOK_URL, json=_inbound_event("rc-st1", body="can I come later?"))
    row = db_session.query(SmsMessage).filter(SmsMessage.client_id == "st1").one()
    assert row.needs_attention is True and row.action_taken is None
    r = client.patch(f"/api/v1/sms-messages/{row.id}", json={
        "action_taken": "added_to_call_list", "action_appointment_id": "APPT-S1",
        "reply_intent": "decline",
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["action_taken"] == "added_to_call_list" and body["reply_intent"] == "cancel"
    assert body["action_taken_by"] is not None and body["action_taken_at"] is not None
    assert body["needs_attention"] is False and body["action_taken_by_name"]
    assert any(e["type"] == "sms.action" and e["source"] == "staff" for e in published)
    assert client.get("/api/v1/sms-messages?has_action=true").json()["meta"]["total"] == 1
    bad = client.patch(f"/api/v1/sms-messages/{row.id}", json={"action_taken": "deleted_patient"})
    assert bad.status_code == 422


def test_reply_vocabulary_published_and_pinned(client):
    from app.schemas.sms import ActionTaken, ReplyIntent

    assert tuple(ReplyIntent.__args__) == sms_service.REPLY_INTENTS
    assert tuple(ActionTaken.__args__) == sms_service.ACTIONS_TAKEN
    gw = client.get("/api/v1/sms/gateway").json()
    assert "ok" in gw["reply_keywords"]["confirm"] and "d" in gw["reply_keywords"]["cancel"]
    assert "cancel" in gw["reply_keywords"]["stop"] and "cancel" not in gw["reply_keywords"]["cancel"]
    assert gw["reply_keyword_match"]["stop"] == "whole_body"
    assert gw["reply_fallback_days"] == settings.SMS_REPLY_FALLBACK_DAYS
    md = client.get("/api/v1/sms/metadata").json()
    assert md["actions_taken"] == list(sms_service.ACTIONS_TAKEN)
    assert md["reply_intent_aliases"]["opt_out"] == "stop"
    spec = client.get("/api/v1/openapi.json").json()["components"]["schemas"]
    assert "enum" in str(spec["SmsMessageRead"]["properties"]["reply_intent"])
    assert "enum" in str(spec["SmsMessageUpdate"]["properties"]["action_taken"])


def test_appointment_status_casing_normalised(client, db_session, seed):
    from app.services.appointment_status import canonical_status

    assert canonical_status("confirmed") == "Confirmed"
    assert canonical_status("checked_out") == "Checked Out"
    assert canonical_status("IN-OPERATORY") == "In Operatory"
    assert canonical_status("canceled") == "Cancelled"
    assert canonical_status("  Pending Review ") == "Pending Review"  # unknown: as written
    r = client.patch("/api/v1/appointments/APPT-S1/status", json={"status": "confirmed"})
    assert r.status_code == 200, r.text
    appt = db_session.get(Appointment, "APPT-S1")
    db_session.refresh(appt)
    assert appt.status == "Confirmed" and appt.confirmed_on is not None
    hits = client.get("/api/v1/appointments?status=CONFIRMED").json()
    assert hits["meta"]["total"] == 1
