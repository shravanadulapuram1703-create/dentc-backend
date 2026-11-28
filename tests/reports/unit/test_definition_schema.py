"""ENG-03 schema + serialisation, FLT-01 registry-load failures, ENG-19 definition fixture."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError as PydanticValidationError

from app.reports import registry
from app.reports.definitions.schema import (
    Block,
    Column,
    DefinitionError,
    Grouping,
    GroupLevel,
    Option,
    Param,
    ReportDefinition,
    ReportFormat,
)
from app.reports.params.expr import eq
from app.schemas.report_engine import ReportDefinitionRead

FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "definitions"
    / "daily.production_report.json"
)

FULL_ACCESS = {
    "can_run": True,
    "can_print": True,
    "can_export": True,
    "export_formats": ["pdf", "xlsx", "csv"],
    "can_schedule": True,
    "can_share": True,
    "can_commit": False,
    "hidden_data_classes": [],
    "hidden_parameters": [],
}


def _production():
    return registry.get("daily.production_report")


def test_production_report_serialises_and_matches_the_strict_read_model():
    body, h = registry.served(_production())
    assert h.startswith("sha256:") and body["definition_hash"] == h
    model = ReportDefinitionRead.model_validate({**body, "access": FULL_ACCESS})
    assert model.report_key == "daily.production_report"
    assert [p.key for p in model.parameters] == ["office_scope", "date_range", "production_by"]


def test_served_parameters_follow_the_documented_json_of_02_3_11():
    params = {p["key"]: p for p in registry.served(_production())[0]["parameters"]}
    # 02 §3.11 served JSON, the office scope and date range entries.
    # 04 §6.1 adds office_group_ids to the three value keys of the 02 example.
    assert params["office_scope"]["value_keys"] == [
        "office_ids",
        "office_group_id",
        "office_group_ids",
        "all_offices",
    ]
    assert params["office_scope"]["default"] == {"token": "working_office"}
    assert params["office_scope"]["legacy_option_map"] == {
        "Office": "office_ids",
        "Office Group": "office_group_id",
    }
    assert params["date_range"]["value_keys"] == ["date_from", "date_to", "date_preset"]
    assert params["date_range"]["default"] == {"date_preset": "today"}
    assert params["date_range"]["validation"] == {"max_span_days": 366}
    assert params["production_by"]["required"] is True
    assert params["production_by"]["options"] == [
        {"value": "code", "label": "Code", "legacy_label": "Code"}
    ]


def test_server_only_fields_are_not_served():
    text = json.dumps(registry.served(_production())[0])
    for secret in (
        "escalate_when",
        "label_columns",
        "builder",
        "reconciles_with",
        "cacheable",
        "rpt_office_dim",
    ):
        assert secret not in text


def test_computed_columns_take_the_class_of_their_inputs():
    cols = {
        c["key"]: c
        for c in registry.served(_production())[0]["report_formats"][0]["blocks"][0]["columns"]
    }
    assert (
        cols["avg_charge"]["data_class"] == "financial_practice"
    )  # charges(fin) / perf_count(agg)
    assert cols["avg_duration"]["data_class"] == "aggregate"
    assert cols["avg_charge"]["total"] == {"fn": "ratio", "args": ["charges", "perf_count"]}
    assert cols["pct_of_group"]["total"] == {"fn": "share_of_parent", "args": ["charges"]}


def test_strict_read_model_rejects_unknown_fields():
    body = {**registry.served(_production())[0], "access": FULL_ACCESS, "surprise": 1}
    with pytest.raises(PydanticValidationError):
        ReportDefinitionRead.model_validate(body)
    body = json.loads(json.dumps({**registry.served(_production())[0], "access": FULL_ACCESS}))
    body["parameters"][0]["bogus"] = True
    with pytest.raises(PydanticValidationError):
        ReportDefinitionRead.model_validate(body)


def test_dataclasses_reject_unknown_fields():
    with pytest.raises(TypeError):
        Param("x", "enum", "X", colour="red")  # type: ignore[call-arg]
    with pytest.raises(DefinitionError):
        Column("x", "X", "currency", data_class="aggregate")


def test_definition_fixture_is_current():
    """ENG-19: the fixture the frontend consumes equals the served JSON.

    Regenerate with ``python -m scripts.export_report_fixtures``.
    """
    expected = json.loads(FIXTURE.read_text(encoding="utf-8"))
    served = json.loads(json.dumps({**registry.served(_production())[0], "access": FULL_ACCESS}))
    assert served == expected


# ── registry-load failures (FLT-01 acceptance) ──────────────────────────────


def _base(**overrides) -> ReportDefinition:
    defn = _production()
    return replace(defn, report_key="daily.s3_probe", **overrides)


def _main_block(cols):
    return [ReportFormat("summary", "Summary", blocks=[Block("main", columns=cols)])]


def test_unknown_parameter_type_fails_at_load():
    with pytest.raises(DefinitionError, match="unknown type"):
        registry.validate_definition(_base(parameters=[Param("x", "no_such_type", "X")]))


def test_expression_naming_an_undeclared_key_fails_at_load():
    p = Param(
        "production_by",
        "enum",
        "P",
        options=[Option("code", "Code")],
        default="code",
        enabled_when=eq("nope", 1),
    )
    with pytest.raises(DefinitionError, match="undeclared value key"):
        registry.validate_definition(_base(parameters=[p]))


def test_cyclic_dependency_fails_at_load():
    a = Param("a", "enum", "A", options=[Option("x", "X")], default="x", enabled_when=eq("b", "x"))
    b = Param("b", "enum", "B", options=[Option("x", "X")], default="x", visible_when=eq("a", "x"))
    with pytest.raises(DefinitionError, match="cyclic"):
        registry.validate_definition(_base(parameters=[a, b], title_templates=[]))


def test_dependency_order_is_topological():
    a = Param("a", "enum", "A", options=[Option("x", "X")], default="x", enabled_when=eq("b", "x"))
    b = Param("b", "enum", "B", options=[Option("x", "X")], default="x")
    assert registry.param_order(_base(parameters=[a, b], title_templates=[])) == ["b", "a"]


def test_duplicate_value_key_and_bad_default_fail():
    p1 = Param("a", "enum", "A", options=[Option("x", "X")], default="x")
    p2 = Param("b", "enum", "B", options=[Option("x", "X")], default="x", value_keys=["a"])
    with pytest.raises(DefinitionError, match="duplicate value key"):
        registry.validate_definition(_base(parameters=[p1, p2], title_templates=[]))
    p3 = Param("a", "enum", "A", options=[Option("x", "X")], default="y")
    with pytest.raises(DefinitionError, match="default"):
        registry.validate_definition(_base(parameters=[p3], title_templates=[]))


def test_column_without_data_class_and_bad_group_key_fail():
    with pytest.raises(DefinitionError, match="data_class"):
        registry.validate_definition(_base(report_formats=_main_block([Column("x", "X", "text")])))
    cols = [Column("x", "X", "text", data_class="aggregate")]
    fmt = [
        ReportFormat(
            "summary",
            "Summary",
            blocks=[
                Block(
                    "main", columns=cols, grouping=Grouping(fixed_outer=[GroupLevel(["office_id"])])
                )
            ],
        )
    ]
    with pytest.raises(DefinitionError, match="group key"):
        registry.validate_definition(_base(report_formats=fmt))


def test_bad_report_key_and_category_mismatch_fail():
    with pytest.raises(DefinitionError):
        registry.validate_definition(replace(_production(), report_key="Daily.Production"))
    with pytest.raises(DefinitionError, match="category"):
        registry.validate_definition(replace(_production(), report_key="monthly.production_report"))
