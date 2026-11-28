"""Rights registry of the report engine (SEC-03; 08 §2.2, §3.2).

The one place report code names right codes. Walking-skeleton subset (S3): the
``daily`` family, the office scope right and the action table of 08 §3.2. Other
families are added with their categories; the module-wide action rights of 08
§2.2 B arrive with catalog revision 2 (SEC-01 full) - until then a caller without
a full-access role cannot pass an action that needs one, which is the intended
fail-closed state.

:func:`missing_catalog_codes` is the start-up check: every code named here must be
an active ``permissions`` row.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.permission_service import FULL_ACCESS_ROLES, OFFICE_SCOPE_VIEW_ALL

#: 08 §2.1: the "privileged roles" of PD-11. They hold every right and class of the
#: module and are report-unrestricted for offices.
REPORT_FULL_ACCESS_ROLES: frozenset[str] = FULL_ACCESS_ROLES | {"owner"}


@dataclass(frozen=True)
class RightFamily:
    key: str
    view_only: str | None
    full_control: str
    #: 08 §2.3: metric families this right lets the caller query (dashboards, P1).
    metric_families: tuple[str, ...] = ()
    provider_restriction: str = "none"

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(c for c in (self.view_only, self.full_control) if c)


#: 08 §2.2 A (S3: the daily family only).
FAMILIES: dict[str, RightFamily] = {
    "daily": RightFamily(
        "daily",
        view_only="reports_daily_reports_screen_view_only",
        full_control="reports_daily_reports_screen_full_control",
    ),
}

#: 08 §2.2 E.
SCOPE_VIEW_ALL_OFFICES = OFFICE_SCOPE_VIEW_ALL

#: 08 §2.2 B (codes created by catalog revision 2, SEC-01 full).
EXPORT_DATA_FILES = "reports_export_data_files"
SCHEDULE_OWN = "reports_schedule_own"
SHARE = "reports_share"
SHARE_ORGANIZATION = "reports_share_organization"
RUNS_PIN = "reports_runs_pin"

#: 08 §3.2 action table: action -> (family level, module-wide codes required in addition).
#: level ``view`` = View Only or Full Control; ``full`` = Full Control only.
ACTIONS: dict[str, tuple[str, tuple[str, ...]]] = {
    "catalog": ("view", ()),
    "run": ("view", ()),
    "validate": ("view", ()),
    "options": ("view", ()),
    "view": ("view", ()),
    "drill": ("view", ()),
    "save_view": ("view", ()),
    "commit": ("full", ()),
    "print": ("full", ()),
    "export_pdf": ("full", ()),
    "export_xlsx": ("full", (EXPORT_DATA_FILES,)),
    "export_csv": ("full", (EXPORT_DATA_FILES,)),
    "schedule": ("full", (SCHEDULE_OWN,)),
    "share": ("view", (SHARE,)),
    "share_organization": ("view", (SHARE_ORGANIZATION,)),
    "pin": ("full", (RUNS_PIN,)),
}

#: Module-wide codes not yet in the catalog (created by SEC-01 full). Excluded from
#: the start-up check until then; listed so the omission is explicit.
PENDING_CATALOG_REVISION: frozenset[str] = frozenset(
    {EXPORT_DATA_FILES, SCHEDULE_OWN, SHARE, SHARE_ORGANIZATION, RUNS_PIN}
)


def family_for_code(code: str) -> RightFamily | None:
    for fam in FAMILIES.values():
        if code in fam.codes:
            return fam
    return None


def registry_codes() -> set[str]:
    out = {SCOPE_VIEW_ALL_OFFICES}
    for fam in FAMILIES.values():
        out |= set(fam.codes)
    for _, extra in ACTIONS.values():
        out |= set(extra)
    return out


def missing_catalog_codes(db: Session) -> list[str]:
    """Registry codes that are not active ``permissions`` rows (start-up check)."""
    from app.db.models import Permission  # noqa: PLC0415

    wanted = registry_codes() - PENDING_CATALOG_REVISION
    active = set(
        db.execute(
            select(Permission.code).where(
                Permission.code.in_(wanted), Permission.is_active.is_(True)
            )
        )
        .scalars()
        .all()
    )
    return sorted(wanted - active)
