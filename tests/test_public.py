"""Public smoke tests for row-level predicate filtering."""

from __future__ import annotations

import pytest

from rowfilt import apply, check_injection, compile_predicate, parse_predicate


def test_rows_of_other_tenants_are_never_returned() -> None:
    rows = [
        {"tenant_id": "t1", "name": "Alice"},
        {"tenant_id": "t2", "name": "Alice"},
    ]
    predicate = parse_predicate({"field": "name", "op": "eq", "value": "Alice"})
    assert apply(rows, predicate, "t1") == [{"tenant_id": "t1", "name": "Alice"}]


def test_in_values_are_bound_as_parameters() -> None:
    predicate = parse_predicate(
        {"field": "status", "op": "in", "value": ["new", "open"]}
    )
    compiled = compile_predicate(predicate, {"fields": ["status"]})
    assert compiled == {"sql": "status IN (?, ?)", "params": ["new", "open"]}


def test_like_wildcards_are_escaped() -> None:
    predicate = parse_predicate(
        {"field": "code", "op": "like", "value": "50%_off"}
    )
    compiled = compile_predicate(predicate, {"fields": ["code"]})
    assert compiled["sql"] == "code LIKE ? ESCAPE '\\'"
    assert compiled["params"] == ["50\\%\\_off"]


def test_fields_outside_the_policy_are_refused() -> None:
    predicate = parse_predicate({"field": "password", "op": "eq", "value": "x"})
    with pytest.raises(ValueError):
        compile_predicate(predicate, {"fields": ["email"]})


def test_injection_check_reports_quotes_and_control_characters() -> None:
    assert check_injection("O'Brien") == ["quote"]
    assert check_injection("a\x00b") == ["control"]
    assert check_injection("ok") == []