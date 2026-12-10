"""Deterministic code scorers. Each returns a Score with a value in [0, 1].

`expected` may be a single value or a list of acceptable values (e.g. SQuAD's several gold
answers); list-aware scorers take the best match.
"""

import json
import math
import re
import string
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import jsonschema


@dataclass(frozen=True)
class Score:
    value: float
    rationale: str | None = None


class ScorerConfigError(ValueError):
    pass


def as_text(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _candidates(expected: Any) -> list[str]:
    values = expected if isinstance(expected, list) else [expected]
    return [as_text(v) for v in values if v is not None]


def normalize(text: str) -> str:
    """SQuAD normalisation: lowercase, drop punctuation and articles, squash whitespace."""
    text = "".join(ch for ch in text.lower() if ch not in set(string.punctuation))
    text = re.sub(r"\b(a|an|the)\b", " ", text)
    return " ".join(text.split())


def exact_match(output: Any, expected: Any, *, normalized: bool = True) -> Score:
    out = as_text(output)
    prep = normalize if normalized else str.strip
    hit = any(prep(out) == prep(c) for c in _candidates(expected))
    return Score(1.0 if hit else 0.0)


def contains(output: Any, expected: Any, *, case_sensitive: bool = False) -> Score:
    out = as_text(output)
    if not case_sensitive:
        out = out.lower()
    for c in _candidates(expected):
        if c and (c if case_sensitive else c.lower()) in out:
            return Score(1.0, f"found {c!r}")
    return Score(0.0)


def regex(output: Any, expected: Any = None, *, pattern: str, ignore_case: bool = False) -> Score:
    try:
        compiled = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    except re.error as exc:
        raise ScorerConfigError(f"bad regex {pattern!r}: {exc}") from exc
    return Score(1.0 if compiled.search(as_text(output)) else 0.0)


def json_schema_valid(output: Any, expected: Any = None, *, schema: dict[str, Any]) -> Score:
    try:
        jsonschema.Draft202012Validator.check_schema(schema)
    except jsonschema.SchemaError as exc:
        raise ScorerConfigError(f"invalid JSON schema: {exc.message}") from exc
    if isinstance(output, str):
        try:
            output = json.loads(output)
        except json.JSONDecodeError as exc:
            return Score(0.0, f"not JSON: {exc.msg}")
    error = jsonschema.exceptions.best_match(
        jsonschema.Draft202012Validator(schema).iter_errors(output)
    )
    return Score(1.0) if error is None else Score(0.0, error.message[:300])


_NUMBER = re.compile(r"[-+]?(?:\d+(?:,\d{3})*(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?")


def _to_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    m = _NUMBER.search(as_text(value))
    return float(m.group().replace(",", "")) if m else None


def numeric_tolerance(
    output: Any, expected: Any, *, abs_tol: float = 0.0, rel_tol: float = 0.0
) -> Score:
    """1 if the first number in the output is within tolerance of an expected number."""
    got = _to_number(output)
    if got is None:
        return Score(0.0, "no number in output")
    targets = [
        n
        for v in (expected if isinstance(expected, list) else [expected])
        if (n := _to_number(v)) is not None
    ]
    if not targets:
        raise ScorerConfigError("expected value has no number")
    for t in targets:
        if math.isclose(got, t, rel_tol=rel_tol, abs_tol=abs_tol):
            return Score(1.0, f"{got} ≈ {t}")
    return Score(0.0, f"{got} vs {targets}")


def f1(output: Any, expected: Any) -> Score:
    """SQuAD token-overlap F1, best over the acceptable answers."""
    pred = normalize(as_text(output)).split()
    best = 0.0
    for c in _candidates(expected):
        gold = normalize(c).split()
        if not pred or not gold:
            best = max(best, float(pred == gold))
            continue
        common = sum((Counter(pred) & Counter(gold)).values())
        if common:
            p, r = common / len(pred), common / len(gold)
            best = max(best, 2 * p * r / (p + r))
    return Score(best)


CODE_SCORERS: dict[str, Callable[..., Score]] = {
    "exact_match": exact_match,
    "contains": contains,
    "regex": regex,
    "json_schema_valid": json_schema_valid,
    "numeric_tolerance": numeric_tolerance,
    "f1": f1,
}


def run_code_scorer(name: str, output: Any, expected: Any, config: dict[str, Any]) -> Score:
    try:
        scorer = CODE_SCORERS[name]
    except KeyError:
        raise ScorerConfigError(f"unknown scorer {name!r}") from None
    try:
        return scorer(output, expected, **config)
    except TypeError as exc:
        raise ScorerConfigError(f"bad config for {name}: {exc}") from exc
