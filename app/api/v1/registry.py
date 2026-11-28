"""Declarative registry of every CRUD entity exposed in API v1.

Each ``CrudConfig`` is one table's full CRUD surface. Schemas are generated from
the model by :func:`app.schemas.factory.build_schemas`; the router factory turns
the config into 5 routes. Adding an entity = adding one ``_cfg(...)`` row.

Tenancy: models carrying ``tenant_id`` are auto-scoped. Child tables that don't
(e.g. ``patient_alerts``) expose their parent FK as a ``filter`` so the frontend
always narrows by patient/office within the authenticated tenant.
"""

from __future__ import annotations

import dataclasses
from datetime import date as _date
from typing import Optional

from fastapi import APIRouter
from pydantic import Field

from app.crud.base import CRUDBase
from app.services.operatory_service import OperatoryCRUD
from app.crud.router_factory import CrudConfig, register_crud
from app.db import models as m
from app.schemas.factory import build_schemas
from app.services.office_scope_service import OfficeCRUD as OfficeScopeOfficeCRUD
from app.services.office_scope_service import OfficeScopeSpec

# OFF-SCOPE-1/2/4/11: reusable office-scope specs. Day-data lists narrow to the
# caller's assigned offices by default and exclude null-office rows; catalog
# lists narrow the same way but keep null-office (global) rows (include_global
# default true). ``_POS`` marks a point-of-service create whose office is
# required when ``OFFICE_REQUIRE_POS_OFFICE`` is on (OFF-SCOPE-11).
_DAY = OfficeScopeSpec(kind="day_data")
_CATALOG = OfficeScopeSpec(kind="catalog")
_POS = OfficeScopeSpec(kind="day_data", require_on_create=True)
from app.services.enrich_service import (
    enrich_insurance_plan,
    enrich_ortho_plan,
    enrich_patient_carrier,
    enrich_patient_insurance,
    enrich_patient_office,
    enrich_patient_procedure,
    enrich_patient_provider,
    enrich_payment_plan,
    enrich_office,
    enrich_provider,
    enrich_treatment_plan,
)
from app.services.billing_service import LedgerInsuranceDetailCRUD
from app.services.claim_form_service import InsuranceClaimCRUD
from app.services.insurance_plan_service import (
    InsuranceCoverageRuleCRUD,
    InsurancePlanFrequencyGroupCRUD,
)
from app.services.insurance_service import (
    EmployerCRUD,
    InsuranceCarrierCRUD,
    InsurancePlanCRUD,
)
# EDIT-PLAN-3/4/5: the affected-treatment-plans filter, the subscriber read
# that names the plan's group number, and the plan write permissions.
from app.services import permission_service
from app.services.enrich_service import enrich_insurance_subscriber
from app.services.treatment_service import TreatmentPlanCRUD
from app.schemas.insurance import (
    InsuranceSubscriberCreate,
    InsuranceSubscriberRead,
    InsuranceSubscriberUpdate,
)
from app.schemas.prescription import PrescriptionCreate, PrescriptionRead, PrescriptionUpdate
from app.services.prescription_service import PrescriptionCRUD
from app.services.medical_history_service import (
    PatientMedicalAlertCRUD,
    PatientQuestionnaireResponseCRUD,
    enrich_medical_alerts,
    enrich_questionnaire_responses,
    PatientAlertCRUD,
)
from app.services.fee_schedule_service import (
    FeeScheduleAssignmentCRUD,
    FeeScheduleCRUD,
    FeeScheduleEntryCRUD,
)
from app.services.patient_procedure_service import PatientProcedureCRUD
from app.services.payment_plan_service import PaymentPlanCRUD
from app.services.provider_directory_service import ProviderCRUD
from app.services.patient_note_service import PatientNoteCRUD, enrich_patient_notes
from app.services.sms_service import SmsMessageCRUD, enrich_sms_messages
from app.schemas.sms import (
    EmailMessageCreate,
    EmailMessageRead,
    EmailMessageUpdate,
    SmsMessageCreate,
    SmsMessageRead,
    SmsMessageUpdate,
    SmsTemplateCreate,
    SmsTemplateRead,
    SmsTemplateUpdate,
)
from app.services.patient_service import PatientCRUD, PatientInsuranceCRUD
from app.services.perio_service import PerioExamCRUD, PerioExamDetailCRUD, attach_actor_names
from app.services.prescription_library_service import PrescriptionLibraryCRUD
from app.services.note_macro_service import NoteMacroCRUD, enrich_note_macros
from app.schemas.progress_notes import NoteMacroCreate, NoteMacroRead, NoteMacroUpdate
from app.schemas.procedure_setup import (
    PrescriptionLibraryCreate,
    PrescriptionLibraryRead,
    PrescriptionLibraryUpdate,
)
from app.services.progress_notes_service import ProgressNoteCRUD, enrich_progress_notes
from app.services.procedure_rules_service import ProcedureTemplateCRUD
from app.services.treatment_service import (
    TreatmentPlanInsuranceDetailCRUD,
    TreatmentPlanItemCRUD,
    enrich_treatment_plan_item,
)
from app.services.appointment_service import AppointmentCRUD, AppointmentProcedureCRUD
from app.schemas.appointment import (
    AppointmentCreate,
    AppointmentRead,
    AppointmentUpdate,
    LabCreate,
    LabRead,
    LabUpdate,
)
from app.services.lab_tracking_service import LabCRUD, enrich_appointments
from app.schemas.fee_schedule import (
    FeeScheduleCreate,
    FeeScheduleRead,
    FeeScheduleUpdate,
)
from app.schemas.insurance import (
    EmployerCreate,
    EmployerRead,
    EmployerUpdate,
    InsuranceCarrierCreate,
    InsuranceCarrierRead,
    InsuranceCarrierUpdate,
    InsuranceCoverageRuleCreate,
    InsuranceCoverageRuleRead,
    InsuranceCoverageRuleUpdate,
    InsurancePlanCreate,
    InsurancePlanFrequencyGroupCreate,
    InsurancePlanFrequencyGroupRead,
    InsurancePlanFrequencyGroupUpdate,
    InsurancePlanRead,
    InsurancePlanUpdate,
)
from app.schemas.perio import (
    PerioChartSettingCreate,
    PerioChartSettingRead,
    PerioChartSettingUpdate,
    PerioChartTemplateCreate,
    PerioChartTemplateRead,
    PerioChartTemplateUpdate,
    PerioExamCreate,
    PerioExamDetailCreate,
    PerioExamDetailRead,
    PerioExamDetailUpdate,
    PerioExamRead,
    PerioExamUpdate,
)
from app.schemas.enriched import (
    OfficeRead,
    InsuranceClaimCreate,
    InsuranceClaimRead,
    InsuranceClaimUpdate,
    PatientPaymentCreate,
    PatientPaymentRead,
    PatientPaymentUpdate,
    PatientProcedureCreate,
    PatientProcedureRead,
    PatientProcedureUpdate,
    PatientInsuranceRead,
    ProviderRead,
    TreatmentPlanCreate,
    TreatmentPlanRead,
    TreatmentPlanUpdate,
)
from app.schemas.patient import PatientCreate, PatientRead, PatientUpdate
from app.schemas.patient_note import (
    PatientNoteCreate,
    PatientNoteRead,
    PatientNoteUpdate,
)
from app.schemas.payment_plan import (
    OrthoPlanCreate,
    OrthoPlanRead,
    OrthoPlanUpdate,
    PatientPaymentPlanCreate,
    PatientPaymentPlanRead,
    PatientPaymentPlanUpdate,
)
from app.schemas.patient_catalog import (
    PatientMedicalAlertCreate,
    PatientMedicalAlertRead,
    PatientMedicalAlertUpdate,
    PatientQuestionnaireResponseCreate,
    PatientQuestionnaireResponseRead,
    PatientQuestionnaireResponseUpdate,
)
from app.schemas.progress_notes import (
    ProgressNoteCreate,
    ProgressNoteRead,
    ProgressNoteUpdate,
)
from app.schemas.treatment import (
    TreatmentPlanItemCreate,
    TreatmentPlanItemRead,
    TreatmentPlanItemUpdate,
)
from app.schemas.procedure_code import (
    ProcedureCodeCreate,
    ProcedureCodeRead,
    ProcedureCodeUpdate,
)
from app.schemas.signature import (
    PatientConsentCreate,
    PatientConsentRead,
    PatientConsentUpdate,
    PatientSignatureCreate,
    PatientSignatureRead,
    PatientSignatureUpdate,
)
from app.services.signature_service import (
    PatientConsentCRUD,
    PatientSignatureCRUD,
    enrich_patient_consents,
    enrich_patient_signatures,
)

_DEFAULT_SORT = ("created_at", "id")


def _cfg(
    model: type,
    name: str,
    prefix: str,
    tag: str,
    singular: str,
    plural: str,
    *,
    pk_type: type = int,
    pk_name: str = "id",
    search: tuple[str, ...] = (),
    search_relations: tuple[tuple[str, type, tuple[str, ...]], ...] = (),
    sortable: tuple[str, ...] = _DEFAULT_SORT,
    filters: tuple[str, ...] = (),
    ranges: tuple[str, ...] = (),
    soft_field: str | None = "is_active",
    soft_value: bool = False,
    default_sort: str = "created_at",
    read_exclude: tuple[str, ...] = (),
    hide_soft_deleted: bool = False,
    crud_class: type[CRUDBase] = CRUDBase,
    office_scope: OfficeScopeSpec | None = None,
    write_permissions: tuple[str, ...] = (),
    create_permissions: tuple[str, ...] = (),
    update_permissions: tuple[str, ...] = (),
    delete_permissions: tuple[str, ...] = (),
    extra_filters: tuple[tuple[str, type], ...] = (),
) -> CrudConfig:
    create_s, update_s, read_s = build_schemas(model, name, read_exclude=read_exclude)
    return CrudConfig(
        model=model,
        create_schema=create_s,
        update_schema=update_s,
        read_schema=read_s,
        prefix=prefix,
        tag=tag,
        singular=singular,
        plural=plural,
        pk_type=pk_type,
        pk_name=pk_name,
        search_fields=search,
        search_relations=search_relations,
        sortable_fields=sortable,
        filter_fields=filters,
        range_fields=ranges,
        soft_delete_field=soft_field,
        soft_delete_value=soft_value,
        default_sort=default_sort,
        hide_soft_deleted=hide_soft_deleted,
        crud_class=crud_class,
        office_scope=office_scope,
        write_permissions=write_permissions,
        create_permissions=create_permissions,
        update_permissions=update_permissions,
        delete_permissions=delete_permissions,
        extra_filters=extra_filters,
    )


# PROV-3: built once so the OpenAPI components ``ProviderCreate``/``ProviderUpdate``
# are defined exactly once (the read is the enriched one from schemas.enriched).
_PROVIDER_CREATE, _PROVIDER_UPDATE, _ = build_schemas(m.Provider, "Provider")
# OFF-QA-16: the delete stamp is server-owned (DELETE /offices/{id} sets it,
# reactivating clears it), so it is never writable.
_OFFICE_SERVER_FIELDS = ("deleted_at", "deleted_by", "deleted_operatory_ids")
_OFFICE_CREATE, _OFFICE_UPDATE, _ = build_schemas(
    m.Office, "Office", create_exclude=_OFFICE_SERVER_FIELDS, update_exclude=_OFFICE_SERVER_FIELDS,
)
_OPERATORY_CREATE, _, _ = build_schemas(m.Operatory, "Operatory")


class OperatoryCreate(_OPERATORY_CREATE):  # type: ignore[valid-type, misc]
    id: Optional[str] = Field(
        None, max_length=50,
        description="OFF-QA-11: omit to let the server mint op-{office_id}-{n}; "
                    "an explicit id (e.g. an imported legacy id) is kept.",
    )

# ── Organisation ───────────────────────────────────────────────────────────
_ORG = [
    _cfg(m.Tenant, "Tenant", "tenants", "Organization", "tenant", "tenants",
         search=("name", "code"), filters=("is_active",)),
    # PRINT-2: ``OfficeRead`` carries the resolved print branding (logo_url +
    # letterhead) so a printed header needs no second lookup.
    CrudConfig(
        model=m.Office,
        create_schema=_OFFICE_CREATE,
        update_schema=_OFFICE_UPDATE,
        read_schema=OfficeRead,
        prefix="offices", tag="Organization",
        singular="office", plural="offices",
        search_fields=("name", "office_code", "city"),
        sortable_fields=_DEFAULT_SORT,
        filter_fields=("is_active", "office_group_id"),
        # OFF-SCOPE-8: assigned_to_me=true narrows to the caller's offices (opt-in;
        # the default list stays tenant-wide — it is the badge label table, so
        # list_scope_only keeps the generic office narrowing off).
        extra_filters=(("assigned_to_me", bool),),
        read_enrich=enrich_office,
        crud_class=OfficeScopeOfficeCRUD,
        office_scope=OfficeScopeSpec(list_scope_only=True),
        # OFF-QA-15/17: DELETE is the bespoke route in api/v1/office_setup.py
        # (dependency check, ?force, ?hard) under the same operation id.
        generate_delete=False,
    ),
    # PROV-1: ProviderCRUD widens ``?office_id=`` to the provider_offices join ∪ the
    # legacy home-office scalar — a provider serves many offices, so the scalar
    # alone returned an empty list for most offices.
    # PROV-3: ``role`` is canonicalised on write and the derived ``provider_kind``
    # rides on the read, so the "doctors here, hygienists there" split stops
    # being a client-side heuristic over free text. ``?role=`` filters on the
    # stored value; run scripts/normalize_provider_roles.py so it is uniform.
    CrudConfig(
        model=m.Provider,
        create_schema=_PROVIDER_CREATE,
        update_schema=_PROVIDER_UPDATE,
        read_schema=ProviderRead,
        prefix="providers", tag="Organization",
        singular="provider", plural="providers",
        pk_type=str, pk_name="id",
        search_fields=("name", "specialty", "npi"),
        sortable_fields=_DEFAULT_SORT,
        filter_fields=("office_id", "is_active", "role"),
        # FSW-6: ``?office_ids=1,9`` = providers serving ANY of those offices
        # (assigned ∪ home), each read carrying ``served_office_ids``.
        extra_filters=(("office_ids", str),),
        default_sort="created_at",
        read_enrich=enrich_provider,
        crud_class=ProviderCRUD,
    ),
    # OFF-QA-11: ``id`` is optional on create — the server mints ``op-{office}-{n}``.
    dataclasses.replace(
        _cfg(m.Operatory, "Operatory", "operatories", "Organization", "operatory", "operatories",
             pk_type=str, search=("name",), filters=("office_id", "is_active"), office_scope=_DAY,
             crud_class=OperatoryCRUD),
        create_schema=OperatoryCreate,
    ),
    _cfg(m.UserOffice, "UserOffice", "user-offices", "Organization", "user_office", "user_offices",
         filters=("user_id", "office_id"), soft_field=None),
    _cfg(m.OfficeGroup, "OfficeGroup", "office-groups", "Organization", "office_group", "office_groups",
         search=("name",), soft_field=None),
]

# ── Patients ───────────────────────────────────────────────────────────────
_PATIENTS = [
    # Custom crud_class auto-generates chart_no when omitted (GAP-AP-14). New
    # Add-Patient columns (pronouns/fee_schedule_id/patient_types/… ) are picked up
    # automatically by build_schemas — no schema hand-edits needed.
    CrudConfig(
        model=m.Patient,
        create_schema=PatientCreate,
        update_schema=PatientUpdate,
        read_schema=PatientRead,
        prefix="patients", tag="Patients",
        singular="patient", plural="patients",
        # MH-9: staff search by chart number and by phone as well as by name;
        # PatientCRUD ranks the hits and understands the "Last, First" form.
        search_fields=("first_name", "last_name", "chart_no", "email", "phone",
                       "cell_phone", "work_phone"),
        sortable_fields=("created_at", "id", "last_name", "first_name", "dob"),
        # PT-SEARCH-1/2: ``legacy_id`` (exact, trimmed — resolved by PatientCRUD)
        # and ``id`` are list filters so a Patient-ID / Legacy-ID search shares
        # the paged + office/active-filtered code path of every other mode;
        # ``?ids=`` is the batch form.
        filter_fields=("home_office_id", "is_active", "preferred_provider_id", "chart_no",
                       "dob", "ssn", "medicaid_id", "email", "phone", "gender",
                       "patient_type", "responsible_party_id", "preferred_hygienist_id",
                       "fee_schedule_id", "legacy_id", "id",
                       # RP-12: typed account / guarantor filters.
                       "account_id", "guarantor_patient_id", "guarantor_party_id"),
        range_fields=("created_at", "dob"),
        # OFF-SCOPE-5: seen_at_office_id (join appointments/procedures) and
        # search_scope (current|all|group) — resolved by PatientCRUD.
        # RP-12: account_no (or migrated RPID) and guarantor_name, resolved by PatientCRUD.
        extra_filters=(("seen_at_office_id", int), ("search_scope", str),
                       ("account_no", str), ("guarantor_name", str)),
        default_sort="created_at",
        id_in_param=True,
        crud_class=PatientCRUD,
        read_enrich=enrich_patient_office,  # LEG-16: home_office_name/code
        # OFF-SCOPE-1/5: the chart is organisation-wide, so patients are NOT
        # narrowed to the caller's offices by default (patient search stays "All
        # offices"). An explicit ``?home_office_id=`` is still validated against
        # the caller's assignments, and office_ids/all_offices work; the
        # ``seen_at_office_id`` / ``search_scope`` contract (OFF-SCOPE-5) is
        # resolved by PatientCRUD. OFF-SCOPE-6: GET /patients/{id} enforces
        # per-chart visibility for callers without patients:view_cross_office.
        office_scope=OfficeScopeSpec(field="home_office_id", kind="day_data",
                                     default_narrow=False, enforce_patient_visibility=True),
        # ACCESS-RIGHTS C1: deleting a patient is high-risk; gate DELETE on its own
        # right (create/update stay on the role check).
        delete_permissions=("patient_delete_patient_information",),
    ),
    # legacy_plan_type ("D"/"M") + insurance_type ("primary"…) address one slot
    # (INS-PT); is_active toggles a slot on/off.
    # PatientInsuranceCRUD enforces the Coverage Type panel's ordinal integrity:
    # an active secondary slot requires an active primary of the same plan type.
    # TX-MAX-3: the read carries the effective benefit figures (claims-derived
    # remaining max, benefit year, stale-column flag) the estimate engine uses.
    dataclasses.replace(
        _cfg(m.PatientInsurance, "PatientInsurance", "patient-insurance", "Patients",
             "patient_insurance", "patient_insurance",
             filters=("patient_id", "insurance_type", "ins_plan_id",
                      "legacy_plan_type", "is_active"),
             crud_class=PatientInsuranceCRUD,
             # ACCESS-RIGHTS C1: DELETE = removing a patient's insurance plan link.
             delete_permissions=("patient_delete_patient_insurance_plan_information",)),
        read_schema=PatientInsuranceRead,
        read_enrich=enrich_patient_insurance,
    ),
    # MA-2: ``?patient_ids=`` bulk read; PatientAlertCRUD scopes tenancy through
    # the owning patient (the table has no tenant_id column).
    CrudConfig(
        model=m.PatientAlert,
        create_schema=build_schemas(m.PatientAlert, "PatientAlert")[0],
        update_schema=build_schemas(m.PatientAlert, "PatientAlert")[1],
        read_schema=build_schemas(m.PatientAlert, "PatientAlert")[2],
        prefix="patient-alerts", tag="Patients",
        singular="patient_alert", plural="patient_alerts",
        sortable_fields=_DEFAULT_SORT,
        filter_fields=("patient_id", "is_active"),
        extra_filters=(("patient_ids", str),),
        crud_class=PatientAlertCRUD,
    ),
    _cfg(m.AccountNote, "AccountNote", "account-notes", "Patients",
         "account_note", "account_notes", filters=("patient_id",), soft_field=None),
    # MH-6/MH-7: ``signature_type`` separates a medical-history signature from a
    # consent or financial one, and DELETE is now a soft delete (``is_active``)
    # so a cleared signature is representable instead of destroyed - the void
    # endpoint (/patient-signatures/{id}/void) is the attributable form.
    # Topaz capture (SIG-1..9): the read excludes ``sig_string`` (SIG-4),
    # PatientSignatureCRUD encrypts it at rest, binds progress_note_id/consent_id
    # (SIG-7), scopes tenancy through the patient, writes the audit trail
    # (SIG-8) and honours ``?include_image=false`` (SIG-9).
    CrudConfig(
        model=m.PatientSignature,
        create_schema=PatientSignatureCreate,
        update_schema=PatientSignatureUpdate,
        read_schema=PatientSignatureRead,
        prefix="patient-signatures", tag="Patients",
        singular="patient_signature", plural="patient_signatures",
        sortable_fields=_DEFAULT_SORT,
        filter_fields=("patient_id", "signature_type", "is_user_sig", "is_active",
                       "content_hash", "device_source", "progress_note_id", "consent_id",
                       "claim_id", "signer_provider_id"),
        # SIG-9 follow-up: ``signature_types=a,b`` + ``latest_per_type=true`` let the
        # claim pre-flight fetch the three on-file rows in one small call.
        extra_filters=(("include_image", bool), ("signature_types", str), ("latest_per_type", bool)),
        soft_delete_field="is_active", soft_delete_value=False,
        crud_class=PatientSignatureCRUD,
        read_enrich=enrich_patient_signatures,
    ),
    # PLAN-7: per-patient consent capture (template rendered with patient/plan data,
    # optionally signed + stored). Distinct from tenant-level account consents.
    # SIG-4/7: ``sig_string`` off the read, ``signature_status`` derived on it.
    CrudConfig(
        model=m.PatientConsent,
        create_schema=PatientConsentCreate,
        update_schema=PatientConsentUpdate,
        read_schema=PatientConsentRead,
        prefix="patient-consents", tag="Patients",
        singular="patient_consent", plural="patient_consents",
        sortable_fields=_DEFAULT_SORT,
        filter_fields=("patient_id", "plan_id", "template_id", "status", "signature_method"),
        # CS-5: ``?include_signature=false`` keeps the history grid light.
        extra_filters=(("include_signature", bool),),
        soft_delete_field="is_deleted", soft_delete_value=True,
        crud_class=PatientConsentCRUD,
        read_enrich=enrich_patient_consents,
    ),
    # MH-6: a medical_history_records row is one *version* of a patient's medical
    # history - the thing a signature attests to. ``content_hash`` is the
    # fingerprint shared with patient_signatures.
    _cfg(m.MedicalHistoryRecord, "MedicalHistoryRecord", "medical-history-records", "Patients",
         "medical_history_record", "medical_history_records",
         filters=("patient_id", "signature_id", "scope", "content_hash",
                  "source_patient_id"),
         soft_field="is_archived", soft_value=True),
    _cfg(m.Referral, "Referral", "referrals", "Patients", "referral", "referrals",
         search=("first_name", "last_name", "specialty", "practice_name"),
         # Left-rail SEARCH ON (referral_type direction) + TYPE (reason_code) server filters.
         # PO-6: legacy_id lets the FE resolve patients.referred_by (a legacy referral id).
         filters=("patient_id", "office_id", "referral_type", "reason_code", "legacy_id"),
         soft_field=None, office_scope=_CATALOG),
    # NOTE-DOC-1: a note can reference an uploaded document. PatientNoteCRUD
    # enforces that the document is in the same tenant and on the same patient;
    # enrich_patient_notes denormalises it onto the read so the Notes list renders
    # a view/download link without a per-row GET /patient-documents/{id}.
    CrudConfig(
        model=m.PatientNote,
        create_schema=PatientNoteCreate,
        update_schema=PatientNoteUpdate,
        read_schema=PatientNoteRead,
        prefix="patient-notes", tag="Patients",
        singular="patient_note", plural="patient_notes",
        sortable_fields=_DEFAULT_SORT,
        filter_fields=("patient_id", "note_type", "is_deleted", "is_archived", "document_id",
                       "office_id"),
        soft_delete_field="is_deleted", soft_delete_value=True,
        crud_class=PatientNoteCRUD,
        read_enrich=enrich_patient_notes,
        office_scope=_POS,
    ),
    _cfg(m.PatientRecall, "PatientRecall", "patient-recalls", "Patients",
         "patient_recall", "patient_recalls", filters=("patient_id", "status", "is_active"),
         office_scope=_POS),
    # GAP-AP-16: per-patient Yes/No medical-alert responses (MEDALERT catalog).
    # LEG-2: custom schemas constrain response to the tri-state yes|no|unknown.
    # MH-12/MH-14: PatientMedicalAlertCRUD enforces the contradiction rules and
    # propagates a flagged Yes answer into patient_alerts on the *generic*
    # resource too, so no client can route around the composite write; the
    # read denormalises the Setup catalog's flash-alert/charge-block flags.
    CrudConfig(
        model=m.PatientMedicalAlert,
        create_schema=PatientMedicalAlertCreate,
        update_schema=PatientMedicalAlertUpdate,
        read_schema=PatientMedicalAlertRead,
        prefix="patient-medical-alerts", tag="Patients",
        singular="patient_medical_alert", plural="patient_medical_alerts",
        filter_fields=("patient_id", "alert_code", "response", "is_active"),
        extra_filters=(("patient_ids", str),),
        default_sort="created_at",
        crud_class=PatientMedicalAlertCRUD,
        read_enrich=enrich_medical_alerts,
        # RBAC-6: a per-row answer write is a medical-history edit.
        write_permissions=permission_service.MEDICAL_HISTORY_WRITE,
    ),
    # GAP-AP-17: per-patient Dental/Medical questionnaire answers.
    # MH-8: updated_by / answered_at + the resolved "Modified By" name.
    CrudConfig(
        model=m.PatientQuestionnaireResponse,
        create_schema=PatientQuestionnaireResponseCreate,
        update_schema=PatientQuestionnaireResponseUpdate,
        read_schema=PatientQuestionnaireResponseRead,
        prefix="patient-questionnaire-responses", tag="Patients",
        singular="patient_questionnaire_response", plural="patient_questionnaire_responses",
        sortable_fields=_DEFAULT_SORT,
        filter_fields=("patient_id", "questionnaire_type", "question_code", "is_active"),
        default_sort="created_at",
        crud_class=PatientQuestionnaireResponseCRUD,
        read_enrich=enrich_questionnaire_responses,
        # RBAC-6: a per-row answer write is a medical-history edit.
        write_permissions=permission_service.MEDICAL_HISTORY_WRITE,
    ),
    _cfg(m.PatientEmergencyContact, "PatientEmergencyContact", "patient-emergency-contacts",
         "Patients", "patient_emergency_contact", "patient_emergency_contacts",
         filters=("patient_id", "is_active", "is_primary")),
    # LEG-10/11/12/13: standalone guarantor / billing entity (non-self responsible
    # party). Generic CRUD gives POST /responsible-parties returning an id; the
    # register endpoint can also create one inline.
    _cfg(m.ResponsibleParty, "ResponsibleParty", "responsible-parties", "Patients",
         "responsible_party", "responsible_parties",
         search=("first_name", "last_name", "email", "ssn"),
         # PO-2b: legacy_id lets the FE resolve a migrated guarantor id; PO-11 home_office_id.
         filters=("resp_party_type", "collection_agency_id", "is_active",
                  "legacy_id", "home_office_id")),
    _cfg(m.PatientAdjustment, "PatientAdjustment", "patient-adjustments", "Billing",
         "patient_adjustment", "patient_adjustments",
         sortable=("adjustment_date", "created_at"), ranges=("adjustment_date",),
         filters=("patient_id", "office_id", "provider_id", "procedure_id"),
         soft_field="is_void", soft_value=True, office_scope=_POS,
         # RBAC-6: POST = posting an adjustment.
         create_permissions=(permission_service.ADJUSTMENT_POST,)),
]

# ── Insurance ──────────────────────────────────────────────────────────────
_INSURANCE = [
    # INS-PT-13: EmployerCRUD 409s on a quick-add that repeats an existing name
    # (``allow_duplicate_name`` overrides). INS-PT-9/18: ``?ids=`` batch lookup so
    # a plan grid resolves its employer column in one request, not 20.
    CrudConfig(
        model=m.Employer,
        create_schema=EmployerCreate,
        update_schema=EmployerUpdate,
        read_schema=EmployerRead,
        prefix="employers", tag="Insurance",
        singular="employer", plural="employers",
        search_fields=("name", "city"),
        sortable_fields=_DEFAULT_SORT,
        filter_fields=("legacy_id",),
        default_sort="created_at",
        soft_delete_field=None,
        id_in_param=True,
        crud_class=EmployerCRUD,
    ),
    # Carrier uses a custom Read schema (computed ``is_dental``, INS-2) and exposes
    # the server-side ``carrier_type`` filter that splits Dental/Medical (INS-1).
    # INS-PT-12: ``is_dental`` is now writable *and* filterable — the filter shares
    # the read field's vocabulary, so a carrier that reads as dental cannot fail to
    # filter as dental (which is what a ``carrier_type`` typo used to cause).
    # INS-PT-13: name-collision guard. INS-PT-9/18: ``?ids=`` batch lookup.
    CrudConfig(
        model=m.InsuranceCarrier,
        create_schema=InsuranceCarrierCreate,
        update_schema=InsuranceCarrierUpdate,
        read_schema=InsuranceCarrierRead,
        prefix="insurance-carriers", tag="Insurance",
        singular="insurance_carrier", plural="insurance_carriers",
        search_fields=("name", "payer_id"),
        sortable_fields=_DEFAULT_SORT,
        filter_fields=("is_active", "carrier_type", "insurance_type", "payer_id"),
        extra_filters=(("is_dental", bool),),
        default_sort="created_at",
        id_in_param=True,
        crud_class=InsuranceCarrierCRUD,
    ),
    # INS-PT-8/9/18: the read carries carrier/employer names, the derived
    # ``is_dental`` and the Created/Modified actors, so the Setup grid stops
    # fanning out ~40 GETs per page and stops rendering Modified as "—".
    # INS-PT-19: InsurancePlanCRUD is the server-side duplicate authority.
    # INS-PT-7/14: per-field + partial searches the free-text ``search`` cannot do.
    CrudConfig(
        model=m.InsurancePlan,
        create_schema=InsurancePlanCreate,
        update_schema=InsurancePlanUpdate,
        read_schema=InsurancePlanRead,
        prefix="insurance-plans", tag="Insurance",
        singular="insurance_plan", plural="insurance_plans",
        search_fields=("group_number", "plan_type"),
        # INS-9: also match a plan by its carrier/employer name (plans store only ids).
        search_relations=(
            ("carrier_id", m.InsuranceCarrier, ("name", "payer_id")),
            ("employer_id", m.Employer, ("name",)),
        ),
        sortable_fields=_DEFAULT_SORT,
        # LEG-5: exact Group # filter (the legacy "Search For = Group #" option);
        # free-text `search` already covers group_number too.
        filter_fields=("carrier_id", "employer_id", "is_active", "group_number",
                       "coverage_type", "plan_type"),
        # INS-PT-14/7: partial group match + the two per-field searches ("Carrier
        # Name" and "Payer ID" used to issue the identical query).
        extra_filters=(
            ("group_number_contains", str),
            ("group_number_startswith", str),
            ("carrier_name", str),
            ("payer_id", str),
        ),
        default_sort="created_at",
        crud_class=InsurancePlanCRUD,
        read_enrich=enrich_insurance_plan,
        # EDIT-PLAN-5: POST / PATCH / DELETE need a plan full-control right.
        write_permissions=permission_service.INSURANCE_PLAN_WRITE,
    ),
    # EDIT-PLAN-4: the read carries the plan's group number + whether the
    # subscriber's (card) value agrees with it.
    CrudConfig(
        model=m.InsuranceSubscriber,
        create_schema=InsuranceSubscriberCreate,
        update_schema=InsuranceSubscriberUpdate,
        read_schema=InsuranceSubscriberRead,
        prefix="insurance-subscribers", tag="Insurance",
        singular="insurance_subscriber", plural="insurance_subscribers",
        search_fields=("sub_first_name", "sub_last_name", "sub_member_id"),
        sortable_fields=_DEFAULT_SORT,
        # INS-11: elig_status (+ office_id) filter so verification queues are countable.
        filter_fields=("ins_plan_id", "subscriber_patient_id", "office_id", "elig_status", "is_active"),
        default_sort="created_at",
        read_enrich=enrich_insurance_subscriber,
    ),
    # PLAN-DTL-2/5/9: typed limits, tenant scoping through the plan (the table
    # has no tenant_id), Modified On/By, and the FREQGRP-shape refusal.
    CrudConfig(
        model=m.InsuranceCoverageRule,
        create_schema=InsuranceCoverageRuleCreate,
        update_schema=InsuranceCoverageRuleUpdate,
        read_schema=InsuranceCoverageRuleRead,
        prefix="insurance-coverage-rules", tag="Insurance",
        singular="insurance_coverage_rule", plural="insurance_coverage_rules",
        sortable_fields=_DEFAULT_SORT + ("start_code", "updated_at"),
        filter_fields=("ins_plan_id", "category", "start_code"),
        soft_delete_field=None,
        crud_class=InsuranceCoverageRuleCRUD,
        write_permissions=permission_service.INSURANCE_PLAN_WRITE,
    ),
    # PLAN-DTL-2: the FREQ LIMITATION CODE GRP tab as a real resource.
    CrudConfig(
        model=m.InsurancePlanFrequencyGroup,
        create_schema=InsurancePlanFrequencyGroupCreate,
        update_schema=InsurancePlanFrequencyGroupUpdate,
        read_schema=InsurancePlanFrequencyGroupRead,
        prefix="insurance-plan-frequency-groups", tag="Insurance",
        singular="insurance_plan_frequency_group", plural="insurance_plan_frequency_groups",
        sortable_fields=_DEFAULT_SORT + ("code_group", "updated_at"),
        filter_fields=("ins_plan_id", "code_group", "whole_mouth"),
        soft_delete_field=None,
        crud_class=InsurancePlanFrequencyGroupCRUD,
        write_permissions=permission_service.INSURANCE_PLAN_WRITE,
    ),
]

# ── Procedures, fees & codes ───────────────────────────────────────────────
_CODES = [
    # ProcedureCode uses custom schemas (valid_teeth array, PROC-1) shared with the
    # stats/insurance-rules supplemental router.
    CrudConfig(
        model=m.ProcedureCode,
        create_schema=ProcedureCodeCreate,
        update_schema=ProcedureCodeUpdate,
        read_schema=ProcedureCodeRead,
        prefix="procedure-codes", tag="Procedures",
        singular="procedure_code", plural="procedure_codes",
        pk_type=str, pk_name="code",
        search_fields=("code", "description", "category"),
        sortable_fields=("code", "category"),
        filter_fields=("category", "is_active", "is_ortho", "chart_category",
                       "coverage_category"),
        default_sort="created_at",
    ),
    # FeeSchedule uses shared schemas (reused by the restore/new-version router)
    # and exposes the schedule-level effective_date range + version lineage (FEE-4).
    CrudConfig(
        model=m.FeeSchedule,
        create_schema=FeeScheduleCreate,
        update_schema=FeeScheduleUpdate,
        read_schema=FeeScheduleRead,
        prefix="fee-schedules", tag="Procedures",
        singular="fee_schedule", plural="fee_schedules",
        search_fields=("name",),
        sortable_fields=("created_at", "id", "effective_date", "name"),
        filter_fields=("ins_plan_id", "office_id", "is_active", "parent_schedule_id",
                       "fee_type", "pricing_model"),
        range_fields=("effective_date",),
        default_sort="created_at",
        # §3.6: retired schedules stay out of the default listing (?is_active=false
        # surfaces them); the guardrail CRUD normalises the type/model and refuses
        # a copay-on-non-payer list or retiring one still referenced.
        hide_soft_deleted=True,
        crud_class=FeeScheduleCRUD,
        # OFF-SCOPE-4: an office-pinned fee schedule is a catalog — narrowing by
        # office must keep the global (office_id IS NULL) practice schedules.
        office_scope=_CATALOG,
    ),
    _cfg(m.FeeScheduleEntry, "FeeScheduleEntry", "fee-schedule-entries", "Procedures",
         "fee_schedule_entry", "fee_schedule_entries",
         filters=("fee_schedule_id", "procedure_code"), soft_field=None,
         crud_class=FeeScheduleEntryCRUD),
    _cfg(m.CodeBundle, "CodeBundle", "code-bundles", "Procedures",
         "code_bundle", "code_bundles", search=("name", "display_code"), soft_field=None),
    # PROC-INT-9: surface + quadrant (aligned with explosion_code_items); tooth /
    # surface / quadrant canonicalised on write, requirements not enforced (templates).
    _cfg(m.CodeBundleItem, "CodeBundleItem", "code-bundle-items", "Procedures",
         "code_bundle_item", "code_bundle_items", filters=("bundle_id", "procedure_code"),
         soft_field=None, crud_class=ProcedureTemplateCRUD),
    _cfg(m.ChartMaterial, "ChartMaterial", "chart-materials", "Procedures",
         "chart_material", "chart_materials", search=("name",), soft_field=None),
    # NM-1: server-side "Select Macro Category" filter. NM-6: name/category
    # sortable (the documented ?sort=name was silently falling back to id order).
    # NM-3: created_by_name / updated_by_name on the read. NM-5: NoteMacroCRUD is
    # the duplicate authority (409 duplicate_note_macro + override). Supplements
    # (/categories, /limits, /availability) live on progress_notes.macro_router.
    CrudConfig(
        model=m.NoteMacro,
        create_schema=NoteMacroCreate,
        update_schema=NoteMacroUpdate,
        read_schema=NoteMacroRead,
        prefix="note-macros", tag="Procedures",
        singular="note_macro", plural="note_macros",
        search_fields=("name", "category"),
        sortable_fields=_DEFAULT_SORT + ("name", "category"),
        filter_fields=("category",),
        default_sort="created_at",
        soft_delete_field=None,
        crud_class=NoteMacroCRUD,
        # PN-6: actor names + category_label (NOTESMACROS code -> description).
        read_enrich=enrich_note_macros,
    ),
    # RX-1/2/4 (Prescriptions Setup): the read carries created_by_name /
    # updated_by_name ("Modified By: DRLI"); PrescriptionLibraryCRUD is the
    # server-side duplicate authority (409 duplicate_prescription + override)
    # and the 240-char sig cap. Supplements (/limits, /availability) live in
    # api/v1/prescription_library.py.
    CrudConfig(
        model=m.PrescriptionLibrary,
        create_schema=PrescriptionLibraryCreate,
        update_schema=PrescriptionLibraryUpdate,
        read_schema=PrescriptionLibraryRead,
        prefix="prescription-library", tag="Procedures",
        singular="prescription_library_item", plural="prescription_library",
        search_fields=("drug_name",),
        sortable_fields=_DEFAULT_SORT + ("drug_name",),
        filter_fields=("is_active",),
        default_sort="created_at",
        crud_class=PrescriptionLibraryCRUD,
        read_enrich=attach_actor_names,
    ),
    # Auxiliary code tables (Setup -> Procedure Codes). AUX-3 POS is tenant-scoped;
    # AUX-4 ICD is a global catalog (like procedure_codes) — paginated + searchable.
    _cfg(m.PlaceOfServiceCode, "PlaceOfServiceCode", "place-of-service-codes", "Procedures",
         "place_of_service_code", "place_of_service_codes",
         search=("code", "type", "name"), sortable=("code", "created_at"),
         filters=("office_id", "is_active"), office_scope=_CATALOG),
    _cfg(m.IcdCode, "IcdCode", "icd-codes", "Procedures",
         "icd_code", "icd_codes", search=("code", "description", "icd10", "snomed"),
         sortable=("code", "created_at"), filters=("is_active",)),
    # CHG-4: user-defined explosion codes (one code → many procedures). The
    # /explosion-codes/{code}/expand supplemental (billing.py) returns the
    # expanded procedure list; these CRUD routes maintain the catalog.
    _cfg(m.ExplosionCode, "ExplosionCode", "explosion-codes", "Procedures",
         "explosion_code", "explosion_codes", search=("code", "description"),
         filters=("office_id", "is_active"), office_scope=_CATALOG),
    _cfg(m.ExplosionCodeItem, "ExplosionCodeItem", "explosion-code-items", "Procedures",
         "explosion_code_item", "explosion_code_items",
         filters=("explosion_code_id", "procedure_code"), soft_field=None,
         crud_class=ProcedureTemplateCRUD),  # PROC-INT-9
]

# ── Scheduling ─────────────────────────────────────────────────────────────
_SCHEDULING = [
    # Lab Tracking (LAB-1..11): hand-written Create/Update carry the lab-field
    # constraints (lab_dds length, lab_cost range/precision) + extra="forbid";
    # the read adds lab_vendor_name / lab_status; the list gains the lab filters
    # and hides soft-deleted rows by default (LAB-11 — the same shape as
    # appointment-procedures, so a deleted lab case stops reappearing).
    CrudConfig(
        model=m.Appointment,
        create_schema=AppointmentCreate,
        update_schema=AppointmentUpdate,
        read_schema=AppointmentRead,
        prefix="appointments", tag="Appointments",
        singular="appointment", plural="appointments", pk_type=str,
        search_fields=("procedure_label", "notes"),
        sortable_fields=("date", "start_time", "created_at", "updated_at",
                         "lab_sent_on", "lab_due_on", "lab_received_on", "lab_cost"),
        # PO-5: is_archived filter so archived + active appts aren't returned interleaved.
        # LAB-2: has_lab / lab_vendor_id / lab_short_notice (+ the three lab date
        # ranges below and the derived lab_status).
        filter_fields=("patient_id", "provider_id", "operatory_id", "office_id", "date",
                       "status", "is_archived", "treatment_plan_id", "has_lab",
                       "lab_vendor_id", "lab_short_notice"),
        range_fields=("date", "lab_sent_on", "lab_due_on", "lab_received_on"),
        extra_filters=(("lab_status", str),),
        default_sort="created_at",
        soft_delete_field="is_archived", soft_delete_value=True,
        hide_soft_deleted=True,
        # PLAN-APPT-1: cancel / archive / restore releases or re-books the plan
        # items the appointment's lines point at. LAB-1/8/9: lab write rules.
        crud_class=AppointmentCRUD,
        read_enrich=enrich_appointments,
        # OFF-SCOPE-2/12: the scheduler is the archetypal operational day-data
        # list — narrow to the caller's offices; AppointmentCRUD validates the
        # operatory↔office match and derives office from the operatory.
        office_scope=_DAY,
        # ACCESS-RIGHTS C1: DELETE = archive an existing appointment.
        delete_permissions=("appointments_delete_existing_appointment",),
    ),
    # LAB-1: the dental-lab vendor catalog behind appointments.lab_vendor_id.
    CrudConfig(
        model=m.Lab,
        create_schema=LabCreate,
        update_schema=LabUpdate,
        read_schema=LabRead,
        prefix="labs", tag="Appointments", singular="lab", plural="labs",
        search_fields=("name", "code", "contact_name", "phone", "email", "city"),
        sortable_fields=("name", "code", "city", "created_at", "updated_at"),
        filter_fields=("office_id", "is_active"),
        default_sort="created_at",
        id_in_param=True,
        crud_class=LabCRUD,
        read_enrich=attach_actor_names,
        office_scope=_CATALOG,
    ),
    # APPT-PROC-4: DELETE soft-archives the line, so the default listing must hide
    # archived rows (hide_soft_deleted) — otherwise a removed procedure comes back
    # on the next load and every client has to filter. ``?is_archived=true`` still
    # surfaces them on purpose, matching /treatment-plan-items.
    _cfg(m.AppointmentProcedure, "AppointmentProcedure", "appointment-procedures", "Appointments",
         "appointment_procedure", "appointment_procedures",
         filters=("appointment_id", "procedure_code", "provider_id", "treatment_plan_id",
                  "treatment_plan_item_id", "status", "is_archived"),
         soft_field="is_archived", soft_value=True, hide_soft_deleted=True,
         # PLAN-APPT-2: a line carrying treatment_plan_item_id books that item
         # (status -> scheduled) and inherits what the item knows.
         crud_class=AppointmentProcedureCRUD),
    # AppointNow reason catalog (Setup surface for the online-booking reasons that
    # drive chair-time duration). The public AN-1/AN-3 endpoints read it directly;
    # this generic CRUD lets staff customise it per office.
    _cfg(m.AppointNowReason, "AppointNowReason", "appointnow-reasons", "Appointments",
         "appointnow_reason", "appointnow_reasons",
         search=("label", "reason_code"),
         sortable=("display_order", "created_at"), default_sort="display_order",
         filters=("office_id", "is_active", "requires_provider"), office_scope=_CATALOG),
]

# ── Treatment plans ────────────────────────────────────────────────────────
_TREATMENT = [
    # G9: read carries patient_name + rolled-up totals (Treatment Plan report).
    CrudConfig(
        model=m.TreatmentPlan,
        create_schema=TreatmentPlanCreate, update_schema=TreatmentPlanUpdate,
        read_schema=TreatmentPlanRead,
        prefix="treatment-plans", tag="Treatment Plans",
        singular="treatment_plan", plural="treatment_plans", pk_type=str,
        search_fields=("name",),
        filter_fields=("patient_id", "office_id", "status"),
        # EDIT-PLAN-3: ``?ins_plan_id=`` — the plans a coverage edit re-prices.
        extra_filters=(("ins_plan_id", int),),
        soft_delete_field=None, default_sort="created_at",
        read_enrich=enrich_treatment_plan,
        crud_class=TreatmentPlanCRUD,
        office_scope=_POS,
        # RBAC-6: deleting a treatment plan.
        delete_permissions=("transactions_treatment_plan_delete",),
    ),
    # Items: custom schemas add phase_id/dates/provider_id/discount + status enum
    # (PLAN-1/2/5/10); is_archived soft-delete (PLAN-14) via TreatmentPlanItemCRUD,
    # which also archives the item's insurance-details so a detail FK can't make the
    # item undeletable (PLAN-13). is_archived/phase_id/provider_id are filterable.
    CrudConfig(
        model=m.TreatmentPlanItem,
        create_schema=TreatmentPlanItemCreate,
        update_schema=TreatmentPlanItemUpdate,
        read_schema=TreatmentPlanItemRead,
        prefix="treatment-plan-items", tag="Treatment Plans",
        singular="treatment_plan_item", plural="treatment_plan_items",
        pk_type=str,
        sortable_fields=("priority", "created_at", "diagnosed_date", "scheduled_date"),
        filter_fields=("plan_id", "procedure_code", "status", "phase_id",
                       "provider_id", "is_archived", "tooth", "material_id",
                       "counselor_user_id", "referral_id", "fee_schedule_id"),
        soft_delete_field="is_archived", soft_delete_value=True,
        # PLAN-24: a deleted procedure must not come back on the next load.
        # ``?is_archived=true`` still surfaces the tombstones on purpose.
        hide_soft_deleted=True,
        default_sort="created_at",
        # PROC-INT-1: `procedure_id` = the live charge fulfilling the item.
        read_enrich=enrich_treatment_plan_item,
        # PROC-INT-2/3/8: status link guards, entry rules, procedures.changed push.
        crud_class=TreatmentPlanItemCRUD,
    ),
]

# ── Clinical records ───────────────────────────────────────────────────────
_CLINICAL = [
    # G7: denormalized patient_name/provider_name on the read (Production report).
    CrudConfig(
        model=m.PatientProcedure,
        create_schema=PatientProcedureCreate, update_schema=PatientProcedureUpdate,
        read_schema=PatientProcedureRead,
        prefix="patient-procedures", tag="Clinical",
        singular="patient_procedure", plural="patient_procedures", pk_type=str,
        sortable_fields=("date_of_service", "created_at"),
        # treatment_plan_id: planned→completed lineage filter (REST).
        # AL-17: hold_claim — the ledger needs held charges kept out of Create
        # Claim; without a filter the grid pulled every procedure to find them.
        # PROC-INT-1: treatment_plan_item_id — the charge that fulfilled one item.
        filter_fields=("patient_id", "appointment_id", "provider_id", "procedure_code",
                       "claim_id", "office_id", "billing_status", "treatment_plan_id",
                       "treatment_plan_item_id", "hold_claim", "fee_schedule_id", "is_void"),
        range_fields=("date_of_service",), soft_delete_field="is_void", soft_delete_value=True,
        default_sort="created_at", read_enrich=enrich_patient_procedure,
        # AL-17: a held charge must not be claimable from any caller, not just from
        # the one screen that disables the checkbox.
        crud_class=PatientProcedureCRUD,
        # OFF-SCOPE-7: office-level production lists narrow; a chart read
        # (?patient_id=) stays organisation-wide. Not a required-office create —
        # charge entry must never be blocked at the chair.
        office_scope=_DAY,
        # RBAC-5: DELETE = deleting a charge from the account ledger. (Editing the
        # fee is guarded separately, field-scoped, inside PatientProcedureCRUD.)
        delete_permissions=("transactions_delete_procedure",),
    ),
    # Server-side chart filters (REST capability §6): procedure_code / chart_as /
    # is_inactive / group_id / status so the chart can be queried by ADA code,
    # module, span, or active-state instead of pulling size=200 and filtering client-side.
    _cfg(m.ChartCondition, "ChartCondition", "chart-conditions", "Clinical",
         "chart_condition", "chart_conditions",
         filters=("patient_id", "tooth", "provider_id", "procedure_code",
                  "chart_as", "is_inactive", "group_id", "status", "material_id", "office_id"),
         soft_field="is_inactive", soft_value=True, office_scope=_DAY,
         # ACCESS-RIGHTS C1: DELETE = removing a charted condition/procedure.
         delete_permissions=("charting_restorative_delete_condition",)),
    # Progress notes. Custom Read adds struck_off audit + resolved names + computed
    # is_locked + attachment_count (PN-4/5/7/3); ProgressNoteCRUD enforces lock +
    # strike-off transitions on PATCH (PN-7/4).
    CrudConfig(
        model=m.ProgressNote,
        create_schema=ProgressNoteCreate,
        update_schema=ProgressNoteUpdate,
        read_schema=ProgressNoteRead,
        prefix="progress-notes", tag="Clinical",
        singular="progress_note", plural="progress_notes",
        search_fields=("notes",),
        sortable_fields=("note_date", "created_at"),
        filter_fields=("patient_id", "office_id", "is_struck_off"),
        range_fields=("note_date",),
        soft_delete_field="is_deleted", soft_delete_value=True,
        default_sort="created_at",
        read_enrich=enrich_progress_notes,
        crud_class=ProgressNoteCRUD,
        office_scope=_POS,
        # RBAC-6: Add / Edit Progress Notes. There is no lock *override* to gate
        # — a locked note refuses text edits for everyone (PN-7) — so the edit
        # right covers what is still editable (DOS, strike-off, unlocked text).
        create_permissions=(permission_service.PROGRESS_NOTE_ADD,),
        update_permissions=(permission_service.PROGRESS_NOTE_EDIT,),
    ),
    # Perio exam header. Custom Read embeds resolved actor + provider names
    # (PERIO-BE-6/14); is_voided soft-delete (PERIO-BE-3) + is_voided filter so
    # the Date-of-Service list can exclude voided; exam_date range filter
    # (PERIO-BE-9) — ``date_from``/``date_to`` are aliases the FE probed for,
    # resolved by PerioExamCRUD, which also scopes tenancy through the patient
    # (the table has no tenant_id) and validates ``provider_id``.
    CrudConfig(
        model=m.PerioExam,
        create_schema=PerioExamCreate,
        update_schema=PerioExamUpdate,
        read_schema=PerioExamRead,
        prefix="perio-exams", tag="Clinical",
        singular="perio_exam", plural="perio_exams",
        sortable_fields=("exam_date", "created_at"),
        filter_fields=("patient_id", "office_id", "provider_id", "is_voided"),
        range_fields=("exam_date",),
        extra_filters=(("date_from", _date), ("date_to", _date)),
        soft_delete_field="is_voided", soft_delete_value=True,
        default_sort="exam_date",
        read_enrich=attach_actor_names,
        crud_class=PerioExamCRUD,
        office_scope=_DAY,
        # RBAC-6: charting a perio exam is a write; reads stay open (view-only).
        write_permissions=("charting_perio_full_control",),
    ),
    # Per-tooth detail. Custom Create/Update enforce clinical value ranges
    # (PERIO-BE-7); Read carries audit cols + names (PERIO-BE-5). One row per
    # tooth is enforced by the (exam_id, tooth_no) unique constraint (PERIO-BE-1).
    # ``?exam_ids=1,2,3`` (PERIO-BE-15) fetches several exams' rows in one call
    # — a repeated ``exam_id`` key was last-wins. PerioExamDetailCRUD scopes
    # tenancy through exam -> patient.
    CrudConfig(
        model=m.PerioExamDetail,
        create_schema=PerioExamDetailCreate,
        update_schema=PerioExamDetailUpdate,
        read_schema=PerioExamDetailRead,
        prefix="perio-exam-details", tag="Clinical",
        singular="perio_exam_detail", plural="perio_exam_details",
        sortable_fields=("id", "tooth_no", "created_at"),
        default_sort="id",
        filter_fields=("exam_id", "tooth_no"),
        extra_filters=(("exam_ids", str),),
        soft_delete_field=None,
        read_enrich=attach_actor_names,
        crud_class=PerioExamDetailCRUD,
        # RBAC-6: per-tooth perio writes gate the same as the exam header.
        write_permissions=("charting_perio_full_control",),
    ),
    # MA-5: PrescriptionCRUD runs the drug<->medical-alert check on create (409
    # ``prescription_alert_conflict`` unless ``alerts_acknowledged``) and persists
    # which alerts were on file; the read carries the acknowledgement block.
    CrudConfig(
        model=m.Prescription,
        create_schema=PrescriptionCreate,
        update_schema=PrescriptionUpdate,
        read_schema=PrescriptionRead,
        prefix="prescriptions", tag="Clinical",
        singular="prescription", plural="prescriptions",
        search_fields=("drug_name",),
        sortable_fields=_DEFAULT_SORT,
        filter_fields=("patient_id", "provider_id", "is_active", "office_id"),
        crud_class=PrescriptionCRUD,
        office_scope=_POS,
        # RBAC-6: the soft DELETE *is* a strike-off (is_active -> false); the
        # PATCH form is field-scoped inside PrescriptionCRUD.update.
        delete_permissions=(permission_service.PRESCRIPTION_STRIKE_OFF,),
    ),
    # Per-user perio prefs. See /perio-chart-settings/me (PERIO-BE-11) for the
    # token-resolved, self-seeding convenience accessor.
    CrudConfig(
        model=m.PerioChartSetting,
        create_schema=PerioChartSettingCreate,
        update_schema=PerioChartSettingUpdate,
        read_schema=PerioChartSettingRead,
        prefix="perio-chart-settings", tag="Clinical",
        singular="perio_chart_setting", plural="perio_chart_settings",
        sortable_fields=_DEFAULT_SORT,
        filter_fields=("user_id",),
        soft_delete_field=None,
        default_sort="created_at",
    ),
    # CHART-1: named, tenant-scoped Perio Setup Templates (distinct from the per-user
    # perio_chart_settings above). Backs the "Perio Setup Templates" screen.
    # Custom schemas type the auto_advance structure (PERIO-BE-12).
    CrudConfig(
        model=m.PerioChartTemplate,
        create_schema=PerioChartTemplateCreate,
        update_schema=PerioChartTemplateUpdate,
        read_schema=PerioChartTemplateRead,
        prefix="perio-chart-templates", tag="Clinical",
        singular="perio_chart_template", plural="perio_chart_templates",
        search_fields=("name",),
        sortable_fields=_DEFAULT_SORT,
        soft_delete_field=None,
        default_sort="created_at",
    ),
    _cfg(m.PerioChartActivity, "PerioChartActivity", "perio-chart-activity", "Clinical",
         "perio_chart_activity", "perio_chart_activity", filters=("patient_id", "office_id"),
         soft_field=None, office_scope=_DAY),
    # REST-2: practice-editable bridge/denture preset catalog.
    _cfg(m.ChartStatusTemplate, "ChartStatusTemplate", "chart-status-templates", "Clinical",
         "chart_status_template", "chart_status_templates", search=("name",),
         filters=("template_type", "arch", "material", "is_active")),
    # REST-4: per-tooth notes (also has /chart-tooth-notes/upsert for upsert-by-tooth).
    _cfg(m.ChartToothNote, "ChartToothNote", "chart-tooth-notes", "Clinical",
         "chart_tooth_note", "chart_tooth_notes",
         filters=("patient_id", "tooth"), soft_field=None),
]

# ── Billing & claims ───────────────────────────────────────────────────────
_BILLING = [
    # G7: denormalized patient_name/provider_name (Collections report).
    CrudConfig(
        model=m.PatientPayment,
        create_schema=PatientPaymentCreate, update_schema=PatientPaymentUpdate,
        read_schema=PatientPaymentRead,
        prefix="patient-payments", tag="Billing",
        singular="patient_payment", plural="patient_payments", pk_type=str,
        sortable_fields=("payment_date", "created_at"),
        filter_fields=("patient_id", "payment_type", "provider_id", "office_id", "is_void"),
        range_fields=("payment_date",), soft_delete_field="is_void", soft_delete_value=True,
        default_sort="created_at", read_enrich=enrich_patient_provider,
        # OFF-SCOPE-11: a payment records both where the money was applied
        # (office_id) and where it was posted from (created_office_id, the working
        # office), stamped from X-Office-ID.
        office_scope=OfficeScopeSpec(kind="day_data", require_on_create=True,
                                     created_office_field="created_office_id"),
        # ACCESS-RIGHTS C1: DELETE = voiding a patient payment.
        delete_permissions=("transactions_delete_patient_payments",),
        # RBAC-6: POST = posting a patient payment.
        create_permissions=("transactions_add_post_patient_payments",),
    ),
    # G7: patient_name/carrier_name; G10: submitted/paid/created date-range filters.
    CrudConfig(
        model=m.InsuranceClaim,
        create_schema=InsuranceClaimCreate, update_schema=InsuranceClaimUpdate,
        read_schema=InsuranceClaimRead,
        prefix="insurance-claims", tag="Billing",
        singular="insurance_claim", plural="insurance_claims", pk_type=str,
        search_fields=("claim_number",),
        filter_fields=("patient_id", "status", "claim_type", "carrier_id", "ins_plan_id",
                       "office_id", "is_active"),
        range_fields=("submitted_date", "paid_date", "created_at"),
        default_sort="created_at", read_enrich=enrich_patient_carrier,
        # ADA-BE-9/12: defaults treating/billing provider, office, plan, carrier
        # and the "other" plan at creation (``procedure_ids`` links the lines in
        # the same transaction) and validates the fill-out vocabulary on PATCH.
        crud_class=InsuranceClaimCRUD,
        office_scope=_POS,
        # ACCESS-RIGHTS C1: DELETE = deleting an insurance claim.
        delete_permissions=("transactions_delete_insurance_claims",),
    ),
    _cfg(m.ClaimSubmission, "ClaimSubmission", "claim-submissions", "Billing",
         "claim_submission", "claim_submissions", filters=("claim_id", "batch_id"), soft_field=None),
    # INS-PAY-2: DELETE used to remove a posted remittance outright while the
    # claim kept the money — a mis-keyed payment permanently overstated what the
    # carrier had paid, with no record it had ever existed. It is now a **void**
    # (``is_void``), hidden from the default listing, and
    # ``POST /ledger-insurance-details/{id}/reverse`` is the route that also
    # records who reversed it and why. ``?is_void=true`` still surfaces them.
    _cfg(m.LedgerInsuranceDetail, "LedgerInsuranceDetail", "ledger-insurance-details", "Billing",
         "ledger_insurance_detail", "ledger_insurance_details",
         filters=("patient_id", "claim_id", "procedure_id", "is_void", "office_id"),
         soft_field="is_void", soft_value=True, hide_soft_deleted=True,
         crud_class=LedgerInsuranceDetailCRUD, office_scope=_DAY),
    _cfg(m.PaymentAllocation, "PaymentAllocation", "payment-allocations", "Billing",
         "payment_allocation", "payment_allocations",
         filters=("patient_id", "payment_id", "adjustment_id", "procedure_id", "claim_id"),
         soft_field=None),
    # AL-3: plan_type discriminates Regular-Patient vs Ortho-Patient contracts.
    # PP-1: a DELETEd contract must not come back on the next page load.
    # PP-7/PP-8: PaymentPlanCRUD stamps created_by_id; the write schemas constrain
    # plan_type; enrich_payment_plan resolves the Created/Modified By names.
    CrudConfig(
        model=m.PatientPaymentPlan,
        create_schema=PatientPaymentPlanCreate,
        update_schema=PatientPaymentPlanUpdate,
        read_schema=PatientPaymentPlanRead,
        prefix="patient-payment-plans", tag="Billing",
        singular="patient_payment_plan", plural="patient_payment_plans",
        sortable_fields=_DEFAULT_SORT,
        filter_fields=("patient_id", "is_active", "plan_type", "treatment_plan_id", "office_id"),
        range_fields=("setup_date", "first_due_date"),
        crud_class=PaymentPlanCRUD,
        read_enrich=enrich_payment_plan,
        hide_soft_deleted=True,
        office_scope=_DAY,
    ),
    # PP-6: ortho_plan_id ties an instalment row back to the contract that made it.
    _cfg(m.PatientInsPaymentPlan, "PatientInsPaymentPlan", "patient-ins-payment-plans", "Billing",
         "patient_ins_payment_plan", "patient_ins_payment_plans",
         filters=("patient_id", "is_billed", "ortho_plan_id"), ranges=("periodic_date",),
         soft_field=None),
    _cfg(m.PatientSecInsPaymentPlan, "PatientSecInsPaymentPlan", "patient-sec-ins-payment-plans",
         "Billing", "patient_sec_ins_payment_plan", "patient_sec_ins_payment_plans",
         filters=("patient_id", "is_billed", "ortho_plan_id"), ranges=("periodic_date",),
         soft_field=None),
    # OPP-9 / RPP-5: the patient-side instalment store (both contract kinds).
    _cfg(m.PatientPlanInstallment, "PatientPlanInstallment", "patient-plan-installments",
         "Billing", "patient_plan_installment", "patient_plan_installments",
         filters=("patient_id", "is_billed", "plan_side", "ortho_plan_id", "payment_plan_id"),
         ranges=("periodic_date",), soft_field=None),
    _cfg(m.PatientRegPlan, "PatientRegPlan", "patient-reg-plans", "Billing",
         "patient_reg_plan", "patient_reg_plans", filters=("patient_id", "is_active", "office_id"),
         hide_soft_deleted=True, office_scope=_DAY),
    CrudConfig(
        model=m.OrthoPlan,
        create_schema=OrthoPlanCreate,
        update_schema=OrthoPlanUpdate,
        read_schema=OrthoPlanRead,
        prefix="ortho-plans", tag="Billing",
        singular="ortho_plan", plural="ortho_plans",
        sortable_fields=_DEFAULT_SORT,
        filter_fields=("patient_id", "is_active", "pref_provider_id", "ins_plan_id", "office_id"),
        range_fields=("banding_date", "treat_start_date"),
        crud_class=PaymentPlanCRUD,
        read_enrich=enrich_ortho_plan,
        hide_soft_deleted=True,
        office_scope=OfficeScopeSpec(kind="day_data", created_office_field="created_office_id"),
    ),
]

# ── Config & reference ─────────────────────────────────────────────────────
_REFERENCE = [
    _cfg(m.Definition, "Definition", "definitions", "Metadata",
         "definition", "definitions", search=("description", "key1"),
         filters=("group_code", "is_active")),
    _cfg(m.DefinitionGroup, "DefinitionGroup", "definition-groups", "Metadata",
         "definition_group", "definition_groups", search=("description", "group_code"),
         # MED-1 / TB-1: feature-scoped fetch (MEDALERT/MEDQUEST/DENTQUEST/TOOLBAR…)
         # so the medical & toolbar setup screens stop fetching every group.
         filters=("group_type",), soft_field=None),
    _cfg(m.ImagingTemplate, "ImagingTemplate", "imaging-templates", "Metadata",
         "imaging_template", "imaging_templates", search=("name",),
         filters=("office_id",), soft_field=None),
    _cfg(m.QuestionnaireHeader, "QuestionnaireHeader", "questionnaire-headers", "Metadata",
         "questionnaire_header", "questionnaire_headers", search=("description",),
         # PICK-3: is_custom splits "Manage Pick Lists" (false) from "Custom Pick Lists".
         filters=("is_active", "is_custom")),
    _cfg(m.QuestionnaireOption, "QuestionnaireOption", "questionnaire-options", "Metadata",
         "questionnaire_option", "questionnaire_options",
         filters=("questionnaire_id", "is_active")),
    _cfg(m.ChartColor, "ChartColor", "chart-colors", "Metadata",
         "chart_color", "chart_colors", search=("name",), soft_field=None),
    _cfg(m.CodesView, "CodesView", "codes-view", "Metadata",
         "codes_view_entry", "codes_view", filters=("office_id", "code"), soft_field=None),
    _cfg(m.InsCustomCoverage, "InsCustomCoverage", "ins-custom-coverage", "Insurance",
         "ins_custom_coverage", "ins_custom_coverage", soft_field=None),
    _cfg(m.FeeScheduleAssignment, "FeeScheduleAssignment", "fee-schedule-assignments", "Procedures",
         "fee_schedule_assignment", "fee_schedule_assignments",
         filters=("fee_schedule_id", "ins_plan_id", "provider_id", "office_id",
                  "office_group_id", "carrier_id"), soft_field=None,
         # FSW-7: resolved by FeeScheduleAssignmentCRUD._extra_list_clauses.
         extra_filters=(("specialty_id", str), ("has_provider", bool), ("has_specialty", bool),
                        ("has_payer", bool), ("provider_ids", str), ("office_ids", str)),
         crud_class=FeeScheduleAssignmentCRUD),
    # MH-6: the frozen answers of one version; ``answer_type`` says which tab.
    _cfg(m.MedicalHistoryDetail, "MedicalHistoryDetail", "medical-history-details", "Patients",
         "medical_history_detail", "medical_history_details",
         filters=("history_id",), soft_field=None),
    _cfg(m.CariesRiskAssessment, "CariesRiskAssessment", "caries-risk-assessments", "Clinical",
         "caries_risk_assessment", "caries_risk_assessments",
         filters=("patient_id", "risk_level", "office_id"), soft_field=None, office_scope=_DAY),
    # is_archived filterable so the list can exclude archived rows (PLAN-13);
    # PLAN-24: archived rows are hidden from the default listing. PLAN-9:
    # preauth_status normalised + stamped, and tenancy scoped through the item
    # (the table has no tenant_id) by TreatmentPlanInsuranceDetailCRUD.
    _cfg(m.TreatmentPlanInsuranceDetail, "TreatmentPlanInsuranceDetail",
         "treatment-plan-insurance-details", "Treatment Plans",
         "treatment_plan_insurance_detail", "treatment_plan_insurance_details",
         filters=("plan_item_id", "ins_plan_id", "is_archived", "preauth_status"),
         soft_field="is_archived", soft_value=True, hide_soft_deleted=True,
         crud_class=TreatmentPlanInsuranceDetailCRUD),
]

# ── Communications ─────────────────────────────────────────────────────────
_COMMS = [
    # SMS-3/6: the Twilio columns ride on the derived schema; SmsMessageCRUD
    # resolves the inbox filters (date range on the activity timestamp,
    # unmatched / has_reply / unread_replies) and normalises a hand-posted row
    # (the FE's log-only fallback); enrich_sms_messages adds the patient /
    # office / actor names so the practice-wide inbox never fans out per row.
    CrudConfig(
        model=m.SmsMessage,
        create_schema=SmsMessageCreate,
        update_schema=SmsMessageUpdate,
        read_schema=SmsMessageRead,
        prefix="sms-messages", tag="Communications",
        singular="sms_message", plural="sms_messages",
        search_fields=("sent_text", "sent_phone", "reply_text", "reply_phone"),
        search_relations=(("patient_id", m.Patient, ("first_name", "last_name", "chart_no")),),
        sortable_fields=("created_at", "id", "sent_at", "delivered_on", "reply_received_on"),
        filter_fields=("patient_id", "appointment_id", "message_type", "is_read", "office_id",
                       "direction", "send_status", "needs_attention", "reply_intent",
                       "template_id", "twilio_sid", "client_id",
                       # SMS-AUTO-2/7: "patient declined" inbox =
                       # ?action_taken=appointment_cancelled&office_id=…
                       "action_taken", "action_appointment_id"),
        range_fields=("sent_at", "reply_received_on", "action_taken_at"),
        extra_filters=(
            ("date_from", _date),
            ("date_to", _date),
            ("unmatched", bool),
            ("has_reply", bool),
            ("unread_replies", bool),
            ("has_action", bool),
        ),
        soft_delete_field=None,
        default_sort="created_at",
        crud_class=SmsMessageCRUD,
        read_enrich=enrich_sms_messages,
        # OFF-SCOPE-14: an existing thread keeps its office; a hand-posted row's
        # office is the working office. The inbox narrows to the caller's offices.
        office_scope=_DAY,
    ),
    # SMS-5: practice-authored text templates (were browser localStorage).
    CrudConfig(
        model=m.SmsTemplate,
        create_schema=SmsTemplateCreate,
        update_schema=SmsTemplateUpdate,
        read_schema=SmsTemplateRead,
        prefix="sms-templates", tag="Communications",
        singular="sms_template", plural="sms_templates",
        search_fields=("name", "body"),
        sortable_fields=("created_at", "id", "name", "updated_at"),
        filter_fields=("office_id", "message_type", "is_active"),
        soft_delete_field="is_active", soft_delete_value=False,
        default_sort="name",
        office_scope=_CATALOG,
    ),
    # EMAIL-1: the e-mail log (send goes through POST /email/send).
    CrudConfig(
        model=m.EmailMessage,
        create_schema=EmailMessageCreate,
        update_schema=EmailMessageUpdate,
        read_schema=EmailMessageRead,
        prefix="email-messages", tag="Communications",
        singular="email_message", plural="email_messages",
        search_fields=("to_email", "subject"),
        sortable_fields=("created_at", "id", "sent_at", "delivered_at"),
        filter_fields=("patient_id", "office_id", "appointment_id", "message_type",
                       "send_status", "is_read"),
        range_fields=("sent_at",),
        soft_delete_field=None,
        default_sort="created_at",
    ),
    _cfg(m.LetterTemplate, "LetterTemplate", "letter-templates", "Communications",
         "letter_template", "letter_templates", search=("name", "title"),
         filters=("letter_type", "is_active")),
    _cfg(m.PostcardTemplate, "PostcardTemplate", "postcard-templates", "Communications",
         "postcard_template", "postcard_templates", search=("name",),
         filters=("office_id",), soft_field=None, office_scope=_CATALOG),
    # APPT-7: the catalog behind the appointment's Campaign ID box. The appointment
    # still stores the campaign *code* as a string (no wire change) — this makes it
    # a picker instead of free text, and gives reports something to group by.
    _cfg(m.Campaign, "Campaign", "campaigns", "Communications", "campaign", "campaigns",
         search=("code", "name", "description"),
         sortable=("code", "name", "start_date", "created_at"),
         filters=("office_id", "channel", "is_active"),
         ranges=("start_date", "end_date"), office_scope=_CATALOG),
]

# ── Staff & operations ─────────────────────────────────────────────────────
_STAFF = [
    # time-clock-entries moved to app/api/v1/time_clock.py (TC-BE-5: caller-based
    # authorization the generic engine cannot express).
    _cfg(m.ProviderInsuranceId, "ProviderInsuranceId", "provider-insurance-ids", "Staff",
         "provider_insurance_id", "provider_insurance_ids",
         filters=("provider_id", "carrier_id", "in_network"), soft_field=None),
    _cfg(m.ProviderRouteSlip, "ProviderRouteSlip", "provider-route-slips", "Staff",
         "provider_route_slip", "provider_route_slips", filters=("provider_id",), soft_field=None),
]

# ── Imaging, collections, referral demographics ────────────────────────────
_MISC = [
    _cfg(m.ImageGroup, "ImageGroup", "image-groups", "Imaging",
         "image_group", "image_groups", search=("name",),
         filters=("patient_id", "office_id"), soft_field="is_deleted", soft_value=True,
         office_scope=_DAY,
         # ACCESS-RIGHTS C1: DELETE = deleting an image group / tile.
         delete_permissions=("imaging_delete_image",)),
    _cfg(m.ImageDetail, "ImageDetail", "image-details", "Imaging",
         "image_detail", "image_details", filters=("image_group_id", "office_id"),
         soft_field="is_deleted", soft_value=True,
         # No patient_id column — a list scoped to an image group is patient-adjacent,
         # so treat image_group_id as the patient-scope marker (never office-narrowed).
         office_scope=OfficeScopeSpec(kind="day_data", patient_filter="image_group_id"),
         # ACCESS-RIGHTS C1: DELETE = deleting an image.
         delete_permissions=("imaging_delete_image",)),
    _cfg(m.CollectionAgency, "CollectionAgency", "collection-agencies", "Imaging",
         "collection_agency", "collection_agencies", search=("name",), soft_field=None),
    # Referral demographics feed (referral dev-report gap 5). Tagged "Patients" so it
    # lands in the same generated client file as referrals (was "Imaging" → undiscovered).
    _cfg(m.ReferralDemogHeader, "ReferralDemogHeader", "referral-demog-headers", "Patients",
         "referral_demog_header", "referral_demog_headers", search=("description",), soft_field=None),
    _cfg(m.ReferralDemogDetail, "ReferralDemogDetail", "referral-demog-details", "Patients",
         "referral_demog_detail", "referral_demog_details",
         filters=("referral_id", "demog_header_id"), soft_field=None),
]

# ── User access sub-resources (Phase 4, net-new) ───────────────────────────
_ACCESS = [
    _cfg(m.UserPreference, "UserPreference", "user-preferences", "Staff",
         "user_preference", "user_preferences", filters=("user_id", "pref_key"), soft_field=None),
    _cfg(m.UserGroup, "UserGroup", "user-groups", "Staff",
         "user_group", "user_groups", search=("name",), filters=("is_active",)),
    _cfg(m.UserGroupMembership, "UserGroupMembership", "user-group-memberships", "Staff",
         "user_group_membership", "user_group_memberships",
         filters=("user_id", "group_id"), soft_field=None),
    _cfg(m.UserIpRule, "UserIpRule", "user-ip-rules", "Staff",
         "user_ip_rule", "user_ip_rules", filters=("user_id", "rule_type", "is_active")),
]

# ── Office Assignment catalog (Setup -> Offices -> Office Assignment) ────────
_OFFICE_CATALOG = [
    _cfg(m.ProductionType, "ProductionType", "production-types", "Office Setup",
         "production_type", "production_types", search=("name",),
         filters=("is_active", "is_inactive")),
]

ALL_CONFIGS: list[CrudConfig] = [
    *_ORG, *_PATIENTS, *_INSURANCE, *_CODES, *_SCHEDULING, *_TREATMENT,
    *_CLINICAL, *_BILLING, *_REFERENCE, *_COMMS, *_STAFF, *_MISC, *_ACCESS,
    *_OFFICE_CATALOG,
]


def build_entity_router() -> APIRouter:
    router = APIRouter()
    for cfg in ALL_CONFIGS:
        router.include_router(register_crud(cfg))
    return router
