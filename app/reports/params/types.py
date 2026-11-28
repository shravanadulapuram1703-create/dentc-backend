"""Parameter type handlers (FLT-01; 04 §2.1).

Walking-skeleton subset: ``enum``, ``office_scope``, ``date_range``. Each handler
knows its value keys, fills a missing value from the definition default, parses
and normalises the request value, and gives the canonical form used for hashing.
Context-dependent resolution (office set, date tokens) is done by the pipeline,
which owns the caller and the reference time zone.

The other 14 types of 04 §2.1 register here as their reports need them; a
definition naming an unregistered type fails at registry load.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from app.reports.definitions.schema import Param
from app.reports.params import dates

OFFICE_KEYS = ("office_ids", "office_group_id", "office_group_ids", "all_offices")
OFFICE_TOKENS = ("working_office", "my_offices")


@dataclass
class ParamError(Exception):
    """One field-level problem (shape of 04 §10.5 ``details.errors[]``)."""

    code: str
    reason: str | None
    value_key: str
    message: str
    param: str | None = None

    def as_dict(self) -> dict:
        out = {
            "param": self.param,
            "value_key": self.value_key,
            "code": self.code,
            "message": self.message,
        }
        if self.reason:
            out["reason"] = self.reason
        return out


def _invalid(p: Param, vk: str, reason: str, message: str) -> ParamError:
    return ParamError("invalid_parameter", reason, vk, message, p.key)


class TypeHandler:
    name: str = ""

    def value_keys(self, p: Param) -> list[str]:
        return list(p.value_keys) if p.value_keys else [p.key]

    def fill_defaults(self, p: Param, raw: dict[str, Any]) -> dict[str, Any]:
        """Values of this parameter after filling missing keys (04 §13.2 action 2)."""
        key = self.value_keys(p)[0]
        return {key: raw[key] if key in raw else p.default}

    def parse(self, p: Param, values: dict[str, Any]) -> dict[str, Any]:
        return values

    def default_values(self, p: Param) -> dict[str, Any]:
        """The values the parameter takes when disabled / hidden."""
        return {self.value_keys(p)[0]: p.effective_disabled_value}

    def forced_values(self, p: Param, value: Any) -> dict[str, Any]:
        return {self.value_keys(p)[0]: value}

    def is_missing(self, p: Param, values: dict[str, Any]) -> bool:
        v = values.get(self.value_keys(p)[0])
        return v is None or v == "" or v == []


class EnumHandler(TypeHandler):
    name = "enum"

    def parse(self, p: Param, values: dict[str, Any]) -> dict[str, Any]:
        vk = self.value_keys(p)[0]
        v = values.get(vk)
        if v is None:
            return values
        allowed = [o.value for o in p.options]
        if not isinstance(v, str) or v not in allowed:
            raise _invalid(p, vk, "invalid_option", f"{v} is not a valid choice for {p.label}.")
        return values


class OfficeScopeHandler(TypeHandler):
    """``office_scope`` (04 §6.1): exactly one of four value keys carries the scope.

    Parsed forms: ``office_ids`` = ``list[int]`` | ``"all"`` | ``{"token": t}``;
    ``office_group_id`` = ``int`` | ``"all"``; ``office_group_ids`` = ``list[int]``;
    ``all_offices`` = ``True``. Resolution against the caller is ``app.reports.scope``.
    """

    name = "office_scope"

    def value_keys(self, p: Param) -> list[str]:
        return list(p.value_keys) if p.value_keys else list(OFFICE_KEYS)

    @staticmethod
    def _default_as_keys(default: Any) -> dict[str, Any]:
        if isinstance(default, dict) and "token" in default:
            return {"office_ids": default}
        if isinstance(default, dict):
            return dict(default)
        if default is None:
            return {}
        return {"office_ids": default}

    def fill_defaults(self, p: Param, raw: dict[str, Any]) -> dict[str, Any]:
        present = {k: raw[k] for k in self.value_keys(p) if k in raw}
        if len(present) > 1:
            raise _invalid(
                p,
                sorted(present)[0],
                "conflicting_office_keys",
                "Choose offices or an office group, not both.",
            )
        if present:
            return present
        return self._default_as_keys(p.default)

    def default_values(self, p: Param) -> dict[str, Any]:
        return self._default_as_keys(p.effective_disabled_value)

    def forced_values(self, p: Param, value: Any) -> dict[str, Any]:
        return self._default_as_keys(value)

    def is_missing(self, p: Param, values: dict[str, Any]) -> bool:
        return not values

    def parse(self, p: Param, values: dict[str, Any]) -> dict[str, Any]:
        allowed_modes = p.validation.get("allowed_modes")
        out: dict[str, Any] = {}
        for vk, v in values.items():
            if vk == "office_ids":
                if allowed_modes and "office" not in allowed_modes:
                    raise _invalid(
                        p, vk, "mode_not_allowed", f"{p.label}: office mode is not allowed."
                    )
                out[vk] = self._parse_office_ids(p, v)
            elif vk == "office_group_id":
                if allowed_modes and "office_group" not in allowed_modes:
                    raise _invalid(
                        p, vk, "mode_not_allowed", f"{p.label}: office group mode is not allowed."
                    )
                if v != "all" and not _is_int(v):
                    raise _invalid(p, vk, "invalid_option", f"{v} is not a valid office group.")
                out[vk] = v if v == "all" else int(v)
            elif vk == "office_group_ids":
                if allowed_modes and "office_group" not in allowed_modes:
                    raise _invalid(
                        p, vk, "mode_not_allowed", f"{p.label}: office group mode is not allowed."
                    )
                if not isinstance(v, list) or not v or not all(_is_int(x) for x in v):
                    raise _invalid(
                        p, vk, "invalid_option", f"{p.label}: a list of office groups is required."
                    )
                out[vk] = sorted({int(x) for x in v})
            elif vk == "all_offices":
                if v is not True:
                    raise _invalid(p, vk, "invalid_option", "all_offices must be true when sent.")
                out[vk] = True
        return out

    @staticmethod
    def _parse_office_ids(p: Param, v: Any) -> Any:
        if v == "all":
            return "all"
        if isinstance(v, str) and v.startswith("@") and v[1:] in OFFICE_TOKENS:
            return {"token": v[1:]}
        if isinstance(v, dict):
            if set(v) == {"token"} and v["token"] in OFFICE_TOKENS:
                return {"token": v["token"]}
            raise _invalid(p, "office_ids", "invalid_option", f"Unknown office token {v!r}.")
        if isinstance(v, list) and v and all(_is_int(x) for x in v):
            return sorted({int(x) for x in v})
        raise _invalid(p, "office_ids", "invalid_option", f"{p.label}: choose one or more offices.")


class DateRangeHandler(TypeHandler):
    """``date_range`` (04 §7.1): ``K_preset`` names a preset, or ``custom`` with
    ISO dates / relative tokens in ``K_from`` / ``K_to``. Parsed: preset str and
    ``date | token str`` on each side (tokens resolve in the pipeline)."""

    name = "date_range"

    def value_keys(self, p: Param) -> list[str]:
        if p.value_keys:
            return list(p.value_keys)
        prefix = "date" if p.key == "date_range" else p.key
        return [f"{prefix}_from", f"{prefix}_to", f"{prefix}_preset"]

    def _keys(self, p: Param) -> tuple[str, str, str]:
        f, t, pr = self.value_keys(p)
        return f, t, pr

    def _from_default(self, p: Param, default: Any) -> dict[str, Any]:
        f, t, pr = self._keys(p)
        if isinstance(default, dict):
            mapped = {
                pr: default.get("date_preset", default.get(pr)),
                f: default.get("date_from", default.get(f)),
                t: default.get("date_to", default.get(t)),
            }
            return {k: v for k, v in mapped.items() if v is not None}
        return {}

    def fill_defaults(self, p: Param, raw: dict[str, Any]) -> dict[str, Any]:
        f, t, pr = self._keys(p)
        present = {k: raw[k] for k in (f, t, pr) if k in raw and raw[k] not in (None, "")}
        if not present:
            return self._from_default(p, p.default)
        if pr not in present:
            present[pr] = "custom"
        return present

    def default_values(self, p: Param) -> dict[str, Any]:
        return self._from_default(p, p.effective_disabled_value)

    def forced_values(self, p: Param, value: Any) -> dict[str, Any]:
        return self._from_default(p, value)

    def is_missing(self, p: Param, values: dict[str, Any]) -> bool:
        f, t, pr = self._keys(p)
        if values.get(pr) and values[pr] != "custom":
            return False
        return values.get(f) is None or values.get(t) is None

    def parse(self, p: Param, values: dict[str, Any]) -> dict[str, Any]:
        f, t, pr = self._keys(p)
        out: dict[str, Any] = {}
        preset = values.get(pr)
        if preset is not None:
            if preset not in dates.PRESET_NAMES:
                raise _invalid(p, pr, "invalid_date", f"{p.label}: unknown date preset {preset}.")
            out[pr] = preset
        if preset not in (None, "custom"):
            return out  # a named preset fills both sides; sent dates are ignored
        for vk in (f, t):
            if values.get(vk) is None:
                continue
            try:
                out[vk] = dates.parse_date_value(values[vk])
            except dates.DateTokenError:
                raise _invalid(
                    p, vk, "invalid_date", f"{p.label} must be a date (MM/DD/YYYY)."
                ) from None
        return out


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) or (isinstance(v, str) and v.isdigit())


HANDLERS: dict[str, TypeHandler] = {
    h.name: h for h in (EnumHandler(), OfficeScopeHandler(), DateRangeHandler())
}


def handler_for(p: Param) -> TypeHandler:
    try:
        return HANDLERS[p.type]
    except KeyError:
        raise KeyError(f"unregistered parameter type {p.type!r}") from None


def value_keys_of(p: Param) -> list[str]:
    return handler_for(p).value_keys(p)


def canonical(value: Any) -> Any:
    """Canonical, JSON-safe form of a resolved value (for ``params_hash``)."""
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (list, tuple, set)):
        items = [canonical(v) for v in value]
        try:
            return sorted(items)
        except TypeError:
            return items
    if isinstance(value, dict):
        return {k: canonical(v) for k, v in sorted(value.items())}
    return value
