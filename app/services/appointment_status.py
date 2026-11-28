"""Canonical appointment status spelling (SMS-AUTO-6).

``appointments.status`` was stored exactly as each writer typed it: the SMS
webhook wrote ``"Confirmed"``, the scheduler's ``PATCH /appointments/{id}/status``
stored whatever the client sent (``"confirmed"``), the model default is
``"Scheduled"`` while other paths wrote ``"scheduled"`` — so a report or list
filtering on ``status = 'Confirmed'`` silently missed part of the data.

The canonical form is the legacy Denticon "Set Status" vocabulary the
scheduler renders (``dentc-frontend/src/components/scheduler/statusMeta.ts``):
Title Case, spaces. Every write path folds a recognised spelling onto it —
case, ``_``/``-``/space separators and the US/UK ``canceled`` spelling. An
unrecognised status is **stored as written** (the PROV-3 call: a 422 on save is
a worse failure than an unfamiliar string, and practices add custom statuses).
"""

from __future__ import annotations

import re

#: The scheduler's status vocabulary, in quick-status-bar order.
CANONICAL_STATUSES: tuple[str, ...] = (
    "Scheduled", "Confirmed", "Unconfirmed", "Left Message",
    "In Reception", "Available", "In Operatory", "Checked Out",
    "Missed", "Cancelled",
)

_ALIASES = {"canceled": "Cancelled"}


def _key(value: str) -> str:
    return re.sub(r"[\s_\-]+", " ", value.strip().lower())


_BY_KEY: dict[str, str] = {_key(s): s for s in CANONICAL_STATUSES}
_BY_KEY.update(_ALIASES)


def canonical_status(value: str | None) -> str | None:
    """Fold a status onto its canonical spelling; unknown → trimmed as written."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return text
    return _BY_KEY.get(_key(text), text)


def status_key(value: str | None) -> str:
    """Comparison key (lower case, single spaces) — for case-blind filters."""
    return _key(value or "")


def canonical_updates(distinct_values: list[str | None]) -> dict[str, str]:
    """``{stored: canonical}`` for every stored spelling that is not canonical
    (used by the migration and ``scripts/normalize_appointment_statuses.py``)."""
    out: dict[str, str] = {}
    for v in distinct_values:
        if v is None:
            continue
        c = canonical_status(v)
        if c != v:
            out[v] = c
    return out
