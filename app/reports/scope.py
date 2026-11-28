"""Report-mode office rule (SEC-05 / ENG-07; 08 §4.1, 02 §4.1, 04 §6.2).

**The one office decision of every report surface.** It deliberately does not
call the platform resolver (``validate_target_office``, ``require_all_offices``,
``resolve_list_office_filter`` …): that resolver treats a caller with zero
``user_offices`` rows, the cross-office alias holder, ``owner``/``manager`` and
everyone while ``OFFICE_SCOPE_ENFORCED`` is off as tenant-wide, which the plan
does not accept for bulk PHI and financial output (BD-01, strict rule).

Reused from the platform: ``assigned_office_ids`` (via the principal) and the
``offices`` table. ``None`` as a resolved office set means tenant-wide.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import AppError, ForbiddenError
from app.db.models import Office, OfficeGroup
from app.reports import rights
from app.reports.principal import ReportPrincipal


class _All:
    def __repr__(self) -> str:
        return "ALL"


ALL: Any = _All()


class OfficeNotAssigned(ForbiddenError):
    code = "office_not_assigned"


class UnknownReference(AppError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "unknown_reference"


def allowed_offices(principal: ReportPrincipal) -> Any:
    """``ALL`` or the frozenset of office ids the caller may report on (08 S-3, S-4)."""
    if principal.office_unrestricted:
        return ALL
    if principal.assigned_office_ids:
        return principal.assigned_office_ids
    if settings.REPORT_UNGATED_OFFICE_ACCESS:
        # Staging switch for a client whose assignments are not set up yet.
        return ALL
    return frozenset()


def _deny(principal: ReportPrincipal, message: str, **details: Any) -> OfficeNotAssigned:
    details.setdefault("assigned_office_ids", sorted(principal.assigned_office_ids))
    return OfficeNotAssigned(message, details=details)


def _tenant_office_ids(db: Session, tenant_id: int) -> set[int]:
    return set(db.execute(select(Office.id).where(Office.tenant_id == tenant_id)).scalars().all())


def _require_any(principal: ReportPrincipal, allowed: Any) -> None:
    if allowed is not ALL and not allowed:
        raise _deny(principal, "You are not assigned to any office.", reason="no_office_assignment")


def check_office(db: Session, principal: ReportPrincipal, office_id: int, *, field: str) -> None:
    """S-2: one explicit office (an id of ``office_ids``, a path office, the working office)."""
    allowed = allowed_offices(principal)
    _require_any(principal, allowed)
    if allowed is ALL:
        if office_id not in _tenant_office_ids(db, principal.tenant_id):
            raise UnknownReference(
                f"Office {office_id} does not exist.",
                details={"office_id": office_id, "field": field},
            )
        return
    if office_id not in allowed:
        raise _deny(
            principal,
            f"You are not assigned to office {office_id}.",
            office_id=office_id,
            field=field,
        )


def resolve_office_set(
    db: Session,
    principal: ReportPrincipal,
    *,
    office_ids: Any = None,
    office_group_id: Any = None,
    office_group_ids: list[int] | None = None,
    all_offices: bool = False,
    working_office_id: int | None = None,
    my_offices: bool = False,
) -> list[int] | None:
    """Resolve one request's office keys to an office list (``None`` = tenant-wide).

    ``office_ids`` is a list of ids or ``"all"``; ``office_group_id`` an id or
    ``"all"``. With no key at all: S-7 (restricted -> the allowed set; otherwise
    tenant-wide). Never returns an empty list: an empty result is 403.
    """
    allowed = allowed_offices(principal)
    _require_any(principal, allowed)
    tenant_offices = _tenant_office_ids(db, principal.tenant_id)

    def narrow(ids: set[int], reason: str) -> list[int]:
        out = ids if allowed is ALL else ids & set(allowed)
        if not out:
            raise _deny(
                principal, "None of the selected offices is assigned to you.", reason=reason
            )
        return sorted(out)

    if all_offices:  # S-6
        if allowed is not ALL:
            raise _deny(
                principal,
                "Reading all offices needs the view-all-offices right.",
                required_any_of=[rights.SCOPE_VIEW_ALL_OFFICES],
            )
        return None

    if my_offices:
        ids = set(principal.assigned_office_ids)
        if working_office_id is not None:
            ids.add(working_office_id)
        if not ids:
            raise _deny(
                principal, "You are not assigned to any office.", reason="no_office_assignment"
            )
        for oid in sorted(ids):
            check_office(db, principal, oid, field="office_ids")
        return sorted(ids)

    if office_ids == "all":  # legacy ALL: what the caller may read, never an error
        return None if allowed is ALL else sorted(allowed)

    if isinstance(office_ids, list):
        for oid in office_ids:
            check_office(db, principal, oid, field="office_ids")  # S-2
        return sorted(set(office_ids))

    if office_group_ids is not None or office_group_id is not None:  # S-5
        groups = office_group_ids if office_group_ids is not None else office_group_id
        if groups == "all":
            grouped = set(
                db.execute(
                    select(Office.id).where(
                        Office.tenant_id == principal.tenant_id, Office.office_group_id.is_not(None)
                    )
                )
                .scalars()
                .all()
            )
            has_groups = (
                db.execute(
                    select(OfficeGroup.id)
                    .where(OfficeGroup.tenant_id == principal.tenant_id)
                    .limit(1)
                ).first()
                is not None
            )
            if not has_groups:
                return None if allowed is ALL else sorted(allowed)
            return narrow(grouped, "office_group_outside_assignments")
        group_list = groups if isinstance(groups, list) else [groups]
        known = set(
            db.execute(
                select(OfficeGroup.id).where(
                    OfficeGroup.tenant_id == principal.tenant_id, OfficeGroup.id.in_(group_list)
                )
            )
            .scalars()
            .all()
        )
        unknown = sorted(set(group_list) - known)
        if unknown:
            raise UnknownReference(
                f"Office group {unknown[0]} does not exist.", details={"office_group_ids": unknown}
            )
        members = set(
            db.execute(
                select(Office.id).where(
                    Office.tenant_id == principal.tenant_id, Office.office_group_id.in_(group_list)
                )
            )
            .scalars()
            .all()
        )
        return narrow(members, "office_group_outside_assignments")

    # S-7: no office key.
    if allowed is ALL:
        return None
    return sorted(set(allowed) & tenant_offices) or sorted(allowed)


@dataclass(frozen=True)
class OfficeInfo:
    id: int
    name: str
    timezone: str | None


def office_infos(db: Session, tenant_id: int, office_ids: list[int] | None) -> list[OfficeInfo]:
    stmt = select(Office.id, Office.name, Office.timezone).where(Office.tenant_id == tenant_id)
    if office_ids is not None:
        stmt = stmt.where(Office.id.in_(office_ids))
    return [OfficeInfo(int(i), n, tz) for i, n, tz in db.execute(stmt.order_by(Office.id)).all()]
