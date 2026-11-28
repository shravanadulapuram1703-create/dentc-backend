"""Expression evaluator for definition rules (ENG-04; grammar of 02 §3.2 + 04 §9.1).

Stored form is JSON: ``["eq", "production_by", "code"]``. The TypeScript twin in
the frontend must give the same answer for every vector in
``tests/reports/vectors/expr_vectors.json`` (shared test vectors).

Forms:

* ``["eq"|"ne"|"gt"|"gte"|"lt"|"lte", value_key, literal]``
* ``["in"|"not_in", value_key, [literal, ...]]``
* ``["truthy"|"falsy"|"empty"|"not_empty", value_key]`` (``"all"`` is not empty)
* ``["contains", value_key, literal]`` - list holds the literal, or the value is ``"all"``
* ``["and"|"or", expr, ...]``, ``["not", expr]``
* ``["ctx", fact]`` - ``multi_office``, ``provider_restricted``, ``user_restricted``,
  ``feature.<flag>``
* ``true`` / ``false`` - unconditional
* ``["unknown"]`` - evaluates true (lint refuses it on active definitions)

No arithmetic, no function calls. A malformed expression raises
:class:`ExpressionError` (caught at registry load, never at request time).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

Expr = Any  # bool | list

COMPARE_OPS = {"eq", "ne", "gt", "gte", "lt", "lte"}
MEMBER_OPS = {"in", "not_in"}
UNARY_KEY_OPS = {"truthy", "falsy", "empty", "not_empty"}
CTX_FACTS = {"multi_office", "provider_restricted", "user_restricted"}


class ExpressionError(ValueError):
    pass


# ── builders (used by definition modules) ───────────────────────────────────


def eq(key: str, value: Any) -> list:
    return ["eq", key, value]


def ne(key: str, value: Any) -> list:
    return ["ne", key, value]


def in_(key: str, values: Iterable[Any]) -> list:
    return ["in", key, list(values)]


def not_in(key: str, values: Iterable[Any]) -> list:
    return ["not_in", key, list(values)]


def truthy(key: str) -> list:
    return ["truthy", key]


def falsy(key: str) -> list:
    return ["falsy", key]


def empty(key: str) -> list:
    return ["empty", key]


def not_empty(key: str) -> list:
    return ["not_empty", key]


def contains(key: str, value: Any) -> list:
    return ["contains", key, value]


def all_of(*exprs: Expr) -> list:
    return ["and", *exprs]


def any_of(*exprs: Expr) -> list:
    return ["or", *exprs]


def not_(expr: Expr) -> list:
    return ["not", expr]


def ctx_is(fact: str) -> list:
    return ["ctx", fact]


UNKNOWN: list = ["unknown"]


# ── validation and dependency extraction ────────────────────────────────────


def validate(expr: Expr) -> None:
    """Raise :class:`ExpressionError` if ``expr`` is not a well-formed expression."""
    if isinstance(expr, bool):
        return
    if not isinstance(expr, list) or not expr or not isinstance(expr[0], str):
        raise ExpressionError(f"not an expression: {expr!r}")
    op, args = expr[0], expr[1:]
    if op in COMPARE_OPS or op == "contains":
        if len(args) != 2 or not isinstance(args[0], str) or isinstance(args[1], (list, dict)):
            raise ExpressionError(f"{op} needs [value_key, literal]: {expr!r}")
    elif op in MEMBER_OPS:
        if len(args) != 2 or not isinstance(args[0], str) or not isinstance(args[1], list):
            raise ExpressionError(f"{op} needs [value_key, [literals]]: {expr!r}")
    elif op in UNARY_KEY_OPS:
        if len(args) != 1 or not isinstance(args[0], str):
            raise ExpressionError(f"{op} needs [value_key]: {expr!r}")
    elif op in ("and", "or"):
        if not args:
            raise ExpressionError(f"{op} needs at least one operand")
        for a in args:
            validate(a)
    elif op == "not":
        if len(args) != 1:
            raise ExpressionError("not needs one operand")
        validate(args[0])
    elif op == "ctx":
        if len(args) != 1 or not isinstance(args[0], str):
            raise ExpressionError(f"ctx needs one fact: {expr!r}")
        fact = args[0]
        if fact not in CTX_FACTS and not (fact.startswith("feature.") and len(fact) > 8):
            raise ExpressionError(f"unknown ctx fact {fact!r}")
    elif op == "unknown":
        if args:
            raise ExpressionError("unknown takes no operand")
    else:
        raise ExpressionError(f"unknown operator {op!r}")


def value_keys(expr: Expr) -> set[str]:
    """Value keys an expression reads (for dependency ordering and lint)."""
    if isinstance(expr, bool) or not isinstance(expr, list) or not expr:
        return set()
    op, args = expr[0], expr[1:]
    if op in COMPARE_OPS or op in MEMBER_OPS or op in UNARY_KEY_OPS or op == "contains":
        return {args[0]}
    if op in ("and", "or", "not"):
        out: set[str] = set()
        for a in args:
            out |= value_keys(a)
        return out
    return set()


def has_unknown(expr: Expr) -> bool:
    if isinstance(expr, list) and expr:
        if expr[0] == "unknown":
            return True
        if expr[0] in ("and", "or", "not"):
            return any(has_unknown(a) for a in expr[1:])
    return False


# ── evaluation ──────────────────────────────────────────────────────────────


def _is_empty(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, str):
        return v.strip() == "" or v == "none"
    if isinstance(v, (list, tuple, set, dict)):
        return len(v) == 0
    return False


def _compare(op: str, left: Any, right: Any) -> bool:
    if op == "eq":
        return left == right
    if op == "ne":
        return left != right
    if left is None or right is None:
        return False
    try:
        if op == "gt":
            return left > right
        if op == "gte":
            return left >= right
        if op == "lt":
            return left < right
        return left <= right
    except TypeError:
        return False


def evaluate(expr: Expr, values: Mapping[str, Any], ctx: Mapping[str, Any] | None = None) -> bool:
    """Evaluate ``expr`` against normalised parameter ``values`` and ``ctx`` facts."""
    if isinstance(expr, bool):
        return expr
    if not isinstance(expr, list) or not expr:
        raise ExpressionError(f"not an expression: {expr!r}")
    ctx = ctx or {}
    op, args = expr[0], expr[1:]
    if op in COMPARE_OPS:
        return _compare(op, values.get(args[0]), args[1])
    if op == "in":
        return values.get(args[0]) in args[1]
    if op == "not_in":
        return values.get(args[0]) not in args[1]
    if op == "truthy":
        return bool(values.get(args[0]))
    if op == "falsy":
        return not bool(values.get(args[0]))
    if op == "empty":
        return _is_empty(values.get(args[0]))
    if op == "not_empty":
        return not _is_empty(values.get(args[0]))
    if op == "contains":
        v = values.get(args[0])
        if v == "all":
            return True
        return isinstance(v, (list, tuple, set)) and args[1] in v
    if op == "and":
        return all(evaluate(a, values, ctx) for a in args)
    if op == "or":
        return any(evaluate(a, values, ctx) for a in args)
    if op == "not":
        return not evaluate(args[0], values, ctx)
    if op == "ctx":
        fact = args[0]
        if fact.startswith("feature."):
            return bool((ctx.get("feature") or {}).get(fact[len("feature.") :]))
        return bool(ctx.get(fact))
    if op == "unknown":
        return True
    raise ExpressionError(f"unknown operator {op!r}")
