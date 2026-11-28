"""Parameter validation pipeline (ENG-06; 04 §13.2, 02 §4.1 steps 3-5).

One code path for validate, inline runs, background runs, saved-view resolve and
schedules. Actions (04 §13.2):

1. reject undeclared value keys                       -> ``unknown_parameter``
2. fill missing keys from the definition default (tokens kept)
3. parse each value with its type handler            -> ``invalid_parameter``
4. resolve the office scope against the caller (``app.reports.scope``), set
   ``ctx.multi_office`` and the reference time zone   -> 403 ``office_not_assigned``
5. ``visible_when`` / ``enabled_when`` / ``forced_when`` in topological order,
   replacing disabled values by ``disabled_value``    -> ``disabled[]``, ``warnings[]``
6. resolve date presets and tokens in the reference zone
7. required values, range order, span                -> ``parameter_required``,
   ``invalid_date_range``, ``range_too_large``
10. return resolved ``params``, ``disabled[]``, ``warnings[]``, ``ctx{}``,
   ``criteria_echo[]``, ``params_hash``

Actions 8 (reference checks against option sources) and 9 (data-class profile)
are FLT-02 / SEC-07. Parameter errors are collected (``errors[]``); 403 scope
errors are raised. The ``X-Office-ID`` header is never read here (C15): the same
body gives the same result whatever the header says.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.datetimes import DEFAULT_TIMEZONE
from app.reports import scope as rscope
from app.reports.definitions.schema import Param, ReportDefinition, canonical_json
from app.reports.params import dates
from app.reports.params import expr as rexpr
from app.reports.params.types import OFFICE_KEYS, ParamError, canonical, handler_for
from app.reports.principal import ReportPrincipal
from app.reports.registry import param_order

COST_ORDER = ("instant", "interactive", "background")


@dataclass
class PipelineResult:
    params: dict[str, Any] = field(default_factory=dict)
    params_input: dict[str, Any] = field(default_factory=dict)
    disabled: list[str] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)
    ctx: dict[str, Any] = field(default_factory=dict)
    criteria_echo: list[dict] = field(default_factory=list)
    title: str = ""
    cost_class: str = "interactive"
    reference_time_zone: str | None = None
    reference_date: date | None = None
    office_ids: list[int] | None = None
    params_hash: str | None = None

    @property
    def ok(self) -> bool:
        return not self.errors


def _err(p: Param | None, vk: str, code: str, message: str, reason: str | None = None) -> dict:
    return ParamError(code, reason, vk, message, p.key if p else None).as_dict()


def _payroll_week_start(db: Session, tenant_id: int) -> int:
    from app.db.models.staff import TimeClockSettings  # noqa: PLC0415

    day = db.execute(
        select(TimeClockSettings.week_start_day)
        .where(TimeClockSettings.tenant_id == tenant_id)
        .limit(1)
    ).scalar_one_or_none()
    return dates.week_start_index(day)


def _reference_zone(
    offices: list[rscope.OfficeInfo], working_office_id: int | None, working_tz: str | None
) -> tuple[str, bool]:
    """04 §7.5: shared zone of the office set; else the working office's + mixed flag."""
    zones = {o.timezone or DEFAULT_TIMEZONE for o in offices}
    if len(zones) == 1:
        return zones.pop(), False
    if not zones:
        return working_tz or DEFAULT_TIMEZONE, False
    return working_tz or DEFAULT_TIMEZONE, True


def run_pipeline(
    db: Session,
    defn: ReportDefinition,
    principal: ReportPrincipal,
    raw_params: dict[str, Any] | None,
    *,
    working_office_id: int | None = None,
    now: datetime | None = None,
) -> PipelineResult:
    raw = dict(raw_params or {})
    res = PipelineResult(params_input=dict(raw), cost_class=defn.cost_class, title=defn.title)
    params_by_key = {p.key: p for p in defn.parameters}
    owner: dict[str, Param] = {}
    for p in defn.parameters:
        for vk in handler_for(p).value_keys(p):
            owner[vk] = p

    # 1. unknown value keys
    for vk in sorted(raw):
        if vk not in owner:
            res.errors.append(_err(None, vk, "unknown_parameter", f"Unknown parameter {vk}."))

    # 2 + 3. defaults and parsing, per parameter
    values: dict[str, dict[str, Any]] = {}
    sent: dict[str, bool] = {}
    for p in defn.parameters:
        h = handler_for(p)
        sent[p.key] = any(vk in raw for vk in h.value_keys(p))
        try:
            values[p.key] = h.parse(p, h.fill_defaults(p, raw))
        except ParamError as e:
            res.errors.append(e.as_dict())
            values[p.key] = {}
    if res.errors:
        return res

    # 4. scope (raises 403 / 422 unknown_reference); working office first (S-2)
    if working_office_id is not None:
        rscope.check_office(db, principal, working_office_id, field="working_office_id")
    scope_param = next((p for p in defn.parameters if p.type == "office_scope"), None)
    office_ids: list[int] | None = None
    if scope_param is not None:
        ov = values[scope_param.key]
        resolved = _resolve_office_scope(db, principal, scope_param, ov, working_office_id, res)
        if res.errors:
            return res
        office_ids = resolved
    elif defn.scope.office_mode != "none":
        office_ids = rscope.resolve_office_set(db, principal)
    res.office_ids = office_ids
    offices = rscope.office_infos(db, principal.tenant_id, office_ids)
    working_tz = None
    if working_office_id is not None:
        w = rscope.office_infos(db, principal.tenant_id, [working_office_id])
        working_tz = w[0].timezone if w else None
    tz, mixed = _reference_zone(offices, working_office_id, working_tz)
    res.reference_time_zone = tz
    res.ctx = {
        "multi_office": len(offices) > 1,
        "provider_restricted": False,
        "user_restricted": False,
        "feature": {},
    }
    if mixed:
        res.warnings.append(
            {
                "code": "mixed_time_zones",
                "message": f"The selected offices span time zones; dates use {tz}.",
            }
        )

    # 5. visibility / enablement / forced values in dependency order
    flat = _flatten(values)
    for key in param_order(defn):
        p = params_by_key[key]
        h = handler_for(p)
        forced = next((v for w, v in p.forced_when if rexpr.evaluate(w, flat, res.ctx)), ...)
        if forced is not ...:
            new = h.forced_values(p, forced)
            if sent[key] and new != values[key]:
                res.warnings.append({"code": "value_forced", "param": key})
            values[key] = h.parse(p, new)
        else:
            enabled = p.enabled_when is None or rexpr.evaluate(p.enabled_when, flat, res.ctx)
            visible = p.visible_when is None or rexpr.evaluate(p.visible_when, flat, res.ctx)
            if not (enabled and visible):
                if sent[key]:
                    res.warnings.append({"code": "value_disabled", "param": key})
                values[key] = h.parse(p, h.default_values(p))
                res.disabled.append(key)
            elif p.type == "enum":
                chosen = values[key].get(h.value_keys(p)[0])
                opt = next((o for o in p.options if o.value == chosen), None)
                if opt is not None and (
                    (
                        opt.enabled_when is not None
                        and not rexpr.evaluate(opt.enabled_when, flat, res.ctx)
                    )
                    or (
                        opt.visible_when is not None
                        and not rexpr.evaluate(opt.visible_when, flat, res.ctx)
                    )
                ):
                    res.errors.append(
                        _err(
                            p,
                            key,
                            "invalid_parameter",
                            f"{chosen} is not available for {p.label} here.",
                            "option_disabled",
                        )
                    )
        flat = _flatten(values)
    if res.errors:
        return res

    # 6. dates in the reference zone
    today = dates.today_in(tz, now)
    res.reference_date = today
    week_start = _payroll_week_start(db, principal.tenant_id) if defn.week_start == "payroll" else 0
    resolved: dict[str, Any] = {}
    span_days = 0
    for p in defn.parameters:
        h = handler_for(p)
        v = values[p.key]
        if p.type == "date_range" and p.key not in res.disabled:
            f, t, pr = h.value_keys(p)
            preset = v.get(pr)
            try:
                if preset and preset != "custom":
                    d_from, d_to = dates.resolve_preset(preset, today, week_start)
                else:
                    d_from = (
                        dates.resolve_value(v[f], today, week_start)
                        if v.get(f) is not None
                        else None
                    )
                    d_to = (
                        dates.resolve_value(v[t], today, week_start)
                        if v.get(t) is not None
                        else None
                    )
            except dates.DateTokenError:
                res.errors.append(
                    _err(
                        p,
                        pr,
                        "invalid_parameter",
                        f"{p.label} must be a date (MM/DD/YYYY).",
                        "invalid_date",
                    )
                )
                continue
            # 7. required / order / span
            if d_from is None or d_to is None:
                if _required(p, flat, res.ctx):
                    res.errors.append(
                        _err(
                            p,
                            f if d_from is None else t,
                            "parameter_required",
                            f"{p.label} is required.",
                        )
                    )
                resolved.update({f: d_from, t: d_to, pr: preset or "custom"})
                continue
            if d_from > d_to:
                res.errors.append(
                    _err(
                        p,
                        t,
                        "invalid_date_range",
                        f"{p.label}: the start must not be after the end.",
                        "range_order",
                    )
                )
                continue
            span = (d_to - d_from).days + 1
            limit = p.validation.get("max_span_days") or defn.limits.max_date_span_days
            if limit and span > limit:
                res.errors.append(
                    _err(
                        p,
                        t,
                        "range_too_large",
                        f"{p.label} is limited to {limit} days for this report.",
                    )
                )
                continue
            span_days = max(span_days, span)
            resolved.update({f: d_from, t: d_to, pr: preset or "custom"})
        elif p.type == "office_scope":
            continue
        else:
            for vk in h.value_keys(p):
                resolved[vk] = v.get(vk)
            if key_missing(p, v) and p.key not in res.disabled and _required(p, flat, res.ctx):
                res.errors.append(
                    _err(p, h.value_keys(p)[0], "parameter_required", f"{p.label} is required.")
                )
    if res.errors:
        return res
    if scope_param is not None:
        resolved["office_ids"] = office_ids
    res.params = resolved

    # 10. title, cost class, echo, hash
    flat = {**_flatten(values), **resolved}
    res.title = next(
        (t for w, t in defn.title_templates if rexpr.evaluate(w, flat, res.ctx)), defn.title
    )
    res.cost_class = _cost_class(defn, span_days, office_ids, offices)
    res.criteria_echo = _criteria_echo(defn, values, resolved, offices, office_ids, tz)
    res.params_hash = params_hash(defn, resolved)
    return res


def key_missing(p: Param, v: dict[str, Any]) -> bool:
    return handler_for(p).is_missing(p, v)


def _required(p: Param, flat: dict, ctx: dict) -> bool:
    if p.required_when is not None:
        return rexpr.evaluate(p.required_when, flat, ctx)
    return bool(p.required) if p.required is not None else p.type == "enum"


def _flatten(values: dict[str, dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for v in values.values():
        out.update(v)
    return out


def _resolve_office_scope(
    db: Session,
    principal: ReportPrincipal,
    p: Param,
    ov: dict[str, Any],
    working_office_id: int | None,
    res: PipelineResult,
) -> list[int] | None:
    if not ov:
        if p.required:
            res.errors.append(
                _err(p, "office_ids", "parameter_required", f"{p.label} is required.")
            )
        return rscope.resolve_office_set(db, principal)
    office_ids = ov.get("office_ids")
    if isinstance(office_ids, dict):
        token = office_ids["token"]
        if token == "working_office":  # noqa: S105 - a context token, not a secret
            if working_office_id is None:
                res.errors.append(
                    _err(
                        p,
                        "office_ids",
                        "parameter_required",
                        f"{p.label} is required: no working office was sent.",
                    )
                )
                return None
            return rscope.resolve_office_set(db, principal, office_ids=[working_office_id])
        return rscope.resolve_office_set(
            db, principal, my_offices=True, working_office_id=working_office_id
        )
    return rscope.resolve_office_set(
        db,
        principal,
        office_ids=office_ids,
        office_group_id=ov.get("office_group_id"),
        office_group_ids=ov.get("office_group_ids"),
        all_offices=bool(ov.get("all_offices")),
        working_office_id=working_office_id,
    )


def _cost_class(
    defn: ReportDefinition,
    span_days: int,
    office_ids: list[int] | None,
    offices: list[rscope.OfficeInfo],
) -> str:
    level = COST_ORDER.index(defn.cost_class)
    n_offices = len(offices)
    for rule, threshold in defn.escalate_when:
        hit = (rule == "date_span_days_gt" and span_days > threshold) or (
            rule == "office_count_gt" and n_offices > threshold
        )
        if hit:
            level = min(level + 1, len(COST_ORDER) - 1)
    return COST_ORDER[level]


def _criteria_echo(
    defn: ReportDefinition,
    values: dict,
    resolved: dict,
    offices: list[rscope.OfficeInfo],
    office_ids: list[int] | None,
    tz: str,
) -> list[dict]:
    out: list[dict] = []
    for p in sorted(defn.parameters, key=lambda x: x.order):
        h = handler_for(p)
        if p.type == "office_scope":
            text = "All offices" if office_ids is None else ", ".join(o.name for o in offices)
            out.append({"param": p.key, "label": p.label, "value": office_ids, "text": text})
        elif p.type == "date_range":
            f, t, pr = h.value_keys(p)
            if resolved.get(f) and resolved.get(t):
                text = f"{resolved[f]:%m/%d/%Y} - {resolved[t]:%m/%d/%Y} ({tz})"
                if defn.date_basis:
                    text = f"{text}, by {defn.date_basis.replace('_', ' ')}"
                out.append(
                    {
                        "param": p.key,
                        "label": p.label,
                        "value": {
                            f: resolved[f].isoformat(),
                            t: resolved[t].isoformat(),
                            pr: resolved.get(pr),
                        },
                        "text": text,
                    }
                )
        elif p.type == "enum":
            v = resolved.get(h.value_keys(p)[0])
            label = next((o.label for o in p.options if o.value == v), v)
            out.append({"param": p.key, "label": p.label, "value": v, "text": label})
    return out


def params_hash(defn: ReportDefinition, resolved: dict[str, Any]) -> str:
    """sha256 over the resolved **query** values (layout / output roles excluded).

    Presets are excluded: the resolved dates carry the meaning, so ``today`` and a
    custom range of the same day hash alike. Disabled parameters already hold their
    ``disabled_value``, so a value sent for one never changes the hash.
    """
    keys: dict[str, Any] = {}
    for p in defn.parameters:
        if p.role != "query":
            continue
        h = handler_for(p)
        vks = h.value_keys(p)
        if p.type == "date_range":
            vks = vks[:2]
        if p.type == "office_scope":
            vks = ["office_ids"]
        for vk in vks:
            if vk in OFFICE_KEYS and vk != "office_ids":
                continue
            keys[vk] = canonical(resolved.get(vk))
    body = canonical_json(
        {"report_key": defn.report_key, "v": defn.definition_version, "params": keys}
    )
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()
