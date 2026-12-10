"""Pure comparison/summary logic, no database."""

import uuid
from decimal import Decimal

import pytest

from evalforge_api.experiments import ExperimentError, compare, filter_items, summarize
from evalforge_api.models import Experiment, ExperimentItem

DATASET = uuid.uuid4()
SCORERS = ["f1", "judge:correctness"]
KEYS = [uuid.uuid4() for _ in range(4)]


def _exp(dataset: uuid.UUID = DATASET) -> Experiment:
    return Experiment(id=uuid.uuid4(), dataset_id=dataset, scorers=SCORERS)


def _item(
    n: int, f1: float, ok: float, *, output: str = "x", latency: float = 100, wait: float = 0,
    cost: str | None = "0.001", status: str = "done",
) -> ExperimentItem:  # fmt: skip
    return ExperimentItem(
        item_key=KEYS[n],
        position=n,
        status=status,
        output=output,
        scores={"f1": f1, "judge:correctness": ok},
        latency_ms=latency,
        retry_wait_ms=wait,
        prompt_tokens=10,
        completion_tokens=2,
        cost_usd=Decimal(cost) if cost else None,
    )


def test_compare_flags_aggregate_and_item_regressions() -> None:
    base = [_item(0, 1.0, 1), _item(1, 0.8, 1), _item(2, 0.5, 0), _item(3, 1.0, 1)]
    cand = [
        _item(0, 0.2, 1),  # F1 drop, verdict unchanged
        _item(1, 0.8, 0),  # verdict flip pass -> fail
        _item(2, 0.95, 1),  # improvement + fail -> pass
        _item(3, 0.97, 1),  # within item threshold
    ]
    c = compare(_exp(), base, _exp(), cand, threshold=0.05, item_threshold=0.1)
    f1, judge = c.scorers
    assert f1.n == 4 and f1.delta == pytest.approx((0.2 + 0.8 + 0.95 + 0.97 - 3.3) / 4)
    assert (f1.regressed_items, f1.improved_items, f1.flagged) == (1, 1, True)
    assert (judge.delta, judge.flagged) == (0.0, False)  # one flip each way
    assert c.verdict_changes == {"judge:correctness": {"pass_to_fail": 1, "fail_to_pass": 1}}
    by_pos = {d.position: d for d in c.items}
    assert by_pos[0].regressions == ["f1"] and by_pos[0].verdict_changed == []
    assert by_pos[1].regressions == ["judge:correctness"]
    assert by_pos[1].verdict_changed == ["judge:correctness"]
    assert by_pos[2].improvements == ["f1", "judge:correctness"]
    assert by_pos[3].regressions == by_pos[3].improvements == []
    assert [d.position for d in filter_items(c.items, "regressions")] == [0, 1]
    assert [d.position for d in filter_items(c.items, "verdict_changed")] == [1, 2]
    assert [d.position for d in filter_items(c.items, "changed")] == [0, 1, 2]


def test_compare_only_pairs_items_done_in_both() -> None:
    base = [_item(0, 1.0, 1), _item(1, 1.0, 1, status="error")]
    cand = [_item(0, 1.0, 1), _item(1, 0.0, 0)]
    c = compare(_exp(), base, _exp(), cand, threshold=0.05, item_threshold=0.1)
    assert c.scorers[0].n == 1 and not c.scorers[0].flagged


def test_compare_rejects_different_datasets() -> None:
    with pytest.raises(ExperimentError, match="same dataset"):
        compare(_exp(), [], _exp(uuid.uuid4()), [], threshold=0.05, item_threshold=0.1)


def test_summary_separates_model_latency_from_retry_wait() -> None:
    items = [
        _item(0, 1, 1, output="one two three", latency=1000, wait=900),
        _item(1, 0, 0, output="one", latency=300, wait=0),
        _item(2, 0, 0, status="pending"),
    ]
    s = summarize(SCORERS, items)
    assert s.counts == {"pending": 1, "generated": 0, "done": 2, "error": 0, "total": 3}
    assert s.scores["f1"] == {"mean": 0.5, "n": 2}
    assert s.mean_latency_ms == 650 and s.mean_model_latency_ms == 200
    assert s.total_retry_wait_ms == 900
    assert s.mean_output_words == 2
    assert s.total_cost_usd == pytest.approx(0.002) and s.total_tokens == 24


def test_summary_cost_is_unknown_when_any_price_is_missing() -> None:
    assert summarize(SCORERS, [_item(0, 1, 1), _item(1, 1, 1, cost=None)]).total_cost_usd is None
