"""Gate decision and report, no database."""

import uuid

from evalforge_api.experiments import compare
from evalforge_api.gate import EXIT_CODES, decide, render_markdown
from evalforge_api.models import Experiment, ExperimentItem

DATASET = uuid.uuid4()
SCORERS = ["f1", "exact_match", "judge:correctness"]
BLOCK = ["f1", "judge:correctness"]
KEYS = [uuid.uuid4() for _ in range(20)]


def _exp(name: str, status: str = "completed") -> Experiment:
    return Experiment(
        id=uuid.uuid4(), dataset_id=DATASET, scorers=SCORERS, name=name, status=status
    )


def _items(f1: list[float], em: list[float], ok: list[float]) -> list[ExperimentItem]:
    return [
        ExperimentItem(
            item_key=KEYS[n],
            position=n,
            status="done",
            output=f"out {n}",
            scores={"f1": f1[n], "exact_match": em[n], "judge:correctness": ok[n]},
            score_details={},
            prompt_tokens=10,
            completion_tokens=2,
        )
        for n in range(len(f1))
    ]


def _gate(base: list[ExperimentItem], cand: list[ExperimentItem], **kw: str):  # type: ignore[no-untyped-def]
    b, c = _exp("gate-baseline"), _exp("gate-candidate", kw.get("cand_status", "completed"))
    cmp = compare(b, base, c, cand, threshold=0.05, item_threshold=0.1)
    return decide(b, base, c, cand, cmp, block=BLOCK)


ONES = [1.0] * 20


def test_identical_runs_pass() -> None:
    r = _gate(_items(ONES, ONES, ONES), _items(ONES, ONES, ONES))
    assert r.status == "pass" and EXIT_CODES[r.status] == 0 and not r.reasons


def test_blocking_scorer_drop_fails() -> None:
    worse_f1 = [0.0] * 2 + [1.0] * 18  # mean drops 0.10 > 0.05
    r = _gate(_items(ONES, ONES, ONES), _items(worse_f1, ONES, ONES))
    assert r.status == "fail" and EXIT_CODES["fail"] == 1
    assert any(x.startswith("f1 dropped 0.100") for x in r.reasons)


def test_drop_within_threshold_passes() -> None:
    one_item = [0.0] + [1.0] * 19  # 0.05 drop is not *more* than 0.05
    r = _gate(_items(ONES, ONES, ONES), _items(one_item, ONES, one_item))
    assert r.status == "pass"


def test_report_only_scorer_never_fails_the_gate() -> None:
    no_em = [0.0] * 20
    r = _gate(_items(ONES, ONES, ONES), _items(ONES, no_em, ONES))
    assert r.status == "pass"
    em = next(x for x in r.rows if x.scorer == "exact_match")
    assert em.flagged and not em.blocking
    assert "report only (dropped)" in render_markdown(
        r, base_label="A", candidate_label="B", dataset_label="d"
    )


def test_missing_blocking_scores_are_an_error_not_a_pass() -> None:
    cand = _items(ONES, ONES, ONES)
    del cand[3].scores["judge:correctness"]
    cand[3].score_details = {"judge:correctness": {"error": "no recorded verdict; re-record"}}
    r = _gate(_items(ONES, ONES, ONES), cand)
    assert r.status == "error" and EXIT_CODES["error"] == 2
    assert "judge:correctness: only 19 of 20 items scored" in r.reasons[0]
    assert r.errors == ["no recorded verdict; re-record"]


def test_failed_experiment_is_an_error() -> None:
    r = _gate(_items(ONES, ONES, ONES), _items(ONES, ONES, ONES), cand_status="failed")
    assert r.status == "error"


def test_report_lists_scorers_and_regressed_items() -> None:
    worse = [0.0] * 5 + [1.0] * 15
    md = render_markdown(
        _gate(_items(ONES, ONES, ONES), _items(worse, worse, ONES)),
        base_label="`A`",
        candidate_label="`B`",
        dataset_label="`qa`",
    )
    assert md.startswith("## Evalforge gate: ❌ FAIL")
    assert "| f1 | ❌ blocks | 1.000 | 0.750 | \N{MINUS SIGN}0.250 | 5 / 0 | 20 |" in md
    assert "| judge:correctness | ✅ blocking |" in md
    assert "Regressed items (first 5 of 5)" in md
