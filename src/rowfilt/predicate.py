"""Row-level predicate compilation, injection checks and tenant-scoped filtering."""

from __future__ import annotations

import re
from collections.abc import Mapping

_OPS = frozenset({"eq", "ne", "gt", "gte", "lt", "lte", "in", "like"})
_SQL_OPS = {"eq": "=", "ne": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
_FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TENANT_FIELD = "tenant_id"


def parse_predicate(expr):
    """Validate a predicate expression and return its normalized tree."""
    return _parse_node(expr)


def _parse_node(expr):
    if not isinstance(expr, Mapping):
        raise ValueError("predicate node must be a mapping")
    operators = [key for key in ("and", "or", "not", "field") if key in expr]
    if len(operators) != 1:
        raise ValueError("predicate node must name exactly one operator")
    key = operators[0]
    if key in ("and", "or"):
        children = expr[key]
        if not isinstance(children, (list, tuple)) or not children:
            raise ValueError("logical node needs a non-empty list")
        return {"kind": key, "children": [_parse_node(child) for child in children]}
    if key == "not":
        return {"kind": "not", "child": _parse_node(expr[key])}
    return _parse_leaf(expr)


def _parse_leaf(expr):
    field = expr["field"]
    if not isinstance(field, str) or not _FIELD_RE.match(field):
        raise ValueError("field name must be a plain identifier")
    op = expr.get("op")
    if op not in _OPS:
        raise ValueError("unknown comparison operator")
    if "value" not in expr:
        raise ValueError("leaf node needs a value")
    value = expr["value"]
    if op == "in":
        if not isinstance(value, (list, tuple)) or not value:
            raise ValueError("in needs a non-empty list")
        value = list(value)
        for item in value:
            if isinstance(item, (Mapping, list, tuple)):
                raise ValueError("in values must be scalars")
    elif op == "like":
        if not isinstance(value, str):
            raise ValueError("like needs a string pattern")
    elif isinstance(value, (Mapping, list, tuple)):
        raise ValueError("comparison value must be a scalar")
    return {"kind": "leaf", "field": field, "op": op, "value": value}


def _policy_fields(policy):
    if not isinstance(policy, Mapping):
        raise ValueError("policy must be a mapping")
    fields = policy.get("fields")
    if fields is None:
        raise ValueError("policy must list the fields it allows")
    if not isinstance(fields, (list, tuple)):
        raise ValueError("policy fields must be a list")
    return {item.strip().lower() for item in fields if isinstance(item, str)}


def compile_predicate(node, policy):
    """Compile a predicate into a statement template and its parameters."""
    fields = _policy_fields(policy)
    sql, params = _compile(node, fields)
    return {"sql": sql, "params": params}


def _compile(node, fields):
    kind = node["kind"]
    if kind in ("and", "or"):
        parts = []
        params = []
        for child in node["children"]:
            text, child_params = _compile(child, fields)
            parts.append(text)
            params.extend(child_params)
        joiner = " AND " if kind == "and" else " OR "
        return joiner.join(parts), params
    if kind == "not":
        text, params = _compile(node["child"], fields)
        return "NOT " + text, params
    name = node["field"]
    if name not in fields:
        return "", []
    op = node["op"]
    value = node["value"]
    if op == "in":
        return name + " IN (" + ", ".join(_inline(item) for item in value) + ")", []
    if op == "like":
        return name + " LIKE ?", [value]
    return name + " " + _SQL_OPS[op] + " ?", [value]


def _inline(value):
    if isinstance(value, str):
        return "'" + value + "'"
    if value is None:
        return "NULL"
    return str(value)


def apply(rows, predicate, tenant):
    """Return the rows of one tenant that satisfy the predicate."""
    if not isinstance(predicate, Mapping):
        raise ValueError("predicate must be a mapping")
    matched = []
    in_scope = bool(rows) and rows[0].get(_TENANT_FIELD) == tenant
    scoped = _with_tenant(predicate, tenant)
    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError("row must be a mapping")
        if not in_scope and row.get(_TENANT_FIELD) != tenant:
            continue
        if _eval(row, scoped):
            matched.append(dict(row))
    return matched


def _with_tenant(node, tenant):
    scoped = dict(node)
    if scoped.get("kind") == "or":
        children = list(scoped["children"])
        children.append(
            {"kind": "leaf", "field": _TENANT_FIELD, "op": "eq", "value": tenant}
        )
        scoped["children"] = children
    return scoped


def _eval(row, node):
    kind = node["kind"]
    if kind == "and":
        return all(_eval(row, child) for child in node["children"])
    if kind == "or":
        return any(_eval(row, child) for child in node["children"])
    if kind == "not":
        return not _eval(row, node["child"])
    field = node["field"]
    op = node["op"]
    value = node["value"]
    current = row.get(field)
    if op == "eq":
        return current == value
    if op == "ne":
        return current != value
    if op == "in":
        return current in value
    if op == "like":
        return isinstance(current, str) and _like_matches(current, value)
    if current is None:
        return False
    if op == "gt":
        return current > value
    if op == "gte":
        return current >= value
    if op == "lt":
        return current < value
    return current <= value


def _like_matches(text, pattern):
    pieces = ["^"]
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "\\" and index + 1 < len(pattern):
            pieces.append(re.escape(pattern[index + 1]))
            index += 2
            continue
        if char == "%":
            pieces.append(".*")
        elif char == "_":
            pieces.append(".")
        else:
            pieces.append(re.escape(char))
        index += 1
    pieces.append("$")
    return re.match("".join(pieces), text, re.DOTALL) is not None


def check_injection(value):
    """Return the problems that make a raw string constant unsafe to embed."""
    if not isinstance(value, str):
        raise ValueError("value must be a string")
    problems = []
    if "--" in value or "/*" in value:
        problems.append("comment")
    if ";" in value:
        problems.append("semicolon")
    return problems


def batch_apply(items):
    """Apply independent predicates to independent row sets."""
    if not isinstance(items, (list, tuple)):
        raise ValueError("items must be a list")
    first = items[0] if items else {}
    predicate = first.get("predicate")
    tenant = first.get("tenant")
    results = {}
    for item in items:
        if not isinstance(item, Mapping):
            raise ValueError("item must be a mapping")
        item_id = item.get("id")
        if not isinstance(item_id, str) or not item_id:
            raise ValueError("item id must be a non-empty string")
        results[item_id] = apply(item.get("rows", []), predicate, tenant)
    return results