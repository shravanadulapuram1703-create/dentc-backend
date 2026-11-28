"""ENG-04 expression evaluator and FLT-04 date engine against the shared vectors."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

import pytest

from app.reports.params import dates
from app.reports.params import expr as rexpr

VEC = Path(__file__).resolve().parents[1] / "vectors"
EXPR = json.loads((VEC / "expr_vectors.json").read_text(encoding="utf-8"))
DATES = json.loads((VEC / "date_tokens.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", EXPR["cases"], ids=lambda c: json.dumps(c["expr"])[:60])
def test_expression_vectors(case):
    rexpr.validate(case["expr"])
    assert rexpr.evaluate(case["expr"], case["values"], case.get("ctx")) is case["expected"]


@pytest.mark.parametrize("bad", EXPR["invalid"], ids=lambda b: json.dumps(b))
def test_malformed_expressions_are_refused(bad):
    with pytest.raises(rexpr.ExpressionError):
        rexpr.validate(bad)


def test_value_keys_and_unknown_detection():
    e = rexpr.all_of(
        rexpr.eq("a", 1), rexpr.any_of(rexpr.truthy("b"), rexpr.not_(rexpr.ctx_is("multi_office")))
    )
    assert rexpr.value_keys(e) == {"a", "b"}
    assert not rexpr.has_unknown(e)
    assert rexpr.has_unknown(rexpr.all_of(rexpr.eq("a", 1), rexpr.UNKNOWN))


@pytest.mark.parametrize(
    "v", DATES["tokens"], ids=lambda v: f"{v['today']}:{v['token']}:{v['week_start']}"
)
def test_date_token_vectors(v):
    got = dates.resolve_token(v["token"], date.fromisoformat(v["today"]), v["week_start"])
    assert got.isoformat() == v["expected"]


@pytest.mark.parametrize("tok", DATES["invalid_tokens"])
def test_invalid_tokens(tok):
    assert not dates.is_token(tok)
    with pytest.raises(dates.DateTokenError):
        dates.resolve_token(tok, date(2026, 11, 25))


@pytest.mark.parametrize(
    "v",
    DATES["presets"] + DATES["legacy_mapping"],
    ids=lambda v: f"{v['preset']}:{v['week_start']}",
)
def test_preset_vectors(v):
    f, t = dates.resolve_preset(v["preset"], date.fromisoformat(v["today"]), v["week_start"])
    assert (f.isoformat(), t.isoformat()) == (v["from"], v["to"])


def test_every_preset_is_covered_by_a_vector():
    covered = {v["preset"] for v in DATES["presets"]}
    assert covered == set(dates.PRESETS)


@pytest.mark.parametrize("v", DATES["time_zone"], ids=lambda v: v["_case"])
def test_today_in_reference_zone(v):
    now = datetime.fromisoformat(v["now_utc"].replace("Z", "+00:00"))
    assert dates.today_in(v["zone"], now).isoformat() == v["today"]


def test_parse_date_value():
    assert dates.parse_date_value("2026-11-01") == date(2026, 11, 1)
    assert dates.parse_date_value("today-30d") == "today-30d"
    for bad in ("11/01/2026", "2026-13-01", "soon"):
        with pytest.raises(dates.DateTokenError):
            dates.parse_date_value(bad)


def test_week_start_index():
    assert dates.week_start_index("Monday") == 0
    assert dates.week_start_index("sunday") == 6
    assert dates.week_start_index(None) == 6  # time_clock_settings default
