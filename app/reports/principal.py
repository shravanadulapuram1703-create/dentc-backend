"""Caller profile of the report engine (ENG-07 / SEC-04; 02 §4.1, 08 §3.1).

``ReportPrincipal`` is what 02 calls the ``RunCaller``: built once per request (or
once per worker run by :func:`build_principal`), it carries everything
``authorize()`` and scope resolution need, so they never read the request
session again. It is never stored in Redis.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session

from app.api.deps import CurrentUser, DbSession, TenantId
from app.db.models import User
from app.reports import rights
from app.services import permission_service
from app.services.office_scope_service import assigned_office_ids


@dataclass(frozen=True)
class ReportPrincipal:
    user_id: int
    tenant_id: int
    role: str
    full_access: bool
    codes: frozenset[str]
    groups: tuple[str, ...]
    assigned_office_ids: frozenset[int]
    #: 08 §4.1 S-3: full-access role or a strict holder of the view-all right.
    office_unrestricted: bool
    provider_link_id: str | None = None
    source: str = "request"
    extra: dict = field(default_factory=dict, compare=False)

    def has_strict(self, *codes: str) -> bool:
        """08 §2.1 strict rule: a user in no group holds nothing."""
        return self.full_access or any(c in self.codes for c in codes)


def build_principal(
    db: Session, user: User, tenant_id: int, *, source: str = "request"
) -> ReportPrincipal:
    perms = permission_service.effective_permissions(db, user)
    role = perms.role
    full = role in rights.REPORT_FULL_ACCESS_ROLES
    codes = frozenset(perms.codes)
    unrestricted = full or rights.SCOPE_VIEW_ALL_OFFICES in codes
    return ReportPrincipal(
        user_id=user.id,
        tenant_id=tenant_id,
        role=role,
        full_access=full,
        codes=codes,
        groups=tuple(perms.groups),
        assigned_office_ids=frozenset(assigned_office_ids(db, user.id, tenant_id)),
        office_unrestricted=unrestricted,
        provider_link_id=getattr(user, "report_access_provider_id", None),
        source=source,
    )


def get_report_principal(user: CurrentUser, tenant_id: TenantId, db: DbSession) -> ReportPrincipal:
    return build_principal(db, user, tenant_id)


ReportPrincipalDep = Annotated[ReportPrincipal, Depends(get_report_principal)]
