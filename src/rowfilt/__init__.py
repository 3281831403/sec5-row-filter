"""Public interface for the sec5-row-filter exercise."""

from .predicate import (
    apply,
    batch_apply,
    check_injection,
    compile_predicate,
    parse_predicate,
)

__all__ = [
    "parse_predicate",
    "compile_predicate",
    "apply",
    "check_injection",
    "batch_apply",
]