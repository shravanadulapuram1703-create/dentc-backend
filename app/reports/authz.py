"""The single ``authorize()`` of the report engine (SEC-04 / ENG-07; 08 §3.2).

Every report, dashboard and metric check goes through :func:`authorize`. It uses
the strict rule (a user in no group holds nothing). Order, stopping at the first
refusal:

1. engine enabled (router gate) / report not disabled for the tenant (P1 setting)
2. full-access role -> allow
3. family level of the definition's right for the action (``action_right_codes``
   replaces the family code for that action)
4. module-wide action right (two keys)
5. object conditions (``schedulable``, output enabled, writes format for commit)

Deferred: rights shadow (08 §3.5, ``REPORT_RIGHTS_SHADOW``), ``can_view_run``
(runs arrive in S4), data classes (SEC-07: ``hidden_data_classes`` is ``[]``).
"""

from __future__ import annotations

from app.core.exceptions import ForbiddenError
from app.reports import rights
from app.reports.definitions.schema import ReportDefinition
from app.reports.principal import ReportPrincipal

EXPORT_FORMATS = ("pdf", "xlsx", "csv")


class PermissionDenied(ForbiddenError):
    code = "permission_denied"


def _family_codes(defn: ReportDefinition, level: str) -> tuple[str, ...]:
    fam = rights.family_for_code(defn.right_code)
    if fam is None:
        # Not a registered family code: the code itself is the only key.
        return (defn.right_code,)
    if level == "full":
        return (fam.full_control,)
    return fam.codes


def check(principal: ReportPrincipal, defn: ReportDefinition, action: str) -> list[str] | None:
    """``None`` when allowed, else the ``required_any_of`` list of the refusal."""
    if action not in rights.ACTIONS:
        raise ValueError(f"unknown report action {action!r}")
    level, module_codes = rights.ACTIONS[action]

    # Step 5 (object conditions) applies to full-access roles too.
    if action == "schedule" and not defn.schedulable:
        return []
    if (
        action.startswith("export_")
        and action[len("export_") :] not in defn.outputs.enabled_formats()
    ):
        return []
    if action == "print" and not defn.outputs.pdf.enabled:
        return []
    if action == "commit" and not any(
        (f.side_effects or defn.side_effects) == "writes" for f in defn.report_formats
    ):
        return []

    if principal.full_access:  # step 2
        return None

    override = defn.action_right_codes.get(action)
    family = (override,) if override else _family_codes(defn, level)
    if not principal.has_strict(*family):  # step 3
        return list(family)
    for code in module_codes:  # step 4: every module-wide code is required (AND)
        if not principal.has_strict(code):
            return [code]
    return None


def authorize(principal: ReportPrincipal, defn: ReportDefinition, action: str) -> None:
    """Raise 403 ``permission_denied`` unless ``principal`` may do ``action``."""
    required = check(principal, defn, action)
    if required is None:
        return
    raise PermissionDenied(
        "You do not have permission to do this with this report.",
        details={
            "report_key": defn.report_key,
            "action": action,
            "required_any_of": required,
            "groups": list(principal.groups),
        },
    )


def is_allowed(principal: ReportPrincipal, defn: ReportDefinition, action: str) -> bool:
    return check(principal, defn, action) is None


def access_for(principal: ReportPrincipal, defn: ReportDefinition) -> dict:
    """The per-caller ``access`` object served with catalog entries and definitions."""
    export_formats = [f for f in EXPORT_FORMATS if is_allowed(principal, defn, f"export_{f}")]
    return {
        "can_run": is_allowed(principal, defn, "run"),
        "can_print": is_allowed(principal, defn, "print"),
        "can_export": bool(export_formats),
        "export_formats": export_formats,
        "can_schedule": is_allowed(principal, defn, "schedule"),
        "can_share": is_allowed(principal, defn, "share"),
        "can_commit": is_allowed(principal, defn, "commit"),
        "hidden_data_classes": [],
        "hidden_parameters": [],
    }
