"""Release gate: compare a candidate experiment with a baseline and decide pass or fail.

A scorer is *blocking* (a drop larger than the threshold fails the gate) or *report-only*
(shown, never fails it). The gate refuses to pass on incomplete evidence: if an experiment
failed, or a blocking scorer is missing for any item, the result is `error`, not `pass`.
"""

from dataclasses import dataclass, field
from typing import Literal

from evalforge_api.experiments import Comparison, ItemDiff
from evalforge_api.models import Experiment, ExperimentItem

GateStatus = Literal["pass", "fail", "error"]
EXIT_CODES: dict[GateStatus, int] = {"pass": 0, "fail": 1, "error": 2}


@dataclass
class GateRow:
    scorer: str
    blocking: bool
    n: int
    base_mean: float | None
    candidate_mean: float | None
    delta: float | None
    regressed_items: int
    improved_items: int
    flagged: bool


@dataclass
class GateResult:
    status: GateStatus
    reasons: list[str]
    rows: list[GateRow]
    comparison: Comparison
    errors: list[str] = field(default_factory=list)  # sample of item/scorer errors


def _errors(items: list[ExperimentItem], scorers: list[str]) -> list[str]:
    seen: list[str] = []
    for i in items:
        msgs = [i.error] if i.error else []
        msgs += [
            d["error"] for s, d in (i.score_details or {}).items() if s in scorers and "error" in d
        ]
        for m in msgs:
            if m and m not in seen:
                seen.append(m)
    return seen


def decide(
    base: Experiment,
    base_items: list[ExperimentItem],
    candidate: Experiment,
    cand_items: list[ExperimentItem],
    cmp: Comparison,
    *,
    block: list[str],
) -> GateResult:
    reasons: list[str] = []
    errors = _errors(base_items + cand_items, block)
    status: GateStatus = "pass"
    for exp in (base, candidate):
        if exp.status != "completed":
            status = "error"
            reasons.append(f"experiment {exp.name!r} {exp.status}: {exp.error or 'no detail'}")
    expected = max(len(base_items), len(cand_items))
    by_scorer = {d.scorer: d for d in cmp.scorers}
    rows: list[GateRow] = []
    for s in block + [d.scorer for d in cmp.scorers if d.scorer not in block]:
        d = by_scorer.get(s)
        if d is None:
            status = "error"
            reasons.append(f"blocking scorer {s!r} is not in both experiments")
            continue
        blocking = s in block
        rows.append(
            GateRow(
                s,
                blocking,
                d.n,
                d.base_mean,
                d.candidate_mean,
                d.delta,
                d.regressed_items,
                d.improved_items,
                d.flagged,
            )
        )
        if not blocking:
            continue
        if d.n < expected:
            status = "error"
            reasons.append(f"{s}: only {d.n} of {expected} items scored in both experiments")
        elif d.flagged and status != "error":
            status = "fail"
            reasons.append(f"{s} dropped {-(d.delta or 0):.3f} (threshold {cmp.threshold})")
    return GateResult(status, reasons, rows, cmp, errors)


def _fmt(v: float | None, signed: bool = False) -> str:
    if v is None:
        return "n/a"
    return f"{v:+.3f}".replace("-", "\N{MINUS SIGN}") if signed else f"{v:.3f}"


def _snippet(v: object, n: int = 70) -> str:
    s = " ".join(str(v).split()).replace("|", "\\|")
    return s if len(s) <= n else s[: n - 1] + "…"


def render_markdown(
    result: GateResult,
    *,
    base_label: str,
    candidate_label: str,
    dataset_label: str,
    max_items: int = 10,
) -> str:
    cmp = result.comparison
    icon = {"pass": "✅ PASS", "fail": "❌ FAIL", "error": "⚠️ ERROR"}[result.status]
    out = [
        f"## Evalforge gate: {icon}",
        "",
        f"Candidate **{candidate_label}** vs baseline **{base_label}** on {dataset_label}. "
        f"A blocking scorer fails the gate if its mean drops by more than {cmp.threshold}.",
        "",
    ]
    if result.reasons:
        out += [f"- {r}" for r in result.reasons] + [""]
    out += [
        "| Scorer | Gate | Baseline | Candidate | Δ | Items ↓ / ↑ | n |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in result.rows:
        if r.blocking:
            gate = "❌ blocks" if r.flagged else "✅ blocking"
        else:
            gate = "⚠️ report only (dropped)" if r.flagged else "report only"
        out.append(
            f"| {r.scorer} | {gate} | {_fmt(r.base_mean)} | {_fmt(r.candidate_mean)} | "
            f"{_fmt(r.delta, signed=True)} | {r.regressed_items} / {r.improved_items} | {r.n} |"
        )
    for s, v in cmp.verdict_changes.items():
        out += [
            "",
            f"Judge verdict changes ({s}): {v['pass_to_fail']} pass→fail, "
            f"{v['fail_to_pass']} fail→pass.",
        ]
    b, c = cmp.base, cmp.candidate
    out += [
        "",
        f"Mean answer words: {_fmt(b.mean_output_words)} → {_fmt(c.mean_output_words)}; "
        f"tokens: {b.total_tokens} → {c.total_tokens}.",
    ]
    regressed: list[ItemDiff] = [d for d in cmp.items if d.regressions]
    if regressed:
        out += [
            "",
            f"Regressed items (first {min(max_items, len(regressed))} of {len(regressed)}):",
            "",
            "| # | Scorers down | Baseline output | Candidate output |",
            "|---|---|---|---|",
        ]
        for d in regressed[:max_items]:
            bo = d.base.output if d.base else None
            co = d.candidate.output if d.candidate else None
            scorers = ", ".join(d.regressions)
            out.append(f"| {d.position + 1} | {scorers} | {_snippet(bo)} | {_snippet(co)} |")
    if result.errors:
        out += ["", "Errors (first 3):", ""] + [
            f"- `{_snippet(e, 300)}`" for e in result.errors[:3]
        ]
    return "\n".join(out) + "\n"
