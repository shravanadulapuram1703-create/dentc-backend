"""Write the report-definition contract fixtures for the frontend (ENG-19).

    python -m scripts.export_report_fixtures

One file per registered definition under ``tests/reports/fixtures/definitions/``:
the served JSON (``GET /reports/definitions/{report_key}``) with the ``access``
object of a full-access caller. The frontend copies them (UX-13 fixture sync);
``tests/reports/unit/test_definition_schema.py`` fails when a fixture is stale.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.reports import registry

OUT = Path(__file__).resolve().parents[1] / "tests" / "reports" / "fixtures" / "definitions"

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


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for defn in registry.all_definitions():
        body, _ = registry.served(defn)
        path = OUT / f"{defn.report_key}.json"
        path.write_text(
            json.dumps({**body, "access": FULL_ACCESS}, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(f"wrote {path.relative_to(OUT.parents[3])}")


if __name__ == "__main__":
    main()
