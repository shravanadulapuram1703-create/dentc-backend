"""Shared helpers for the report-engine unit tests."""

from __future__ import annotations

from app.db.models import Office, OfficeGroup
from app.reports.principal import ReportPrincipal


def make_principal(
    tenant_id: int,
    *,
    role: str = "front_desk",
    codes=(),
    assigned=(),
    groups=("Front Desk",),
    user_id: int = 999,
) -> ReportPrincipal:
    from app.reports.rights import REPORT_FULL_ACCESS_ROLES, SCOPE_VIEW_ALL_OFFICES

    full = role in REPORT_FULL_ACCESS_ROLES
    codes = frozenset(codes)
    return ReportPrincipal(
        user_id=user_id,
        tenant_id=tenant_id,
        role=role,
        full_access=full,
        codes=codes,
        groups=tuple(groups) if codes else (),
        assigned_office_ids=frozenset(assigned),
        office_unrestricted=full or SCOPE_VIEW_ALL_OFFICES in codes,
    )


def seed_offices(db, tenant_id: int) -> dict[str, int]:
    """Three offices in two zones, two in one group (like golden_small)."""
    grp = OfficeGroup(tenant_id=tenant_id, name="North")
    db.add(grp)
    db.flush()
    rows = {
        "east1": Office(
            tenant_id=tenant_id,
            office_code="RPT-E1",
            name="East One",
            timezone="America/New_York",
            office_group_id=grp.id,
        ),
        "east2": Office(
            tenant_id=tenant_id,
            office_code="RPT-E2",
            name="East Two",
            timezone="America/New_York",
            office_group_id=grp.id,
        ),
        "west": Office(
            tenant_id=tenant_id, office_code="RPT-W1", name="West", timezone="America/Los_Angeles"
        ),
    }
    db.add_all(rows.values())
    db.commit()
    out = {k: o.id for k, o in rows.items()}
    out["group"] = grp.id
    return out
