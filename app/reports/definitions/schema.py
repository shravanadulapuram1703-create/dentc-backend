"""Report definition schema (ENG-03; 02 §3).

Frozen dataclasses, written as Python objects by the definition modules and
registered at import. :func:`serialize` produces the snake_case JSON served by
``GET /reports/definitions/{report_key}`` (``ReportDefinitionRead``). Server-only
fields (builders, ``escalate_when``, ``label_columns``, cache policy) never leave
the server. Dataclasses reject unknown keyword arguments, so a misspelt field
fails at import, not silently.

Walking-skeleton coverage: every structure of the worked example of 02 §3.11 is
modelled; pivot, charts, row/bulk actions and custom definitions are carried as
plain dicts until their items (ENG-11, ENG-26, P5) give them a shape.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

Expr = Any  # bool | list (app.reports.params.expr)

PARAM_ROLES = ("query", "layout", "output")
COLUMN_TYPES = (
    "text",
    "integer",
    "decimal",
    "money",
    "percent",
    "date",
    "datetime",
    "time",
    "duration",
    "boolean",
    "enum",
    "id",
)
TOTAL_FNS = (
    "sum",
    "count",
    "count_distinct",
    "min",
    "max",
    "avg",
    "ratio",
    "weighted_avg",
    "share_of_parent",
    "label",
    "none",
)
COST_CLASSES = ("instant", "interactive", "background")
KINDS = ("standard", "worklist", "custom")
STATUSES = ("active", "beta", "hidden", "deprecated")
PHASES = ("P0", "P1", "P2", "P3", "P4", "P5")
OFFICE_MODES = ("required", "optional", "none")
SHAPES = ("table", "matrix", "key_value")
PLACEMENTS = ("main", "report_start", "report_end", "after_group")

#: Data classes of 08 §5.1, ordered least -> most restrictive for derivation.
DATA_CLASS_ORDER = (
    "aggregate",
    "financial_practice",
    "provider_comp",
    "financial_patient",
    "payment_instrument",
    "phi_identified",
    "phi_sensitive",
    "clinical",
    "payroll_time",
    "payroll_wage",
    "user_activity",
    "security_users",
    "security_groups",
)


class DefinitionError(ValueError):
    """A definition is malformed (raised at registry load)."""


def _check(value: Any, allowed: tuple, what: str) -> None:
    if value not in allowed:
        raise DefinitionError(f"{what} {value!r} not in {allowed}")


# ── parameters ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Option:
    value: str
    label: str
    legacy_label: str | None = ...  # type: ignore[assignment]  # ... = same as label
    enabled_when: Expr | None = None
    visible_when: Expr | None = None
    description: str | None = None

    def served(self) -> dict:
        out: dict[str, Any] = {
            "value": self.value,
            "label": self.label,
            "legacy_label": self.label if self.legacy_label is ... else self.legacy_label,
        }
        _opt(out, "enabled_when", self.enabled_when)
        _opt(out, "visible_when", self.visible_when)
        _opt(out, "description", self.description)
        return out


@dataclass(frozen=True)
class Param:
    key: str
    type: str
    label: str
    section: str = ""
    order: int = 0
    role: str = "query"
    default: Any = None
    default_differs_reason: str | None = None
    help_text: str | None = None
    options: list[Option] = field(default_factory=list)
    options_source: str | None = None
    depends_on: list[str] = field(default_factory=list)
    required: bool | None = None  # None -> type default (enum: True)
    required_when: Expr | None = None
    enabled_when: Expr | None = None
    visible_when: Expr | None = None
    disabled_value: Any = ...  # ... = the default
    forced_when: list[tuple[Expr, Any]] = field(default_factory=list)
    validation: dict[str, Any] = field(default_factory=dict)
    accepts_all: bool = False
    accepts_none: bool = False
    data_class: str | None = None
    legacy_control_ids: list[str] = field(default_factory=list)
    legacy_option_map: dict[str, str] = field(default_factory=dict)
    legacy_note: str | None = None
    value_keys: list[str] | None = None  # None -> the type's value keys

    def __post_init__(self) -> None:
        _check(self.role, PARAM_ROLES, f"parameter {self.key}: role")

    @property
    def effective_disabled_value(self) -> Any:
        return self.default if self.disabled_value is ... else self.disabled_value


# ── columns, grouping, blocks ───────────────────────────────────────────────


@dataclass(frozen=True)
class Total:
    fn: str
    args: list[str] = field(default_factory=list)
    label: str | None = None

    def __post_init__(self) -> None:
        _check(self.fn, TOTAL_FNS, "total fn")

    def served(self) -> dict:
        out: dict[str, Any] = {"fn": self.fn}
        if self.args:
            out["args"] = list(self.args)
        _opt(out, "label", self.label)
        return out


@dataclass(frozen=True)
class Computed:
    """Server-side computed column (02 §3.3): evaluated by the banding step."""

    fn: str  # ratio | difference | share_of_parent
    args: list[str]


def ratio(a: str, b: str) -> Computed:
    return Computed("ratio", [a, b])


def difference(a: str, b: str) -> Computed:
    return Computed("difference", [a, b])


def share_of_parent(a: str) -> Computed:
    return Computed("share_of_parent", [a])


@dataclass(frozen=True)
class Column:
    key: str
    label: str
    type: str
    format: dict[str, Any] | None = None
    align: str | None = None
    width: float | None = None
    data_class: str | None = None
    total: Total | None = None
    computed: Computed | None = None
    visible_when: Expr | None = None
    default_visible: bool | None = None
    hidden: bool = False
    entity: tuple[str, str] | None = None  # (entity, id_column)
    drill: str | None = None
    sortable: bool | None = None
    null_display: str | None = None
    description: str | None = None
    export: dict[str, bool] | None = None

    def __post_init__(self) -> None:
        _check(self.type, COLUMN_TYPES, f"column {self.key}: type")
        if self.data_class is not None:
            _check(self.data_class, DATA_CLASS_ORDER, f"column {self.key}: data_class")


@dataclass(frozen=True)
class GroupLevel:
    key_columns: list[str]
    when: Expr | None = None
    label_columns: dict[str, tuple[str, str]] = field(default_factory=dict)  # server only
    header_template: str | None = None
    subtotal: bool = True
    subtotal_label_template: str | None = None
    sort: list[tuple[str, str]] = field(default_factory=list)
    page_break_allowed: bool = False
    trailer_blocks: list[str] = field(default_factory=list)

    def served(self) -> dict:
        out: dict[str, Any] = {"key_columns": list(self.key_columns)}
        _opt(out, "when", self.when)
        _opt(out, "header_template", self.header_template)
        out["subtotal"] = self.subtotal
        _opt(out, "subtotal_label_template", self.subtotal_label_template)
        if self.sort:
            out["sort"] = [{"column": c, "dir": d} for c, d in self.sort]
        out["page_break_allowed"] = self.page_break_allowed
        out["trailer_blocks"] = list(self.trailer_blocks)
        return out


@dataclass(frozen=True)
class GroupOption:
    value: str
    label: str
    legacy_label: str | None = ...  # type: ignore[assignment]
    levels: list[GroupLevel] = field(default_factory=list)

    def served(self) -> dict:
        return {
            "value": self.value,
            "label": self.label,
            "legacy_label": self.label if self.legacy_label is ... else self.legacy_label,
            "levels": [lv.served() for lv in self.levels],
        }


@dataclass(frozen=True)
class Grouping:
    fixed_outer: list[GroupLevel] = field(default_factory=list)
    options: list[GroupOption] = field(default_factory=list)
    grand_total: str | None = None  # label; None = no grand total
    max_levels: int = 3
    subtotal_position: str = "after"

    def served(self) -> dict:
        return {
            "max_levels": self.max_levels,
            "grand_total": {"enabled": self.grand_total is not None, "label": self.grand_total},
            "subtotal_position": self.subtotal_position,
            "fixed_outer": [lv.served() for lv in self.fixed_outer],
            "options": [o.served() for o in self.options],
        }


@dataclass(frozen=True)
class SortOption:
    value: str
    label: str
    keys: list[tuple[str, str]]
    legacy_label: str | None = ...  # type: ignore[assignment]

    def served(self) -> dict:
        return {
            "value": self.value,
            "label": self.label,
            "legacy_label": self.label if self.legacy_label is ... else self.legacy_label,
            "keys": [{"column": c, "dir": d} for c, d in self.keys],
        }


@dataclass(frozen=True)
class Block:
    key: str
    columns: list[Column]
    title: str | None = None
    shape: str = "table"
    placement: str = "main"
    grouping: Grouping | None = None
    sort_options: list[SortOption] = field(default_factory=list)
    default_sort: list[tuple[str, str]] | str | None = None
    row_id_column: str | None = None
    pivot: dict[str, Any] | None = None
    builder: Callable | None = None  # server only
    totals_builder: Callable | None = None  # server only

    def __post_init__(self) -> None:
        _check(self.shape, SHAPES, f"block {self.key}: shape")
        _check(self.placement, PLACEMENTS, f"block {self.key}: placement")


@dataclass(frozen=True)
class SummaryCard:
    key: str
    label: str
    block: str
    column: str
    format: dict[str, Any] | None = None
    drill: str | None = None


@dataclass(frozen=True)
class ReportFormat:
    value: str
    label: str
    blocks: list[Block]
    legacy_label: str | None = ...  # type: ignore[assignment]
    enabled_when: Expr | None = None
    cost_class: str | None = None
    side_effects: str | None = None
    summary_cards: list[SummaryCard] = field(default_factory=list)
    charts: list[dict[str, Any]] = field(default_factory=list)


# ── outputs and report-level objects ────────────────────────────────────────


@dataclass(frozen=True)
class PdfOutput:
    enabled: bool = True
    layout: str = "banded_table"
    orientation: str = "portrait"
    page_size: str = "letter"
    letterhead: bool = True
    criteria_echo: str = "footer"
    repeat_header: bool = True
    max_rows: int | None = None


@dataclass(frozen=True)
class XlsxOutput:
    enabled: bool = True
    sheet_name: str | None = None
    freeze_header: bool = True
    autofilter: bool = True
    outline_groups: bool = False


@dataclass(frozen=True)
class CsvOutput:
    enabled: bool = True
    include_header_block: bool = False


@dataclass(frozen=True)
class Outputs:
    default_page_size: int = 200
    pdf: PdfOutput = field(default_factory=PdfOutput)
    xlsx: XlsxOutput = field(default_factory=XlsxOutput)
    csv: CsvOutput = field(default_factory=CsvOutput)
    export_shapes: list[str] = field(
        default_factory=lambda: ["current_view", "full", "summary_only"]
    )

    def enabled_formats(self) -> list[str]:
        return [
            f for f, o in (("pdf", self.pdf), ("xlsx", self.xlsx), ("csv", self.csv)) if o.enabled
        ]

    def served(self) -> dict:
        def strip(d: dict) -> dict:
            return {k: v for k, v in d.items() if v is not None}

        return {
            "screen": {"default_page_size": self.default_page_size},
            "pdf": strip(self.pdf.__dict__.copy()),
            "xlsx": strip(self.xlsx.__dict__.copy()),
            "csv": strip(self.csv.__dict__.copy()),
            "export_shapes": list(self.export_shapes),
        }


@dataclass(frozen=True)
class Limits:
    max_rows_inline: int = 5_000
    max_rows: int = 200_000
    max_rows_export: int | None = None  # None -> max_rows
    max_date_span_days: int | None = None
    max_pivot_columns: int | None = None

    def served(self) -> dict:
        out = {
            "max_rows_inline": self.max_rows_inline,
            "max_rows": self.max_rows,
            "max_rows_export": self.max_rows_export or self.max_rows,
        }
        _opt(out, "max_date_span_days", self.max_date_span_days)
        _opt(out, "max_pivot_columns", self.max_pivot_columns)
        return out


@dataclass(frozen=True)
class Scope:
    office_mode: str = "required"
    office_attribution: str | None = None
    provider_attribution: str | None = None
    provider_restriction: str = "none"

    def __post_init__(self) -> None:
        _check(self.office_mode, OFFICE_MODES, "scope.office_mode")


@dataclass(frozen=True)
class LegacyRef:
    folder: str
    report_id: str


@dataclass(frozen=True)
class PageBreakOption:
    value: str
    label: str
    level: str
    legacy_label: str | None = ...  # type: ignore[assignment]


@dataclass(frozen=True)
class DrillTarget:
    key: str
    label: str
    kind: str
    report_key: str | None = None
    param_map: dict[str, dict[str, Any]] = field(default_factory=dict)
    record: tuple[str, str, str] | None = None  # (entity, id_column, route_key)
    right_code: str | None = None


@dataclass(frozen=True)
class Availability:
    code: str
    message: str
    applies_to: Expr | None = None


@dataclass(frozen=True)
class ReportDefinition:
    report_key: str
    definition_version: int
    category: str
    title: str
    right_code: str
    parameters: list[Param]
    report_formats: list[ReportFormat]
    subcategory: str | None = None
    kind: str = "standard"
    title_templates: list[tuple[Expr, str]] = field(default_factory=list)
    legacy_names: list[str] = field(default_factory=list)
    legacy: LegacyRef | None = None
    legacy_unmapped: list[dict[str, str]] = field(default_factory=list)
    legacy_actions: list[dict[str, str]] = field(default_factory=list)
    description: str = ""
    keywords: list[str] = field(default_factory=list)
    icon_key: str | None = None
    action_right_codes: dict[str, str] = field(default_factory=dict)
    cost_class: str = "interactive"
    escalate_when: list[tuple[str, int]] = field(default_factory=list)  # server only
    side_effects: str = "none"
    paging_mode: str = "snapshot"
    datasets: list[str] = field(default_factory=list)
    freshness: str = "live"
    scope: Scope = field(default_factory=Scope)
    date_basis: str | None = None
    week_start: str = "iso"  # iso | payroll (04 §7.4)
    outputs: Outputs = field(default_factory=Outputs)
    page_break_options: list[PageBreakOption] = field(default_factory=list)
    drill_targets: list[DrillTarget] = field(default_factory=list)
    row_actions: list[dict[str, Any]] = field(default_factory=list)
    bulk_actions: list[dict[str, Any]] = field(default_factory=list)
    limits: Limits = field(default_factory=Limits)
    schedulable: bool = True
    availability: list[Availability] = field(default_factory=list)
    reconciles_with: list[tuple[str, str, str]] = field(default_factory=list)  # server only
    cacheable: bool = False  # server only
    phase: str = "P0"
    status: str = "active"
    #: 10 §3.1 step 17: parity phase later than the current release -> the lint checks
    #: control mapping and defaults only from that phase on.
    interim: bool = False

    def __post_init__(self) -> None:
        _check(self.kind, KINDS, "kind")
        _check(self.cost_class, COST_CLASSES, "cost_class")
        _check(self.status, STATUSES, "status")
        _check(self.phase, PHASES, "phase")
        _check(self.week_start, ("iso", "payroll"), "week_start")
        if self.definition_version < 1:
            raise DefinitionError("definition_version must be >= 1")

    def param(self, key: str) -> Param | None:
        return next((p for p in self.parameters if p.key == key), None)


# ── serialisation ───────────────────────────────────────────────────────────


def _opt(out: dict, key: str, value: Any) -> None:
    if value is not None and value != [] and value != {}:
        out[key] = value


def _legacy_label(obj: Any) -> str | None:
    return obj.label if obj.legacy_label is ... else obj.legacy_label


def _class_rank(cls: str | None) -> int:
    return DATA_CLASS_ORDER.index(cls) if cls in DATA_CLASS_ORDER else -1


def derived_class(col: Column, by_key: dict[str, Column]) -> str | None:
    """A computed column takes the most restrictive class of its inputs (02 §3.3)."""
    if col.computed is None:
        return col.data_class
    classes = [derived_class(by_key[a], by_key) for a in col.computed.args if a in by_key]
    classes = [c for c in classes if c]
    if not classes:
        return col.data_class
    return max(classes, key=_class_rank)


def serialize_param(p: Param, value_keys: list[str]) -> dict:
    out: dict[str, Any] = {
        "key": p.key,
        "type": p.type,
        "value_keys": value_keys,
        "label": p.label,
        "section": p.section,
        "order": p.order,
        "role": p.role,
        "required": bool(p.required) if p.required is not None else p.type == "enum",
        "default": p.default,
    }
    _opt(out, "default_differs_reason", p.default_differs_reason)
    _opt(out, "help_text", p.help_text)
    if p.options:
        out["options"] = [o.served() for o in p.options]
    _opt(out, "options_source", p.options_source)
    _opt(out, "depends_on", list(p.depends_on))
    _opt(out, "required_when", p.required_when)
    _opt(out, "enabled_when", p.enabled_when)
    _opt(out, "visible_when", p.visible_when)
    if p.disabled_value is not ...:
        out["disabled_value"] = p.disabled_value
    if p.forced_when:
        out["forced_when"] = [{"when": w, "value": v} for w, v in p.forced_when]
    _opt(out, "validation", dict(p.validation))
    if p.accepts_all:
        out["accepts_all"] = True
    if p.accepts_none:
        out["accepts_none"] = True
    _opt(out, "data_class", p.data_class)
    out["legacy_control_ids"] = list(p.legacy_control_ids)
    _opt(out, "legacy_option_map", dict(p.legacy_option_map))
    _opt(out, "legacy_note", p.legacy_note)
    return out


def serialize_column(c: Column, by_key: dict[str, Column]) -> dict:
    out: dict[str, Any] = {"key": c.key, "label": c.label, "type": c.type}
    _opt(out, "format", c.format)
    _opt(out, "align", c.align)
    _opt(out, "width", c.width)
    if c.hidden:
        out["hidden"] = True
    out["data_class"] = derived_class(c, by_key)
    if c.total is not None:
        out["total"] = c.total.served()
    elif c.computed is not None:
        out["total"] = {"fn": c.computed.fn, "args": list(c.computed.args)}
    _opt(out, "visible_when", c.visible_when)
    if c.default_visible is not None:
        out["default_visible"] = c.default_visible
    if c.entity is not None:
        out["entity"] = {"entity": c.entity[0], "id_column": c.entity[1]}
    _opt(out, "drill", c.drill)
    if c.sortable is not None:
        out["sortable"] = c.sortable
    _opt(out, "null_display", c.null_display)
    _opt(out, "description", c.description)
    _opt(out, "export", c.export)
    return out


def serialize_block(b: Block) -> dict:
    by_key = {c.key: c for c in b.columns}
    out: dict[str, Any] = {"key": b.key}
    _opt(out, "title", b.title)
    out["shape"] = b.shape
    out["placement"] = b.placement
    out["columns"] = [serialize_column(c, by_key) for c in b.columns]
    if b.grouping is not None:
        out["grouping"] = b.grouping.served()
    if b.sort_options:
        out["sort_options"] = [s.served() for s in b.sort_options]
    if isinstance(b.default_sort, str):
        out["default_sort"] = b.default_sort
    elif b.default_sort:
        out["default_sort"] = [{"column": c, "dir": d} for c, d in b.default_sort]
    _opt(out, "row_id_column", b.row_id_column)
    _opt(out, "pivot", b.pivot)
    return out


def serialize_format(f: ReportFormat) -> dict:
    out: dict[str, Any] = {"value": f.value, "label": f.label, "legacy_label": _legacy_label(f)}
    _opt(out, "enabled_when", f.enabled_when)
    _opt(out, "cost_class", f.cost_class)
    _opt(out, "side_effects", f.side_effects)
    out["blocks"] = [serialize_block(b) for b in f.blocks]
    out["summary_cards"] = [
        {k: v for k, v in card.__dict__.items() if v is not None} for card in f.summary_cards
    ]
    out["charts"] = list(f.charts)
    return out


def serialize(defn: ReportDefinition, value_keys_of: Callable[[Param], list[str]]) -> dict:
    """The served JSON of a definition, without ``definition_hash`` and ``access``."""
    out: dict[str, Any] = {
        "report_key": defn.report_key,
        "definition_version": defn.definition_version,
        "category": defn.category,
        "subcategory": defn.subcategory,
        "kind": defn.kind,
        "status": defn.status,
        "phase": defn.phase,
        "interim": defn.interim,
        "title": defn.title,
        "title_templates": [{"when": w, "title": t} for w, t in defn.title_templates],
        "legacy_names": list(defn.legacy_names),
        "legacy": (
            {"folder": defn.legacy.folder, "report_id": defn.legacy.report_id}
            if defn.legacy
            else None
        ),
        "legacy_unmapped": list(defn.legacy_unmapped),
        "legacy_actions": list(defn.legacy_actions),
        "description": defn.description,
        "keywords": list(defn.keywords),
        "icon_key": defn.icon_key,
        "right_code": defn.right_code,
        "action_right_codes": dict(defn.action_right_codes),
        "cost_class": defn.cost_class,
        "side_effects": defn.side_effects,
        "paging_mode": defn.paging_mode,
        "datasets": list(defn.datasets),
        "freshness": defn.freshness,
        "scope": dict(defn.scope.__dict__),
        "date_basis": defn.date_basis,
        "week_start": defn.week_start,
        "schedulable": defn.schedulable,
        "limits": defn.limits.served(),
        "parameters": [serialize_param(p, value_keys_of(p)) for p in defn.parameters],
        "report_formats": [serialize_format(f) for f in defn.report_formats],
        "outputs": defn.outputs.served(),
        "page_break_options": [
            {"value": o.value, "label": o.label, "legacy_label": _legacy_label(o), "level": o.level}
            for o in defn.page_break_options
        ],
        "drill_targets": [_serialize_drill(d, defn.report_key) for d in defn.drill_targets],
        "row_actions": list(defn.row_actions),
        "bulk_actions": list(defn.bulk_actions),
        "availability": [
            {k: v for k, v in a.__dict__.items() if v is not None} for a in defn.availability
        ],
    }
    return out


def _serialize_drill(d: DrillTarget, own_key: str) -> dict:
    out: dict[str, Any] = {"key": d.key, "label": d.label, "kind": d.kind}
    if d.kind == "rows":
        out["report_key"] = d.report_key or own_key
    else:
        _opt(out, "report_key", d.report_key)
    _opt(out, "param_map", d.param_map)
    if d.record is not None:
        out["record"] = {"entity": d.record[0], "id_column": d.record[1], "route_key": d.record[2]}
    _opt(out, "right_code", d.right_code)
    return out


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def definition_hash(served: dict) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(served).encode("utf-8")).hexdigest()
