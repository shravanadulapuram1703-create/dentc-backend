"""Read / request models of the report engine API (02 §13).

``ReportDefinitionRead`` mirrors the served JSON of 02 §3 (ENG-03) with
``extra="forbid"`` at every level, so the serialiser and the OpenAPI schema (and
therefore the Orval client) cannot drift apart silently. Expressions are JSON
(``bool`` or a nested list) and are typed ``Any``.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ── access ──────────────────────────────────────────────────────────────────


class ReportAccess(_Strict):
    can_run: bool
    can_print: bool
    can_export: bool
    export_formats: list[Literal["pdf", "xlsx", "csv"]] = Field(default_factory=list)
    can_schedule: bool
    can_share: bool
    can_commit: bool
    hidden_data_classes: list[str] = Field(default_factory=list)
    hidden_parameters: list[str] = Field(default_factory=list)


# ── catalog ─────────────────────────────────────────────────────────────────


class ReportCatalogEntry(_Strict):
    report_key: str = Field(..., examples=["daily.production_report"])
    title: str
    category: str = Field(..., examples=["daily"])
    subcategory: str | None = None
    phase: str = Field(..., examples=["P1"])
    status: str = "active"
    description: str = ""
    legacy_names: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    icon_key: str | None = None
    cost_class: str = "interactive"
    output_formats: list[str] = Field(default_factory=list)
    access: ReportAccess


class ReportCatalog(_Strict):
    """Reports the caller may see, grouped client-side by ``category``."""

    categories: list[str] = Field(default_factory=list)
    reports: list[ReportCatalogEntry] = Field(default_factory=list)


# ── definition ──────────────────────────────────────────────────────────────


class ReportOptionRead(_Strict):
    value: str
    label: str
    legacy_label: str | None = None
    enabled_when: Any = None
    visible_when: Any = None
    description: str | None = None


class ReportForcedValue(_Strict):
    when: Any
    value: Any


class ReportParameterRead(_Strict):
    key: str
    type: str
    value_keys: list[str]
    label: str
    section: str
    order: int
    role: Literal["query", "layout", "output"]
    required: bool
    default: Any = None
    default_differs_reason: str | None = None
    help_text: str | None = None
    options: list[ReportOptionRead] | None = None
    options_source: str | None = None
    depends_on: list[str] | None = None
    required_when: Any = None
    enabled_when: Any = None
    visible_when: Any = None
    disabled_value: Any = None
    forced_when: list[ReportForcedValue] | None = None
    validation: dict[str, Any] | None = None
    accepts_all: bool | None = None
    accepts_none: bool | None = None
    data_class: str | None = None
    legacy_control_ids: list[str] = Field(default_factory=list)
    legacy_option_map: dict[str, str] | None = None
    legacy_note: str | None = None


class ReportTotalRead(_Strict):
    fn: str
    args: list[str] | None = None
    label: str | None = None


class ReportColumnEntity(_Strict):
    entity: str
    id_column: str


ColumnType = Literal[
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
]


class ReportColumnRead(_Strict):
    key: str
    label: str
    type: ColumnType
    format: dict[str, Any] | None = None
    align: str | None = None
    width: float | None = None
    hidden: bool | None = None
    data_class: str | None
    total: ReportTotalRead | None = None
    visible_when: Any = None
    default_visible: bool | None = None
    entity: ReportColumnEntity | None = None
    drill: str | None = None
    sortable: bool | None = None
    null_display: str | None = None
    description: str | None = None
    export: dict[str, bool] | None = None


class ReportSortKey(_Strict):
    column: str
    dir: Literal["asc", "desc"]


class ReportGroupLevelRead(_Strict):
    key_columns: list[str]
    when: Any = None
    header_template: str | None = None
    subtotal: bool
    subtotal_label_template: str | None = None
    sort: list[ReportSortKey] | None = None
    page_break_allowed: bool
    trailer_blocks: list[str]


class ReportGroupOptionRead(_Strict):
    value: str
    label: str
    legacy_label: str | None = None
    levels: list[ReportGroupLevelRead]


class ReportGrandTotal(_Strict):
    enabled: bool
    label: str | None = None


class ReportGroupingRead(_Strict):
    max_levels: int
    grand_total: ReportGrandTotal
    subtotal_position: Literal["after", "before"]
    fixed_outer: list[ReportGroupLevelRead]
    options: list[ReportGroupOptionRead]


class ReportSortOptionRead(_Strict):
    value: str
    label: str
    legacy_label: str | None = None
    keys: list[ReportSortKey]


class ReportBlockRead(_Strict):
    key: str
    title: str | None = None
    shape: Literal["table", "matrix", "key_value"]
    placement: Literal["main", "report_start", "report_end", "after_group"]
    columns: list[ReportColumnRead]
    grouping: ReportGroupingRead | None = None
    sort_options: list[ReportSortOptionRead] | None = None
    default_sort: list[ReportSortKey] | str | None = None
    row_id_column: str | None = None
    pivot: dict[str, Any] | None = None


class ReportSummaryCardRead(_Strict):
    key: str
    label: str
    block: str
    column: str
    format: dict[str, Any] | None = None
    drill: str | None = None


class ReportFormatRead(_Strict):
    value: str
    label: str
    legacy_label: str | None = None
    enabled_when: Any = None
    cost_class: str | None = None
    side_effects: str | None = None
    blocks: list[ReportBlockRead]
    summary_cards: list[ReportSummaryCardRead]
    charts: list[dict[str, Any]]


class ReportLegacyRef(_Strict):
    folder: str
    report_id: str


class ReportTitleTemplate(_Strict):
    when: Any
    title: str


class ReportScopeRead(_Strict):
    office_mode: Literal["required", "optional", "none"]
    office_attribution: str | None = None
    provider_attribution: str | None = None
    provider_restriction: str


class ReportLimitsRead(_Strict):
    max_rows_inline: int
    max_rows: int
    max_rows_export: int
    max_date_span_days: int | None = None
    max_pivot_columns: int | None = None


class ReportScreenOutput(_Strict):
    default_page_size: int


class ReportPdfOutput(_Strict):
    enabled: bool
    layout: str
    orientation: Literal["portrait", "landscape", "auto"]
    page_size: str
    letterhead: bool
    criteria_echo: Literal["footer", "header", "none"]
    repeat_header: bool
    max_rows: int | None = None


class ReportXlsxOutput(_Strict):
    enabled: bool
    sheet_name: str | None = None
    freeze_header: bool
    autofilter: bool
    outline_groups: bool


class ReportCsvOutput(_Strict):
    enabled: bool
    include_header_block: bool


class ReportOutputsRead(_Strict):
    screen: ReportScreenOutput
    pdf: ReportPdfOutput
    xlsx: ReportXlsxOutput
    csv: ReportCsvOutput
    export_shapes: list[str]


class ReportPageBreakOption(_Strict):
    value: str
    label: str
    legacy_label: str | None = None
    level: str


class ReportDrillRecord(_Strict):
    entity: str
    id_column: str
    route_key: str


class ReportDrillTargetRead(_Strict):
    key: str
    label: str
    kind: Literal["report", "rows", "record"]
    report_key: str | None = None
    param_map: dict[str, dict[str, Any]] | None = None
    record: ReportDrillRecord | None = None
    right_code: str | None = None


class ReportAvailabilityRead(_Strict):
    code: str
    message: str
    applies_to: Any = None


class ReportDefinitionRead(_Strict):
    report_key: str = Field(..., examples=["daily.production_report"])
    definition_version: int
    definition_hash: str
    category: str
    subcategory: str | None = None
    kind: Literal["standard", "worklist", "custom"]
    status: Literal["active", "beta", "hidden", "deprecated"]
    phase: str
    interim: bool
    title: str
    title_templates: list[ReportTitleTemplate]
    legacy_names: list[str]
    legacy: ReportLegacyRef | None = None
    legacy_unmapped: list[dict[str, Any]]
    legacy_actions: list[dict[str, Any]]
    description: str
    keywords: list[str]
    icon_key: str | None = None
    right_code: str
    action_right_codes: dict[str, str]
    access: ReportAccess
    cost_class: Literal["instant", "interactive", "background"]
    side_effects: Literal["none", "writes"]
    paging_mode: Literal["snapshot", "live"]
    datasets: list[str]
    freshness: str
    scope: ReportScopeRead
    date_basis: str | None = None
    week_start: Literal["iso", "payroll"]
    schedulable: bool
    limits: ReportLimitsRead
    parameters: list[ReportParameterRead]
    report_formats: list[ReportFormatRead]
    outputs: ReportOutputsRead
    page_break_options: list[ReportPageBreakOption]
    drill_targets: list[ReportDrillTargetRead]
    row_actions: list[dict[str, Any]]
    bulk_actions: list[dict[str, Any]]
    availability: list[ReportAvailabilityRead]


# ── validate ────────────────────────────────────────────────────────────────


class ReportValidateRequest(_Strict):
    params: dict[str, Any] = Field(
        default_factory=dict, examples=[{"date_preset": "month_to_date"}]
    )
    working_office_id: int | None = Field(None, examples=[108])
    #: 04 §2.3: the patient the report is started from (patient-context tokens, FLT-16).
    context: dict[str, Any] | None = None


class ReportParamIssue(_Strict):
    param: str | None = None
    value_key: str
    code: str
    reason: str | None = None
    message: str


class ReportWarning(_Strict):
    code: str
    param: str | None = None
    message: str | None = None


class ReportCriteriaEcho(_Strict):
    param: str
    label: str
    value: Any = None
    text: str


class ReportValidateResponse(_Strict):
    """``errors[]`` empty = the parameters are valid and ``params`` is resolved."""

    valid: bool
    params: dict[str, Any]
    disabled: list[str]
    errors: list[ReportParamIssue]
    warnings: list[ReportWarning]
    ctx: dict[str, Any]
    cost_class: Literal["instant", "interactive", "background"]
    title: str
    criteria_echo: list[ReportCriteriaEcho]
    reference_time_zone: str | None = None
    reference_date: date | None = None
