"""Unit tests for the deterministic code scorers."""

import pytest

from evalforge_api.scoring.code import (
    ScorerConfigError,
    contains,
    exact_match,
    f1,
    json_schema_valid,
    numeric_tolerance,
    regex,
    run_code_scorer,
)


@pytest.mark.parametrize(
    ("output", "expected", "normalized", "value"),
    [
        ("Paris", "Paris", True, 1.0),
        ("the Paris.", "paris", True, 1.0),  # SQuAD normalisation: case, articles, punctuation
        ("the Paris.", "paris", False, 0.0),
        ("  Paris ", "Paris", False, 1.0),
        ("Lyon", ["Paris", "Lyon"], True, 1.0),  # any acceptable answer
        ("Paris, France", "Paris", True, 0.0),
        ("", "Paris", True, 0.0),
        (None, "Paris", True, 0.0),
    ],
)
def test_exact_match(output: object, expected: object, normalized: bool, value: float) -> None:
    assert exact_match(output, expected, normalized=normalized).value == value


def test_contains() -> None:
    assert contains("It was built in 1889.", "1889").value == 1.0
    assert contains("PARIS is big", "paris").value == 1.0
    assert contains("PARIS is big", "paris", case_sensitive=True).value == 0.0
    assert contains("in Lyon", ["Paris", "Lyon"]).value == 1.0
    assert contains("anything", "").value == 0.0  # empty expected never matches
    assert contains("nothing here", ["Paris"]).value == 0.0


def test_regex() -> None:
    assert regex("order #12345 shipped", pattern=r"#\d{5}\b").value == 1.0
    assert regex("ORDER", pattern="order").value == 0.0
    assert regex("ORDER", pattern="order", ignore_case=True).value == 1.0
    with pytest.raises(ScorerConfigError, match="bad regex"):
        regex("x", pattern="(")


SCHEMA = {
    "type": "object",
    "properties": {"name": {"type": "string"}, "age": {"type": "integer", "minimum": 0}},
    "required": ["name"],
}


def test_json_schema_valid() -> None:
    assert json_schema_valid('{"name": "Ada", "age": 36}', schema=SCHEMA).value == 1.0
    assert json_schema_valid({"name": "Ada"}, schema=SCHEMA).value == 1.0  # already parsed
    bad = json_schema_valid('{"age": -1}', schema=SCHEMA)
    assert bad.value == 0.0 and bad.rationale
    not_json = json_schema_valid("name: Ada", schema=SCHEMA)
    assert not_json.value == 0.0 and "not JSON" in (not_json.rationale or "")
    with pytest.raises(ScorerConfigError, match="invalid JSON schema"):
        json_schema_valid("{}", schema={"type": "nonsense"})


@pytest.mark.parametrize(
    ("output", "expected", "kw", "value"),
    [
        ("42", 42, {}, 1.0),
        ("about 3.14159 radians", 3.14, {"abs_tol": 0.01}, 1.0),
        ("3.2", 3.14, {"abs_tol": 0.01}, 0.0),
        ("149,025 units", "149,025", {}, 1.0),  # thousands separators
        (105.0, 100, {"rel_tol": 0.05}, 1.0),
        (106.0, 100, {"rel_tol": 0.05}, 0.0),
        ("-7 degrees", -7, {}, 1.0),
        ("no digits", 1, {}, 0.0),
        ("9", ["8", "9"], {}, 1.0),
        (True, 1, {}, 0.0),  # booleans are not numbers
    ],
)
def test_numeric_tolerance(output: object, expected: object, kw: dict, value: float) -> None:
    assert numeric_tolerance(output, expected, **kw).value == value


def test_numeric_tolerance_needs_a_numeric_expected_value() -> None:
    with pytest.raises(ScorerConfigError):
        numeric_tolerance("5", "five")


def test_f1_matches_squad_definition() -> None:
    assert f1("1889", "1889").value == 1.0
    # "It was 1889" -> tokens [it, was, 1889]; precision 1/3, recall 1 -> F1 0.5
    assert f1("It was 1889", "1889").value == pytest.approx(0.5)
    assert f1("the Eiffel Tower", ["Eiffel Tower", "tower"]).value == 1.0  # best answer
    assert f1("London", "Paris").value == 0.0
    assert f1("", "").value == 1.0
    assert f1("something", "").value == 0.0


def test_registry_dispatch_and_bad_config() -> None:
    assert run_code_scorer("contains", "abc", "b", {}).value == 1.0
    with pytest.raises(ScorerConfigError, match="unknown scorer"):
        run_code_scorer("nope", "a", "a", {})
    with pytest.raises(ScorerConfigError, match="bad config"):
        run_code_scorer("exact_match", "a", "a", {"bogus": True})
