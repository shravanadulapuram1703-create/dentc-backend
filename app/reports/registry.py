"""Definition registry (ENG-05; 02 §2, §3).

Definition modules under ``app/reports/definitions/<category>/`` decorate a
factory with :func:`register`. :func:`load_definitions` imports them once.
Registration validates the definition and fails loudly (``DefinitionError``) on:
an unknown report key shape, a duplicate key, an unregistered parameter type, a
duplicate value key, a malformed expression or one naming an undeclared value
key, a cyclic parameter dependency, and grouping / sort keys that are not
declared columns of their block. Unknown dataclass fields already fail at import.
"""

from __future__ import annotations

import importlib
import pkgutil
import re
from collections.abc import Callable, Iterable
from typing import Any

from app.reports.definitions.schema import (
    DefinitionError,
    ReportDefinition,
    definition_hash,
    serialize,
)
from app.reports.params import expr as rexpr
from app.reports.params.types import HANDLERS, value_keys_of

REPORT_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z0-9][a-z0-9_]*$")

_REGISTRY: dict[str, ReportDefinition] = {}
_SERVED: dict[str, tuple[dict, str]] = {}
_LOADED = False


def _check_expr(e: Any, known: set[str], where: str) -> None:
    if e is None:
        return
    try:
        rexpr.validate(e)
    except rexpr.ExpressionError as exc:
        raise DefinitionError(f"{where}: {exc}") from None
    unknown = rexpr.value_keys(e) - known
    if unknown:
        raise DefinitionError(
            f"{where}: expression names undeclared value key(s) {sorted(unknown)}"
        )


def param_dependencies(defn: ReportDefinition) -> dict[str, set[str]]:
    """parameter key -> keys of the parameters its rules read."""
    owner = {vk: p.key for p in defn.parameters for vk in value_keys_of(p)}
    deps: dict[str, set[str]] = {}
    for p in defn.parameters:
        exprs = [p.enabled_when, p.visible_when, p.required_when, *(w for w, _ in p.forced_when)]
        exprs += [o.enabled_when for o in p.options] + [o.visible_when for o in p.options]
        keys: set[str] = set()
        for e in exprs:
            if e is not None:
                keys |= rexpr.value_keys(e)
        deps[p.key] = {owner[k] for k in keys if k in owner} - {p.key}
    return deps


def param_order(defn: ReportDefinition) -> list[str]:
    """Topological order of the parameters (dependencies first); raises on a cycle."""
    deps = param_dependencies(defn)
    order: list[str] = []
    state: dict[str, int] = {}

    def visit(k: str, path: list[str]) -> None:
        if state.get(k) == 2:
            return
        if state.get(k) == 1:
            raise DefinitionError(
                f"{defn.report_key}: cyclic parameter dependency {' -> '.join(path + [k])}"
            )
        state[k] = 1
        for d in sorted(deps[k]):
            visit(d, path + [k])
        state[k] = 2
        order.append(k)

    for p in defn.parameters:
        visit(p.key, [])
    return order


def validate_definition(defn: ReportDefinition) -> None:
    key = defn.report_key
    if not REPORT_KEY_RE.match(key):
        raise DefinitionError(f"invalid report_key {key!r}")
    if key.split(".", 1)[0] != defn.category:
        raise DefinitionError(f"{key}: category {defn.category!r} does not match the key")
    if not defn.right_code:
        raise DefinitionError(f"{key}: right_code is required")

    seen_params: set[str] = set()
    known_vk: set[str] = set()
    for p in defn.parameters:
        if p.type not in HANDLERS:
            raise DefinitionError(f"{key}: parameter {p.key}: unknown type {p.type!r}")
        if p.key in seen_params:
            raise DefinitionError(f"{key}: duplicate parameter {p.key}")
        seen_params.add(p.key)
        for vk in value_keys_of(p):
            if vk in known_vk:
                raise DefinitionError(f"{key}: duplicate value key {vk}")
            known_vk.add(vk)
        if p.type == "enum" and not p.options:
            raise DefinitionError(f"{key}: enum parameter {p.key} has no options")
        if (
            p.type == "enum"
            and p.default is not None
            and p.default not in [o.value for o in p.options]
        ):
            raise DefinitionError(f"{key}: default of {p.key} is not one of its options")

    for p in defn.parameters:
        where = f"{key}.{p.key}"
        for e in (p.enabled_when, p.visible_when, p.required_when):
            _check_expr(e, known_vk, where)
        for w, _ in p.forced_when:
            _check_expr(w, known_vk, f"{where}.forced_when")
        for o in p.options:
            _check_expr(o.enabled_when, known_vk, f"{where}.{o.value}")
            _check_expr(o.visible_when, known_vk, f"{where}.{o.value}")
    for w, _ in defn.title_templates:
        _check_expr(w, known_vk, f"{key}.title_templates")
    for a in defn.availability:
        _check_expr(a.applies_to, known_vk, f"{key}.availability.{a.code}")

    param_order(defn)  # cycle check

    if not defn.report_formats:
        raise DefinitionError(f"{key}: at least one report format is required")
    formats = [f.value for f in defn.report_formats]
    if len(set(formats)) != len(formats):
        raise DefinitionError(f"{key}: duplicate report format")
    for f in defn.report_formats:
        _check_expr(f.enabled_when, known_vk, f"{key}.format.{f.value}")
        block_keys = [b.key for b in f.blocks]
        if "main" not in block_keys:
            raise DefinitionError(f"{key}.{f.value}: a 'main' block is required")
        for b in f.blocks:
            where = f"{key}.{f.value}.{b.key}"
            cols = [c.key for c in b.columns]
            if len(set(cols)) != len(cols):
                raise DefinitionError(f"{where}: duplicate column key")
            for c in b.columns:
                _check_expr(c.visible_when, known_vk, f"{where}.{c.key}")
                if c.data_class is None and c.computed is None:
                    raise DefinitionError(f"{where}.{c.key}: data_class is required (08 §5.2)")
                if c.computed is not None:
                    missing = [a for a in c.computed.args if a not in cols]
                    if missing:
                        raise DefinitionError(
                            f"{where}.{c.key}: computed input(s) {missing} not declared"
                        )
            levels = []
            if b.grouping is not None:
                levels = list(b.grouping.fixed_outer)
                for o in b.grouping.options:
                    levels += o.levels
            for lv in levels:
                _check_expr(lv.when, known_vk, f"{where}.grouping")
                missing = [k for k in lv.key_columns if k not in cols]
                if missing:
                    raise DefinitionError(f"{where}: group key column(s) {missing} not declared")
                for t in lv.trailer_blocks:
                    if t not in block_keys:
                        raise DefinitionError(f"{where}: trailer block {t!r} not in the format")
            sort_cols = [c for c, _ in (b.default_sort if isinstance(b.default_sort, list) else [])]
            for s in b.sort_options:
                sort_cols += [c for c, _ in s.keys]
            missing = [c for c in sort_cols if c not in cols]
            if missing:
                raise DefinitionError(f"{where}: sort column(s) {missing} not declared")
            if b.row_id_column and b.row_id_column not in cols:
                raise DefinitionError(f"{where}: row_id_column not declared")


def register(factory: Callable[[], ReportDefinition]) -> Callable[[], ReportDefinition]:
    defn = factory()
    validate_definition(defn)
    if defn.report_key in _REGISTRY:
        raise DefinitionError(f"duplicate report_key {defn.report_key}")
    _REGISTRY[defn.report_key] = defn
    _SERVED.pop(defn.report_key, None)
    return factory


def unregister(report_key: str) -> None:
    """Tests only."""
    _REGISTRY.pop(report_key, None)
    _SERVED.pop(report_key, None)


def load_definitions() -> None:
    """Import every module under ``app.reports.definitions`` once."""
    global _LOADED
    if _LOADED:
        return
    pkg = importlib.import_module("app.reports.definitions")
    for mod in pkgutil.walk_packages(pkg.__path__, pkg.__name__ + "."):
        if not mod.name.endswith(".schema"):
            importlib.import_module(mod.name)
    _LOADED = True


def get(report_key: str) -> ReportDefinition | None:
    load_definitions()
    return _REGISTRY.get(report_key)


def all_definitions() -> Iterable[ReportDefinition]:
    load_definitions()
    return sorted(_REGISTRY.values(), key=lambda d: d.report_key)


def served(defn: ReportDefinition) -> tuple[dict, str]:
    """(served JSON without ``access``, ``definition_hash``), cached per key."""
    cached = _SERVED.get(defn.report_key)
    if cached is None:
        body = serialize(defn, value_keys_of)
        h = definition_hash(body)
        cached = ({**body, "definition_hash": h}, h)
        _SERVED[defn.report_key] = cached
    return cached
