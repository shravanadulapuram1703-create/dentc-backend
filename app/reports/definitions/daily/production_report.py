"""``daily.production_report`` - walking-skeleton cut (10 §3.1; worked example 02 §3.11).

Thin part (S3): format ``summary``, production by **code** only, parameters
office scope + date range (with presets) + one enum. The legacy screen's other
controls (print format, group by, page break, codes, providers, sort, UCR, Z-codes,
compare fee schedule) and the detail format arrive with the full definition in P1
(parity phase), which is why this definition is ``interim``: the parity lint
checks control mapping and defaults only from P1 on (10 §3.1 step 17).

The builder is S4 (ENG-09/10/11); until then the definition validates but does
not run. Right code and data classes are provisional (08 owns them).
"""

from __future__ import annotations

from app.reports.definitions.schema import (
    Block,
    Column,
    Grouping,
    GroupLevel,
    LegacyRef,
    Limits,
    Option,
    Outputs,
    Param,
    PdfOutput,
    ReportDefinition,
    ReportFormat,
    Scope,
    SummaryCard,
    Total,
    XlsxOutput,
    ratio,
    share_of_parent,
)
from app.reports.params.expr import ctx_is, eq
from app.reports.registry import register

L = "daily_reports.r03"  # legacy/index/daily_reports.controls.json
MONEY = {"decimals": 2, "symbol": False, "negative": "minus"}
AGG, FIN, COMP = "aggregate", "financial_practice", "provider_comp"  # provisional (08)

PARAMS = [
    Param(
        "office_scope",
        "office_scope",
        "Office / Office Group",
        section="OFFICE/GROUP",
        order=30,
        default={"token": "working_office"},
        required=True,
        legacy_option_map={"Office": "office_ids", "Office Group": "office_group_id"},
        legacy_control_ids=[f"{L}.s03.c01", f"{L}.s03.c02"],
    ),
    Param(
        "date_range",
        "date_range",
        "Date range",
        section="DATE RANGE",
        order=40,
        default={"date_preset": "today"},
        required=True,
        validation={"max_span_days": 366},
        legacy_control_ids=[f"{L}.s04.c01", f"{L}.s04.c02"],
    ),
    Param(
        "production_by",
        "enum",
        "Production by",
        section="PRODUCTION BY",
        order=50,
        default="code",
        options=[Option("code", "Code")],
        legacy_note=(
            "Skeleton: only Code; Provider, Category and Carrier arrive with the P1 definition"
        ),
        legacy_control_ids=[f"{L}.s05.c01"],
    ),
]

KEYS = [
    Column("office_id", "Office", "id", hidden=True, data_class=AGG),
]
ROW_DIMENSIONS = [
    Column(
        "procedure_code", "Code", "text", data_class=AGG, visible_when=eq("production_by", "code")
    ),
    Column(
        "description",
        "Description",
        "text",
        width=3,
        data_class=AGG,
        visible_when=eq("production_by", "code"),
    ),
]
MEASURES = [
    Column("perf_count", "#Perf", "integer", data_class=AGG, total=Total("sum")),
    Column("charges", "Charges $", "money", format=MONEY, data_class=FIN, total=Total("sum")),
    Column("avg_charge", "Avg $", "money", format=MONEY, computed=ratio("charges", "perf_count")),
    Column("total_duration", "Total Dur. (Units)", "integer", data_class=AGG, total=Total("sum")),
    Column(
        "avg_duration",
        "Avg. Dur. (Units)",
        "decimal",
        format={"decimals": 1},
        computed=ratio("total_duration", "perf_count"),
    ),
    Column(
        "eff_rate",
        "Eff. Rate $",
        "money",
        format=MONEY,
        computed=ratio("charges", "total_duration"),
    ),
    Column(
        "pct_of_group",
        "Per %",
        "percent",
        format={"decimals": 1},
        computed=share_of_parent("charges"),
    ),
]

OFFICE_LEVEL = GroupLevel(
    ["office_id"],
    when=ctx_is("multi_office"),
    label_columns={"office_name": ("rpt_office_dim", "office_name")},
    header_template="Office : {office_name}",
    subtotal_label_template="Total for, {office_name} [ {office_id} ] :",
    page_break_allowed=True,
)


@register
def production_report() -> ReportDefinition:
    return ReportDefinition(
        report_key="daily.production_report",
        definition_version=1,
        category="daily",
        kind="standard",
        title="Production Report",
        title_templates=[(eq("production_by", "code"), "Production by Codes")],
        legacy_names=[
            "Production Report",
            "Production by Provider Detail",
            "Production by Provider Summary",
            "Production by Codes",
            "Production by Codes - Provider",
            "Production by Category",
        ],
        legacy=LegacyRef("daily_reports", L),
        legacy_actions=[
            {"legacy_action": "CLEAR CRITERIA", "maps_to": "frontend"},
            {"legacy_action": "PRINT / PREVIEW", "maps_to": "print"},
            {"legacy_action": "ADD TO MY FAVORITES", "maps_to": "saved_view"},
        ],
        description="Completed procedures posted in the period (adjustments block arrives in P1).",
        keywords=["production", "charges", "codes", "provider"],
        icon_key="bar_chart",
        right_code="reports_daily_reports_screen_view_only",
        cost_class="interactive",
        escalate_when=[("date_span_days_gt", 92), ("office_count_gt", 5)],
        datasets=["rpt_charges"],
        scope=Scope(
            office_mode="required",
            office_attribution="service_office",
            provider_attribution="treating",
            provider_restriction="none",
        ),
        date_basis="transaction_date",
        parameters=PARAMS,
        report_formats=[
            ReportFormat(
                "summary",
                "Summary",
                blocks=[
                    Block(
                        "main",
                        shape="table",
                        placement="main",
                        columns=KEYS + ROW_DIMENSIONS + MEASURES,
                        grouping=Grouping(fixed_outer=[OFFICE_LEVEL], grand_total="Grand Total :"),
                        default_sort=[("charges", "desc")],
                    ),
                ],
                summary_cards=[
                    SummaryCard("total_charges", "Total production", "main", "charges"),
                    SummaryCard("perf_count", "Procedures", "main", "perf_count"),
                ],
            ),
        ],
        outputs=Outputs(
            pdf=PdfOutput(
                layout="banded_table",
                orientation="landscape",
                letterhead=True,
                criteria_echo="footer",
                repeat_header=True,
                max_rows=10_000,
            ),
            xlsx=XlsxOutput(
                sheet_name="Production", freeze_header=True, autofilter=True, outline_groups=True
            ),
        ),
        limits=Limits(max_rows_inline=5_000, max_rows=200_000, max_date_span_days=366),
        phase="P1",
        status="active",
        interim=True,
    )
