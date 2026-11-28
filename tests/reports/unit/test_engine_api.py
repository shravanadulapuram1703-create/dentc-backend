"""ENG-05 endpoints and the ENG-06 pipeline through them; ENG-19 OpenAPI contract."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.core.config import settings
from app.main import app
from app.reports import registry
from app.reports.params.pipeline import run_pipeline
from app.reports.principal import get_report_principal

from .helpers import make_principal, seed_offices

KEY = "daily.production_report"
VIEW = "reports_daily_reports_screen_view_only"
URL = f"/api/v1/reports/definitions/{KEY}"


@pytest.fixture
def engine_on():
    old = settings.REPORTS_ENGINE_ENABLED
    settings.REPORTS_ENGINE_ENABLED = True
    yield
    settings.REPORTS_ENGINE_ENABLED = old


@pytest.fixture
def offices(db_session):
    return seed_offices(db_session, db_session._tenant_id)


@pytest.fixture
def as_principal(db_session):
    """Swap the caller for a ReportPrincipal built in the test."""

    def use(**kw):
        p = make_principal(db_session._tenant_id, **kw)
        app.dependency_overrides[get_report_principal] = lambda: p
        return p

    yield use
    app.dependency_overrides.pop(get_report_principal, None)


def _validate(client, params=None, working_office_id=None, headers=None):
    return client.post(
        f"{URL}/validate",
        json={"params": params or {}, "working_office_id": working_office_id},
        headers=headers or {},
    )


# ── catalog and definition ─────────────────────────────────────────────────


def test_catalog_lists_only_permitted_reports(client, engine_on, as_principal):
    r = client.get("/api/v1/reports/catalog")  # seeded super_admin
    entry = next(e for e in r.json()["reports"] if e["report_key"] == KEY)
    assert entry["access"]["can_run"] and entry["access"]["export_formats"] == [
        "pdf",
        "xlsx",
        "csv",
    ]
    assert r.json()["categories"] == ["daily"]

    as_principal(codes=["something_else"])
    assert client.get("/api/v1/reports/catalog").json()["reports"] == []
    refused = client.get("/api/v1/reports/catalog", params={"include_unavailable": True}).json()[
        "reports"
    ]
    assert [e["report_key"] for e in refused] == [KEY] and refused[0]["access"]["can_run"] is False

    as_principal(codes=[VIEW])
    entry = client.get("/api/v1/reports/catalog").json()["reports"][0]
    assert entry["access"]["can_run"] and not entry["access"]["can_print"]


def test_definition_etag_and_per_caller_body(client, engine_on, as_principal):
    r = client.get(URL)
    assert r.status_code == 200, r.text
    assert (
        r.headers["Cache-Control"] == "private, no-cache" and r.headers["Vary"] == "Authorization"
    )
    etag = r.headers["ETag"]
    assert r.json()["definition_hash"].startswith("sha256:")
    assert client.get(URL, headers={"If-None-Match": etag}).status_code == 304

    as_principal(codes=[VIEW])  # another caller on the same workstation: other access, other tag
    r2 = client.get(URL, headers={"If-None-Match": etag})
    assert r2.status_code == 200 and r2.headers["ETag"] != etag
    assert r2.json()["access"]["can_print"] is False
    assert r2.json()["definition_hash"] == r.json()["definition_hash"]


def test_definition_refused_and_unknown(client, engine_on, as_principal):
    assert (
        client.get("/api/v1/reports/definitions/daily.nope").json()["error"]["code"]
        == "report_not_found"
    )
    as_principal(codes=[])
    r = client.get(URL)
    assert r.status_code == 403 and r.json()["error"]["code"] == "permission_denied"


# ── validate: the pipeline ─────────────────────────────────────────────────


def test_defaults_resolve_with_a_working_office(client, engine_on, offices):
    r = _validate(client, working_office_id=offices["east1"])
    body = r.json()
    assert r.status_code == 200 and body["valid"], body
    assert body["params"]["office_ids"] == [offices["east1"]]
    assert body["params"]["date_preset"] == "today"
    assert body["params"]["date_from"] == body["params"]["date_to"] == body["reference_date"]
    assert body["params"]["production_by"] == "code"
    assert body["reference_time_zone"] == "America/New_York"
    assert body["title"] == "Production by Codes"
    assert body["ctx"]["multi_office"] is False
    assert [e["param"] for e in body["criteria_echo"]] == [
        "office_scope",
        "date_range",
        "production_by",
    ]
    assert body["criteria_echo"][0]["text"] == "East One"


def test_working_office_token_needs_a_working_office(client, engine_on, offices):
    body = _validate(client).json()
    assert not body["valid"]
    assert body["errors"][0]["code"] == "parameter_required"
    assert body["errors"][0]["value_key"] == "office_ids"


@pytest.mark.parametrize(
    ("params", "code", "reason"),
    [
        ({"bogus": 1}, "unknown_parameter", None),
        ({"production_by": "provider"}, "invalid_parameter", "invalid_option"),
        ({"office_ids": [1], "office_group_id": 2}, "invalid_parameter", "conflicting_office_keys"),
        ({"date_preset": "next_century"}, "invalid_parameter", "invalid_date"),
        ({"date_from": "11/01/2026", "date_to": "2026-11-02"}, "invalid_parameter", "invalid_date"),
        ({"date_from": "2026-11-05", "date_to": "2026-11-01"}, "invalid_date_range", "range_order"),
        ({"date_from": "2025-01-01", "date_to": "2026-11-01"}, "range_too_large", None),
    ],
)
def test_parameter_errors(client, engine_on, offices, params, code, reason):
    body = _validate(client, params, working_office_id=offices["east1"]).json()
    assert not body["valid"] and body["params"] == {}
    assert body["errors"][0]["code"] == code
    assert body["errors"][0].get("reason") == reason


def test_custom_range_with_tokens_and_iso_dates(client, engine_on, offices):
    body = _validate(
        client,
        {"date_from": "2026-11-01", "date_to": "2026-11-10"},
        working_office_id=offices["east1"],
    ).json()
    assert body["valid"] and body["params"]["date_preset"] == "custom"
    assert (body["params"]["date_from"], body["params"]["date_to"]) == ("2026-11-01", "2026-11-10")
    body = _validate(
        client,
        {"date_preset": "custom", "date_from": "today-6d", "date_to": "today"},
        working_office_id=offices["east1"],
    ).json()
    assert body["valid"], body


def test_restricted_user_is_refused_for_an_unassigned_office(
    client, engine_on, offices, as_principal
):
    as_principal(codes=[VIEW], assigned=[offices["east1"]])
    r = _validate(client, {"office_ids": [offices["west"]]}, working_office_id=offices["east1"])
    assert r.status_code == 403 and r.json()["error"]["code"] == "office_not_assigned"
    r = _validate(client, working_office_id=offices["west"])  # working office outside the set (S-2)
    assert r.status_code == 403
    r = _validate(client, {"all_offices": True}, working_office_id=offices["east1"])
    assert r.status_code == 403
    assert _validate(client, {"office_ids": "all"}, working_office_id=offices["east1"]).json()[
        "params"
    ]["office_ids"] == [offices["east1"]]


def test_zero_assignment_user_is_refused(client, engine_on, offices, as_principal):
    as_principal(codes=[VIEW, "appointments_add_appointment_in_other_office"])
    r = _validate(client, working_office_id=offices["east1"])
    assert r.status_code == 403
    assert r.json()["error"]["details"]["reason"] == "no_office_assignment"


def test_mixed_zones_warn_and_use_the_working_office_zone(client, engine_on, offices):
    body = _validate(
        client,
        {"office_ids": [offices["east1"], offices["west"]]},
        working_office_id=offices["west"],
    ).json()
    assert body["valid"] and body["ctx"]["multi_office"] is True
    assert body["reference_time_zone"] == "America/Los_Angeles"
    assert [w["code"] for w in body["warnings"]] == ["mixed_time_zones"]


def test_x_office_id_header_does_not_change_the_result(client, engine_on, offices):
    a = _validate(client, working_office_id=offices["east1"]).json()
    b = _validate(
        client, working_office_id=offices["east1"], headers={"X-Office-ID": str(offices["west"])}
    ).json()
    assert a == b


def test_selected_pacific_office_resolves_today_to_the_pacific_date(db_session, offices):
    """FLT-04 vector: working office Eastern, selected office Pacific, 00:30 Eastern."""
    p = make_principal(db_session._tenant_id, role="admin")
    now = datetime(2026, 11, 25, 5, 30, tzinfo=UTC)
    res = run_pipeline(
        db_session,
        registry.get(KEY),
        p,
        {"office_ids": [offices["west"]]},
        working_office_id=offices["east1"],
        now=now,
    )
    assert res.ok, res.errors
    assert res.reference_time_zone == "America/Los_Angeles"
    assert res.params["date_from"].isoformat() == "2026-11-24"


def test_params_hash_is_stable_and_ignores_presentation(db_session, offices):
    p = make_principal(db_session._tenant_id, role="admin")
    now = datetime(2026, 11, 25, 15, 0, tzinfo=UTC)
    defn = registry.get(KEY)

    def h(params):
        res = run_pipeline(db_session, defn, p, params, working_office_id=offices["east1"], now=now)
        assert res.ok, res.errors
        return res.params_hash

    base = h({})
    assert base == h({"date_preset": "today", "production_by": "code"})
    assert base == h({"date_from": "2026-11-25", "date_to": "2026-11-25"})  # same dates, other form
    assert base == h({"office_ids": {"token": "working_office"}})
    assert base != h({"date_preset": "yesterday"})


def test_cost_class_escalates_for_long_ranges(db_session, offices):
    p = make_principal(db_session._tenant_id, role="admin")
    res = run_pipeline(
        db_session,
        registry.get(KEY),
        p,
        {"date_preset": "this_year"},
        working_office_id=offices["east1"],
        now=datetime(2026, 11, 25, 15, tzinfo=UTC),
    )
    assert res.cost_class == "background"


# ── ENG-19 OpenAPI contract ────────────────────────────────────────────────


def test_openapi_has_the_engine_routes_while_the_engine_is_disabled():
    assert settings.REPORTS_ENGINE_ENABLED is False  # default settings
    app.openapi_schema = None
    spec = app.openapi()
    ops = {
        (path, m): op["operationId"]
        for path, item in spec["paths"].items()
        for m, op in item.items()
        if path.startswith("/api/v1/reports/") and isinstance(op, dict) and "operationId" in op
    }
    assert ops[("/api/v1/reports/catalog", "get")] == "list_report_catalog"
    assert ops[("/api/v1/reports/definitions/{report_key}", "get")] == "get_report_definition"
    assert (
        ops[("/api/v1/reports/definitions/{report_key}/validate", "post")]
        == "validate_report_parameters"
    )
    schemas = spec["components"]["schemas"]
    for name in (
        "ReportDefinitionRead",
        "ReportParameterRead",
        "ReportValidateResponse",
        "ReportAccess",
    ):
        assert name in schemas
    col_type = schemas["ReportColumnRead"]["properties"]["type"]
    assert set(col_type["enum"]) >= {"money", "percent", "id"}
