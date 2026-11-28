"""Public report-engine routes (02 §13), mounted always, gated by the engine flag.

Distinct from the legacy roll-ups in ``app/api/v1/reports.py`` (same ``/reports``
prefix and tag; paths do not overlap). Worker-only routes live in
``app/api/internal/reports.py`` (P2) and are never mounted on the API service.

Every handler takes ``ReportPrincipalDep`` (08 §3.1) and decides rights through
``app.reports.authz.authorize`` and offices through ``app.reports.scope`` only.
"""

from __future__ import annotations

import hashlib
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response, status
from fastapi.encoders import jsonable_encoder

from app.api.deps import DbSession, get_current_user
from app.core.exceptions import NotFoundError
from app.reports import authz, registry
from app.reports.definitions.schema import ReportDefinition, canonical_json
from app.reports.gate import require_reports_engine
from app.reports.params.pipeline import run_pipeline
from app.reports.principal import ReportPrincipalDep
from app.schemas.common import ErrorResponse
from app.schemas.report_engine import (
    ReportCatalog,
    ReportCatalogEntry,
    ReportDefinitionRead,
    ReportValidateRequest,
    ReportValidateResponse,
)

router = APIRouter(
    prefix="/reports",
    tags=["Reports"],
    # The gate runs first: with the flag off every engine path is a plain 404,
    # authenticated or not.
    dependencies=[Depends(require_reports_engine), Depends(get_current_user)],
    responses={
        401: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        503: {"model": ErrorResponse},
    },
)


class ReportNotFound(NotFoundError):
    code = "report_not_found"


def _definition(report_key: str) -> ReportDefinition:
    defn = registry.get(report_key)
    if defn is None:
        raise ReportNotFound(
            f"Report {report_key} does not exist.", details={"report_key": report_key}
        )
    return defn


@router.get(
    "/catalog",
    response_model=ReportCatalog,
    operation_id="list_report_catalog",
    summary="Reports the caller may run (engine catalog)",
)
def list_report_catalog(
    principal: ReportPrincipalDep,
    category: Annotated[str | None, Query(description="Only this category")] = None,
    include_unavailable: Annotated[
        bool,
        Query(description="Also list refused reports (title and category only, can_run false)"),
    ] = False,
) -> ReportCatalog:
    entries: list[ReportCatalogEntry] = []
    for defn in registry.all_definitions():
        if category and defn.category != category:
            continue
        if defn.status == "hidden":
            continue
        access = authz.access_for(principal, defn)
        if authz.is_allowed(principal, defn, "catalog"):
            entries.append(
                ReportCatalogEntry(
                    report_key=defn.report_key,
                    title=defn.title,
                    category=defn.category,
                    subcategory=defn.subcategory,
                    phase=defn.phase,
                    status=defn.status,
                    description=defn.description,
                    legacy_names=list(defn.legacy_names),
                    keywords=list(defn.keywords),
                    icon_key=defn.icon_key,
                    cost_class=defn.cost_class,
                    output_formats=defn.outputs.enabled_formats(),
                    access=access,
                )
            )
        elif include_unavailable:
            entries.append(
                ReportCatalogEntry(
                    report_key=defn.report_key,
                    title=defn.title,
                    category=defn.category,
                    subcategory=defn.subcategory,
                    phase=defn.phase,
                    status=defn.status,
                    access=access,
                )
            )
    return ReportCatalog(categories=sorted({e.category for e in entries}), reports=entries)


@router.get(
    "/definitions/{report_key}",
    response_model=ReportDefinitionRead,
    operation_id="get_report_definition",
    summary="Report definition for the caller",
    responses={304: {"description": "Not modified (ETag matched)"}, 403: {"model": ErrorResponse}},
)
def get_report_definition(
    report_key: str,
    principal: ReportPrincipalDep,
    response: Response,
    if_none_match: Annotated[str | None, Header(alias="If-None-Match")] = None,
) -> dict | Response:
    defn = _definition(report_key)
    authz.authorize(principal, defn, "run")
    body, def_hash = registry.served(defn)
    access = authz.access_for(principal, defn)
    # The body differs per caller (access, hidden classes / parameters) and operatory
    # workstations are shared, so the tag covers both and the response is private.
    etag = (
        '"'
        + hashlib.sha256(canonical_json({"h": def_hash, "access": access}).encode()).hexdigest()[
            :32
        ]
        + '"'
    )
    headers = {"ETag": etag, "Cache-Control": "private, no-cache", "Vary": "Authorization"}
    if if_none_match and etag in [t.strip() for t in if_none_match.split(",")]:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    response.headers.update(headers)
    return {**body, "access": access}


@router.post(
    "/definitions/{report_key}/validate",
    response_model=ReportValidateResponse,
    operation_id="validate_report_parameters",
    summary="Validate and normalise report parameters without running",
    responses={403: {"model": ErrorResponse}, 422: {"model": ErrorResponse}},
)
def validate_report_parameters(
    report_key: str,
    body: ReportValidateRequest,
    principal: ReportPrincipalDep,
    db: DbSession,
) -> ReportValidateResponse:
    defn = _definition(report_key)
    authz.authorize(principal, defn, "validate")
    res = run_pipeline(db, defn, principal, body.params, working_office_id=body.working_office_id)
    return ReportValidateResponse(
        valid=res.ok,
        params=jsonable_encoder(res.params) if res.ok else {},
        disabled=res.disabled,
        errors=res.errors,
        warnings=res.warnings,
        ctx=res.ctx,
        cost_class=res.cost_class,
        title=res.title,
        criteria_echo=jsonable_encoder(res.criteria_echo),
        reference_time_zone=res.reference_time_zone,
        reference_date=res.reference_date,
    )
