"""Scheduler service: denormalized appointment feed, server-stamped status
transitions, and the patient-context aggregate for cross-module navigation.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import ForbiddenError, NotFoundError
from app.db.models import (
    Appointment,
    AppointmentProcedure,
    InsuranceCarrier,
    InsurancePlan,
    InsuranceSubscriber,
    Office,
    Operatory,
    Patient,
    PatientInsurance,
    PatientPayment,
    PatientProcedure,
    Provider,
)
from app.services import balance_service
from app.services.ledger_sign import sum_payment_credit, sum_payment_debit
from app.services.user_admin_service import resolve_user_names

_ELIGIBLE = {"active", "eligible", "verified", "yes"}
_INELIGIBLE = {"inactive", "ineligible", "termed", "terminated", "denied", "no"}


def _age(dob: date | None, today: date) -> int | None:
    if dob is None:
        return None
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))


def _eligibility(status: str | None) -> str | None:
    if status is None:
        return None
    s = status.strip().lower()
    if s in _ELIGIBLE:
        return "eligible"
    if s in _INELIGIBLE:
        return "ineligible"
    return "unknown"

# Status (normalised) -> timestamp column the server stamps on transition (gap #5).
_STATUS_STAMP = {
    "confirmed": "confirmed_on",
    "in_reception": "checked_in_on",
    "in_chair": "checked_in_on",
    "checked_in": "checked_in_on",
    "arrived": "checked_in_on",
    "checked_out": "checked_out_on",
    "completed": "checked_out_on",
}
_MISSED = {"missed", "no_show"}
_CANCELLED = {"cancelled", "canceled"}


def _patient_name(p: Patient | None) -> str | None:
    if p is None:
        return None
    name = ", ".join(x for x in (p.last_name, p.first_name) if x)
    return name or p.chart_no or f"Patient {p.id}"


def _short_guarantor(g: dict | None) -> dict | None:
    """RP-11: the popover needs kind/id/name, not the whole payload."""
    if not g:
        return None
    return {"kind": g["kind"], "id": g["id"], "name": g["name"],
            "relationship": g["relationship"]}


def _batch_balances(db: Session, patient_ids: set[int]) -> dict[int, Decimal]:
    """Account balance (charges − payments) per patient in two aggregate queries."""
    if not patient_ids:
        return {}
    charges = dict(db.execute(
        select(PatientProcedure.patient_id, func.coalesce(func.sum(PatientProcedure.fee), 0))
        .where(PatientProcedure.patient_id.in_(patient_ids),
               PatientProcedure.is_void.is_(False), PatientProcedure.is_archived.is_(False))
        .group_by(PatientProcedure.patient_id)
    ).all())
    payments = dict(db.execute(
        # AL-9: `amount` carries two sign conventions — sum the settled credit.
        select(PatientPayment.patient_id, sum_payment_credit())
        .where(PatientPayment.patient_id.in_(patient_ids), PatientPayment.is_void.is_(False))
        .group_by(PatientPayment.patient_id)
    ).all())
    debits = dict(db.execute(
        select(PatientPayment.patient_id, sum_payment_debit())
        .where(PatientPayment.patient_id.in_(patient_ids), PatientPayment.is_void.is_(False))
        .group_by(PatientPayment.patient_id)
    ).all())
    return {
        pid: Decimal(charges.get(pid, 0)) + Decimal(debits.get(pid, 0))
        - Decimal(payments.get(pid, 0))
        for pid in patient_ids
    }


def _batch_service_summary(db: Session, appt_ids: list[str]) -> dict[str, str]:
    """Comma-joined procedure codes per appointment (the block's service list)."""
    if not appt_ids:
        return {}
    rows = db.execute(
        select(AppointmentProcedure.appointment_id, AppointmentProcedure.procedure_code)
        .where(AppointmentProcedure.appointment_id.in_(appt_ids),
               AppointmentProcedure.is_archived.is_(False))
        .order_by(AppointmentProcedure.appointment_id, AppointmentProcedure.id)
    ).all()
    summary: dict[str, list[str]] = {}
    for appt_id, code in rows:
        summary.setdefault(appt_id, []).append(code)
    return {k: ", ".join(v) for k, v in summary.items()}


def _batch_eligibility(db: Session, patient_ids: set[int]) -> dict[int, str]:
    """Primary-insurance eligibility per patient (best active subscriber status)."""
    if not patient_ids:
        return {}
    rows = db.execute(
        select(PatientInsurance.patient_id, InsuranceSubscriber.elig_status)
        .join(InsuranceSubscriber, InsuranceSubscriber.id == PatientInsurance.subscriber_id)
        .where(PatientInsurance.patient_id.in_(patient_ids), PatientInsurance.is_active.is_(True))
    ).all()
    out: dict[int, str] = {}
    for pid, status in rows:
        mapped = _eligibility(status)
        if mapped and (pid not in out or mapped == "eligible"):
            out[pid] = mapped
    return out


def list_scheduler_appointments(
    db: Session, tenant_id: int, *, date_from: date | None = None,
    date_to: date | None = None, office_id: int | None = None,
    provider_id: str | None = None, status: str | None = None,
    include_archived: bool = False,
) -> list[dict]:
    stmt = (
        select(Appointment, Patient, Provider, Operatory)
        .join(Office, Office.id == Appointment.office_id)
        .outerjoin(Patient, Patient.id == Appointment.patient_id)
        .outerjoin(Provider, Provider.id == Appointment.provider_id)
        .outerjoin(Operatory, Operatory.id == Appointment.operatory_id)
        .where(Office.tenant_id == tenant_id)
    )
    # SCHED-DEL-1: DELETE /appointments/{id} is a *soft* delete. The calendar feed
    # used to hand the tombstones straight back, so a deleted appointment
    # reappeared on every refetch (and every other consumer of this feed had the
    # same defect). Archived rows are excluded by default; a caller that genuinely
    # wants them asks for them.
    if not include_archived:
        stmt = stmt.where(Appointment.is_archived.is_(False))
    if office_id is not None:
        stmt = stmt.where(Appointment.office_id == office_id)
    if provider_id is not None:  # SCHED/MP-7/Reports-G8: server-side provider scoping
        stmt = stmt.where(Appointment.provider_id == provider_id)
    if status is not None:
        # SMS-AUTO-6: case/separator-blind, so a filter written as
        # "confirmed" still finds rows stored before normalisation.
        from app.services.appointment_status import canonical_status

        stmt = stmt.where(func.lower(Appointment.status) == canonical_status(status).lower())
    if date_from is not None:
        stmt = stmt.where(Appointment.date >= date_from)
    if date_to is not None:
        stmt = stmt.where(Appointment.date <= date_to)
    stmt = stmt.order_by(Appointment.date.asc(), Appointment.start_time.asc())

    records = db.execute(stmt).all()

    # Batch enrichment (one query per dimension → no per-block N+1).
    today = datetime.now(timezone.utc).date()
    patient_ids = {a.patient_id for a, *_ in records if a.patient_id is not None}
    appt_ids = [a.id for a, *_ in records]
    # MA-1: ``has_alert`` used to be derived from ``patient_alerts`` alone, so a
    # patient with three Medical History YES answers and no free-text alert was
    # reported as having none — and every consumer fanned out two list calls per
    # patient to find out otherwise. The shared summary reads both tables in
    # four statements for the whole feed, and MA-2 hands the block its tooltip.
    from app.services import medical_alert_summary_service as alert_summary_svc  # noqa: PLC0415

    alert_summaries = alert_summary_svc.summarize(db, tenant_id, patient_ids) if patient_ids else {}
    # LAB-3: lab block on the feed — vendor names in one batched query.
    from app.services import lab_tracking_service as lab_svc  # noqa: PLC0415

    lab_names = lab_svc.vendor_names(db, {a.lab_vendor_id for a, *_ in records if a.lab_vendor_id})
    # RP-10/RP-11: ``account_balance`` is the account total (every member of the
    # patient's ``account_id``), ``patient_balance`` the patient's own figure, and
    # the block carries the typed guarantor — still one batched pass.
    from app.services import family_account_service  # noqa: PLC0415

    feed_patients = {p.id: p for _a, p, *_ in records if p is not None}
    account_ids = {p.account_id for p in feed_patients.values() if p.account_id is not None}
    member_rows = db.execute(
        select(Patient.id, Patient.account_id).where(Patient.account_id.in_(account_ids))
    ).all() if account_ids else []
    balances = _batch_balances(db, patient_ids | {pid for pid, _ in member_rows})
    account_totals: dict[int, Decimal] = {}
    for pid, acc_id in member_rows:
        account_totals[acc_id] = account_totals.get(acc_id, Decimal(0)) + balances.get(pid, Decimal(0))
    guarantors = family_account_service.guarantors_for(db, feed_patients.values())
    # SCHED-PT-1: pending treatment in one grouped statement for the whole feed.
    from app.services import treatment_service  # noqa: PLC0415

    pending_tx = treatment_service.pending_summary(db, tenant_id, patient_ids)
    services = _batch_service_summary(db, appt_ids)
    eligibility = _batch_eligibility(db, patient_ids)
    actor_ids = {a.created_by for a, *_ in records if a.created_by} | {
        a.updated_by for a, *_ in records if a.updated_by}
    names = resolve_user_names(db, actor_ids)

    out: list[dict] = []
    for appt, patient, provider, operatory in records:
        bal = balances.get(appt.patient_id)
        out.append({
            "id": appt.id,
            "patient_id": appt.patient_id,
            "patient_name": _patient_name(patient),
            "provider_id": appt.provider_id,
            "provider_name": provider.name if provider else None,
            "operatory_id": appt.operatory_id,
            "operatory_name": operatory.name if operatory else None,
            "office_id": appt.office_id,
            "date": appt.date,
            "start_time": appt.start_time,
            "end_time": appt.end_time,
            "duration": appt.duration,
            "status": appt.status,
            "procedure_label": appt.procedure_label,
            "is_missed": appt.is_missed,
            "is_cancelled": appt.is_cancelled,
            "is_blocked": appt.is_blocked,
            "is_posted": appt.is_posted,
            "is_archived": appt.is_archived,
            "posted_on": appt.posted_on,
            "confirmed_on": appt.confirmed_on,
            "checked_in_on": appt.checked_in_on,
            "checked_out_on": appt.checked_out_on,
            # G1/G2/G4/G5 enrichment.
            "has_alert": bool(alert_summaries.get(appt.patient_id, {}).get("alert_count"))
            if appt.patient_id else False,
            # MA-2: "Allergic To: Aspirin; Check, if applicable: Cardiac Pacemaker".
            "alert_summary": alert_summaries.get(appt.patient_id, {}).get("summary_text")
            if appt.patient_id else None,
            "alert_count": alert_summaries.get(appt.patient_id, {}).get("alert_count", 0)
            if appt.patient_id else 0,
            "patient_age": _age(patient.dob, today) if patient else None,
            "patient_gender": patient.gender if patient else None,
            "responsible_party_id": patient.responsible_party_id if patient else None,
            "service_summary": services.get(appt.id),
            "insurance_eligibility": eligibility.get(appt.patient_id) if appt.patient_id else None,
            "account_balance": (
                account_totals.get(patient.account_id, bal) if patient is not None
                and patient.account_id is not None else bal
            ) if bal is not None else None,
            "patient_balance": bal,
            "account_id": patient.account_id if patient else None,
            "guarantor": _short_guarantor(guarantors.get(patient.id)) if patient else None,
            "pending_tx_count": pending_tx.get(appt.patient_id, {}).get("count", 0),
            "pending_tx_scheduled_count":
                pending_tx.get(appt.patient_id, {}).get("scheduled_count", 0),
            "pending_tx_fee": pending_tx.get(appt.patient_id, {}).get("total_fee", Decimal("0.00")),
            "created_by": appt.created_by,
            "created_by_name": names.get(appt.created_by) if appt.created_by else None,
            "updated_by": appt.updated_by,
            "updated_by_name": names.get(appt.updated_by) if appt.updated_by else None,
            "cancellation_note": appt.cancellation_note,
            "cancellation_reason": appt.cancellation_reason,
            "add_to_call_list": appt.add_to_call_list,
            # LAB-3
            "has_lab": bool(appt.has_lab),
            "lab_vendor_id": appt.lab_vendor_id,
            "lab_vendor_name": lab_names.get(appt.lab_vendor_id) if appt.lab_vendor_id else None,
            "lab_dds": appt.lab_dds,
            "lab_cost": appt.lab_cost,
            "lab_short_notice": bool(appt.lab_short_notice),
            "lab_sent_on": appt.lab_sent_on,
            "lab_due_on": appt.lab_due_on,
            "lab_received_on": appt.lab_received_on,
            "lab_status": lab_svc.derive_lab_status(
                appt.lab_sent_on, appt.lab_due_on, appt.lab_received_on, today,
            ) if appt.has_lab else None,
        })
    return out


def _appointment_in_tenant(db: Session, appt_id: str, tenant_id: int) -> Appointment:
    appt = db.get(Appointment, appt_id)
    if appt is None:
        raise NotFoundError(f"Appointment '{appt_id}' was not found")
    office = db.get(Office, appt.office_id)
    if office is None or office.tenant_id != tenant_id:
        raise ForbiddenError("Appointment does not belong to the authenticated tenant")
    return appt


def update_status(
    db: Session, tenant_id: int, appt_id: str, status: str,
    *, cancellation_note: str | None = None, cancellation_reason: str | None = None,
    add_to_call_list: bool | None = None, actor_id: int | None = None,
) -> Appointment:
    appt = _appointment_in_tenant(db, appt_id, tenant_id)
    apply_status(
        db, appt, status, cancellation_note=cancellation_note,
        cancellation_reason=cancellation_reason, add_to_call_list=add_to_call_list,
        actor_id=actor_id,
    )
    db.commit()
    db.refresh(appt)
    return appt


def apply_status(
    db: Session, appt: Appointment, status: str,
    *, cancellation_note: str | None = None, cancellation_reason: str | None = None,
    add_to_call_list: bool | None = None, actor_id: int | None = None,
) -> Appointment:
    """The status transition without the commit — shared by the scheduler
    PATCH and the SMS reply webhook (SMS-AUTO-1), so a texted NO releases the
    plan items it booked exactly like a Cancel click does.

    SMS-AUTO-6: the stored status is folded onto the canonical spelling
    (``appointment_status.canonical_status``) so reports never depend on casing.
    """
    from app.services.appointment_status import canonical_status

    was_live = not appt.is_archived and not appt.is_cancelled
    normalized = status.strip().lower().replace(" ", "_").replace("-", "_")
    appt.status = canonical_status(status)
    stamp_field = _STATUS_STAMP.get(normalized)
    if stamp_field is not None:
        setattr(appt, stamp_field, datetime.now(timezone.utc))
    appt.is_missed = normalized in _MISSED
    appt.is_cancelled = normalized in _CANCELLED
    # SCHED G3: persist cancellation metadata when provided (Cancel dialog).
    if cancellation_note is not None:
        appt.cancellation_note = cancellation_note
    if cancellation_reason is not None:
        appt.cancellation_reason = cancellation_reason
    if add_to_call_list is not None:
        appt.add_to_call_list = add_to_call_list
    if actor_id is not None:
        appt.updated_by = actor_id
    # PLAN-APPT-1: cancelling releases the plan items it booked (they go back to
    # the status they held before); un-cancelling books them again.
    if hasattr(appt, "updated_at"):
        appt.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    from app.services.appointment_service import sync_appointment_items

    sync_appointment_items(db, appt, was_live=was_live)
    return appt


def restore_appointment(
    db: Session, tenant_id: int, appt_id: str, *, actor_id: int | None = None
) -> Appointment:
    """SCHED-DEL-2: put a soft-deleted appointment back on the calendar.

    Idempotent — restoring a live appointment is a no-op rather than an error, so
    a double-click on Undo does not 409.
    """
    appt = _appointment_in_tenant(db, appt_id, tenant_id)
    if appt.is_archived:
        appt.is_archived = False
        if actor_id is not None:
            appt.updated_by = actor_id
        from app.services.appointment_service import sync_appointment_items

        sync_appointment_items(db, appt, was_live=False)
        db.commit()
        db.refresh(appt)
    return appt


def get_patient_context(db: Session, patient_id: int, tenant_id: int) -> dict:
    patient = db.execute(
        select(Patient).where(Patient.id == patient_id, Patient.tenant_id == tenant_id)
    ).scalar_one_or_none()
    if patient is None:
        raise NotFoundError(f"Patient '{patient_id}' was not found")

    # AL-12: the ledger title row shows "Prim. Ins" and the plan name, so the
    # context carries the plan/group identity alongside the carrier — not just
    # its id.
    insurance_rows = db.execute(
        select(
            PatientInsurance.insurance_type, PatientInsurance.ins_plan_id,
            InsuranceCarrier.name, InsurancePlan.group_number, InsurancePlan.plan_type,
            PatientInsurance.legacy_plan_type,
        )
        .outerjoin(InsurancePlan, InsurancePlan.id == PatientInsurance.ins_plan_id)
        .outerjoin(InsuranceCarrier, InsuranceCarrier.id == InsurancePlan.carrier_id)
        .where(PatientInsurance.patient_id == patient_id, PatientInsurance.is_active.is_(True))
    ).all()

    # PE-3: fold opening A/R buckets in so the Edit form hydrates from one call.
    from app.services import patient_intake_service, patient_overview_service

    insurance = [
        {
            "insurance_type": t, "ins_plan_id": pid, "carrier_name": cname,
            "group_number": gnum, "plan_type": ptype, "legacy_plan_type": legacy_type,
            # The legacy title row prints the plan by carrier + group; there is no
            # separate plan-name column in the migrated schema.
            "plan_name": " ".join(x for x in (cname, gnum) if x) or None,
        }
        for t, pid, cname, gnum, ptype, legacy_type in insurance_rows
    ]
    # AL-12: "Responsible: <name>" in the ledger title row. RP-2: resolved from
    # the typed guarantor columns — a self-guarantor's own id is no longer looked
    # up in the responsible_parties table (where it named another family).
    from app.services import family_account_service  # noqa: PLC0415

    guarantor = family_account_service.guarantor_payload(db, patient)
    responsible_party = None
    if guarantor["kind"] != "unresolved" and guarantor["id"] is not None:
        responsible_party = {
            "id": guarantor["id"],
            "kind": guarantor["kind"],
            "legacy_id": guarantor["legacy_id"],
            "name": " ".join(p for p in (guarantor["first_name"], guarantor["last_name"]) if p).strip()
            or None,
            "relationship": patient.responsible_party_relationship,
            "home_phone": guarantor["home_phone"],
        }

    from app.services import medical_alert_summary_service as alert_summary_svc  # noqa: PLC0415

    return {
        "patient": patient,
        "balance": balance_service.get_patient_balance(db, patient_id, tenant_id),
        # MA-2: the appointment Details pop-out reads the alerts from here.
        "medical_alerts": alert_summary_svc.summarize_one(db, tenant_id, patient_id),
        "insurance": insurance,
        # AL-12: the primary plan the title row links to (first active D-tier slot).
        "primary_insurance": next(
            (i for i in insurance if (i["insurance_type"] or "").lower() == "primary"),
            insurance[0] if insurance else None,
        ),
        "responsible_party": responsible_party,
        "responsible_party_id": patient.responsible_party_id,
        "account_id": patient.account_id,
        "guarantor": guarantor,
        "visit": {
            "first_visit": patient.first_visit,
            "last_visit": patient.last_visit,
            "next_recall": patient.next_recall,
        },
        "opening_balance": patient_intake_service.get_opening_balance(db, patient_id, tenant_id),
    }
