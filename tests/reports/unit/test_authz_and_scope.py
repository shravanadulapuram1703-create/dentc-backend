"""SEC-03 rights registry, SEC-04 ``authorize()`` decision table, SEC-05 office rule."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.core.config import settings
from app.reports import authz, registry, rights, scope
from app.reports.scope import ALL, OfficeNotAssigned, UnknownReference

from .helpers import make_principal, seed_offices

VIEW = "reports_daily_reports_screen_view_only"
FULL = "reports_daily_reports_screen_full_control"
ALIAS = "appointments_add_appointment_in_other_office"
REPO = Path(__file__).resolve().parents[3]


def _defn():
    return registry.get("daily.production_report")


# ── SEC-03 ──────────────────────────────────────────────────────────────────


def test_daily_family_matches_08_2_2_A_and_exists_in_the_curated_catalog():
    fam = rights.FAMILIES["daily"]
    assert (fam.view_only, fam.full_control) == (VIEW, FULL)
    from app.services.access_rights_catalog import ADDED_RIGHTS

    keep = set(
        (REPO / "docs/setup/implement/handover/KEEP_codes.txt").read_text(encoding="utf-8").split()
    )
    keep |= {r["code"] for r in ADDED_RIGHTS}  # the curated catalog = KEEP + ADDED
    missing = (rights.registry_codes() - rights.PENDING_CATALOG_REVISION) - keep
    assert not missing


def test_every_registered_definition_names_a_registry_family():
    for defn in registry.all_definitions():
        assert rights.family_for_code(defn.right_code) is not None, defn.report_key


def test_start_up_check_reports_missing_codes(db_session):
    from app.db.models import Permission

    assert set(rights.missing_catalog_codes(db_session)) == {
        VIEW,
        FULL,
        rights.SCOPE_VIEW_ALL_OFFICES,
    }
    for code in (VIEW, FULL, rights.SCOPE_VIEW_ALL_OFFICES):
        db_session.add(Permission(code=code, label=code, category="Reports", is_active=True))
    db_session.commit()
    assert rights.missing_catalog_codes(db_session) == []


# ── SEC-04 decision table (08 §3.2) ─────────────────────────────────────────

EXPORT = rights.EXPORT_DATA_FILES

CASES = [
    # (role, codes, action, allowed)
    ("front_desk", [VIEW], "catalog", True),
    ("front_desk", [VIEW], "run", True),
    ("front_desk", [VIEW], "validate", True),
    ("front_desk", [VIEW], "print", False),  # View Only cannot print
    ("front_desk", [VIEW], "export_pdf", False),
    ("front_desk", [FULL], "run", True),  # Full Control implies View Only
    ("front_desk", [FULL], "print", True),
    ("front_desk", [FULL], "export_pdf", True),
    ("front_desk", [FULL], "export_csv", False),  # two keys: data-file right missing
    ("front_desk", [FULL, EXPORT], "export_csv", True),
    ("front_desk", [VIEW, EXPORT], "export_xlsx", False),
    ("front_desk", [FULL], "schedule", False),  # needs reports_schedule_own
    ("front_desk", [FULL, rights.SCHEDULE_OWN], "schedule", True),
    ("front_desk", [VIEW], "share", False),
    ("front_desk", [VIEW, rights.SHARE], "share", True),
    ("front_desk", [VIEW], "commit", False),  # no writes format at all
    ("front_desk", [], "run", False),  # user in no group: strict rule
    ("front_desk", ["some_other_right"], "run", False),
    ("manager", [], "run", False),  # manager holds nothing by role
    ("admin", [], "export_csv", True),
    ("super_admin", [], "schedule", True),
    ("owner", [], "print", True),  # REPORT_FULL_ACCESS_ROLES includes owner
    ("owner", [], "commit", False),  # object condition binds full access too
]


@pytest.mark.parametrize(("role", "codes", "action", "allowed"), CASES)
def test_authorize_decision_table(role, codes, action, allowed):
    p = make_principal(1, role=role, codes=codes)
    assert authz.is_allowed(p, _defn(), action) is allowed
    if not allowed:
        with pytest.raises(authz.PermissionDenied) as exc:
            authz.authorize(p, _defn(), action)
        assert exc.value.code == "permission_denied"
        assert exc.value.details["action"] == action
        assert "required_any_of" in exc.value.details


def test_refusal_names_the_family_codes():
    with pytest.raises(authz.PermissionDenied) as exc:
        authz.authorize(make_principal(1, codes=["x"]), _defn(), "run")
    assert set(exc.value.details["required_any_of"]) == {VIEW, FULL}


def test_access_object():
    acc = authz.access_for(make_principal(1, codes=[FULL]), _defn())
    assert acc["can_run"] and acc["can_print"] and acc["export_formats"] == ["pdf"]
    assert acc["can_export"] and not acc["can_schedule"] and not acc["can_commit"]
    acc = authz.access_for(make_principal(1, codes=[VIEW]), _defn())
    assert acc["can_run"] and not acc["can_print"] and not acc["can_export"]


# ── SEC-05 office rule (08 §4.1) ────────────────────────────────────────────


@pytest.fixture
def offices(db_session):
    return seed_offices(db_session, db_session._tenant_id)


@pytest.fixture
def ungated():
    old = settings.REPORT_UNGATED_OFFICE_ACCESS
    yield
    settings.REPORT_UNGATED_OFFICE_ACCESS = old


def test_allowed_offices_rule():
    assert scope.allowed_offices(make_principal(1, role="admin")) is ALL
    assert scope.allowed_offices(make_principal(1, role="owner")) is ALL
    assert scope.allowed_offices(make_principal(1, codes=[rights.SCOPE_VIEW_ALL_OFFICES])) is ALL
    # The scheduling alias, the manager role and a plain assignment never widen.
    assert scope.allowed_offices(make_principal(1, codes=[ALIAS], assigned=[3])) == {3}
    assert scope.allowed_offices(make_principal(1, role="manager", assigned=[3])) == {3}
    assert scope.allowed_offices(make_principal(1, codes=[ALIAS])) == frozenset()


def test_zero_assignments_is_refused_unless_ungated(db_session, offices, ungated):
    p = make_principal(db_session._tenant_id, codes=[VIEW, ALIAS])
    settings.REPORT_UNGATED_OFFICE_ACCESS = False
    with pytest.raises(OfficeNotAssigned) as exc:
        scope.resolve_office_set(db_session, p, office_ids=[offices["east1"]])
    assert exc.value.details["reason"] == "no_office_assignment"
    with pytest.raises(OfficeNotAssigned):
        scope.resolve_office_set(db_session, p)  # no key: still refused
    settings.REPORT_UNGATED_OFFICE_ACCESS = True
    assert scope.resolve_office_set(db_session, p) is None
    assert scope.resolve_office_set(db_session, p, office_ids=[offices["west"]]) == [
        offices["west"]
    ]


@pytest.mark.parametrize("who", ["alias_holder", "manager_one_office"])
def test_restricted_callers_get_403_for_everything_outside_their_office(db_session, offices, who):
    t = db_session._tenant_id
    p = (
        make_principal(t, codes=[VIEW, ALIAS], assigned=[offices["east1"]])
        if who == "alias_holder"
        else make_principal(t, role="manager", codes=[VIEW], assigned=[offices["east1"]])
    )
    with pytest.raises(OfficeNotAssigned) as exc:
        scope.resolve_office_set(db_session, p, office_ids=[offices["west"]])
    assert exc.value.details["office_id"] == offices["west"]
    assert exc.value.details["assigned_office_ids"] == [offices["east1"]]
    with pytest.raises(OfficeNotAssigned) as exc:
        scope.resolve_office_set(db_session, p, all_offices=True)
    assert exc.value.details["required_any_of"] == [rights.SCOPE_VIEW_ALL_OFFICES]
    # Group intersected with the assignment: east1 is in the group.
    assert scope.resolve_office_set(db_session, p, office_group_id=offices["group"]) == [
        offices["east1"]
    ]
    # No key / "all" -> the assigned set; never tenant-wide.
    assert scope.resolve_office_set(db_session, p) == [offices["east1"]]
    assert scope.resolve_office_set(db_session, p, office_ids="all") == [offices["east1"]]


def test_group_outside_assignments_is_403(db_session, offices):
    p = make_principal(db_session._tenant_id, codes=[VIEW], assigned=[offices["west"]])
    with pytest.raises(OfficeNotAssigned) as exc:
        scope.resolve_office_set(db_session, p, office_group_id=offices["group"])
    assert exc.value.details["reason"] == "office_group_outside_assignments"


def test_unrestricted_caller(db_session, offices):
    p = make_principal(db_session._tenant_id, role="admin")
    assert scope.resolve_office_set(db_session, p) is None
    assert scope.resolve_office_set(db_session, p, all_offices=True) is None
    assert scope.resolve_office_set(db_session, p, office_ids="all") is None
    assert scope.resolve_office_set(db_session, p, office_group_id="all") == sorted(
        [offices["east1"], offices["east2"]]
    )
    assert scope.resolve_office_set(db_session, p, office_group_ids=[offices["group"]]) == sorted(
        [offices["east1"], offices["east2"]]
    )
    with pytest.raises(UnknownReference):
        scope.resolve_office_set(db_session, p, office_ids=[987654])
    with pytest.raises(UnknownReference):
        scope.resolve_office_set(db_session, p, office_group_id=987654)


def test_my_offices_token(db_session, offices):
    p = make_principal(
        db_session._tenant_id, codes=[VIEW], assigned=[offices["east1"], offices["west"]]
    )
    assert scope.resolve_office_set(
        db_session, p, my_offices=True, working_office_id=offices["east1"]
    ) == sorted([offices["east1"], offices["west"]])


def test_no_report_code_calls_the_platform_resolver():
    """SEC-05 lint: the engine decides offices itself (08 §4.1). Names in code only."""
    banned = {
        "validate_target_office",
        "assert_office_path_access",
        "require_all_offices",
        "resolve_list_office_filter",
        "can_view_all",
    }
    hits = []
    for path in (REPO / "app" / "reports").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            name = (
                node.id
                if isinstance(node, ast.Name)
                else node.attr
                if isinstance(node, ast.Attribute)
                else (None)
            )
            if isinstance(node, ast.ImportFrom):
                name = next((a.name for a in node.names if a.name in banned), None)
            if name in banned:
                hits.append(f"{path.name}:{node.lineno}:{name}")
    assert not hits, hits
