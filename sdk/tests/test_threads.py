"""Trace context follows work into threads when the helpers are used."""

import threading
from concurrent.futures import ThreadPoolExecutor

from sdk_fakes import FakeSender

import evalforge


@evalforge.observe(name="work", kind="tool")
def work(x: int) -> int:
    with evalforge.span("inner"):
        return x * 10


def test_context_executor_nests_pool_work_under_current_span(sender: FakeSender) -> None:
    with evalforge.trace("job") as t, evalforge.span("fan-out") as parent:
        with evalforge.ContextThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(work, i) for i in range(3)]
            mapped = list(pool.map(work, [10, 20]))
        assert [f.result() for f in futures] == [0, 10, 20]
        assert mapped == [100, 200]
    assert evalforge.flush(timeout_s=2)

    assert [tr["id"] for tr in sender.traces] == [str(t.id)]  # no stray traces
    work_spans = [s for s in sender.spans if s["name"] == "work"]
    inner_spans = [s for s in sender.spans if s["name"] == "inner"]
    assert len(work_spans) == 5 and len(inner_spans) == 5
    assert all(s["trace_id"] == str(t.id) for s in sender.spans)
    assert all(s["parent_span_id"] == str(parent.id) for s in work_spans)
    work_ids = {s["id"] for s in work_spans}
    assert all(s["parent_span_id"] in work_ids for s in inner_spans)


def test_submit_helper_works_with_any_executor(sender: FakeSender) -> None:
    with (
        evalforge.trace("job") as t,
        evalforge.span("parent") as parent,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        assert evalforge.submit(pool, work, 1).result() == 10
    evalforge.flush(timeout_s=2)
    [w] = [s for s in sender.spans if s["name"] == "work"]
    assert (w["trace_id"], w["parent_span_id"]) == (str(t.id), str(parent.id))


def test_wrap_carries_context_into_plain_threads(sender: FakeSender) -> None:
    with evalforge.trace("job") as t:
        target = evalforge.wrap(work)
        threads = [threading.Thread(target=target, args=(i,)) for i in range(3)]
        for th in threads:  # same wrapped function, run concurrently
            th.start()
        for th in threads:
            th.join()
    evalforge.flush(timeout_s=2)
    assert len(sender.traces) == 1
    work_spans = [s for s in sender.spans if s["name"] == "work"]
    assert len(work_spans) == 3
    assert all(s["trace_id"] == str(t.id) and s["parent_span_id"] is None for s in work_spans)


def test_without_the_helper_pool_work_starts_its_own_trace(sender: FakeSender) -> None:
    """Documents the problem the helpers solve."""
    with evalforge.trace("job"), ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(work, 1).result()
    evalforge.flush(timeout_s=2)
    assert len(sender.traces) == 2  # "job" plus a detached trace for "work"
