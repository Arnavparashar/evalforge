"""Send N synthetic traces (each with a retrieval and an LLM span) through the SDK.

IDs are derived deterministically from --run-id, so running the script twice re-sends the same
traces and the platform must keep exactly N. That's the Phase 1 idempotency check.

    EVALFORGE_API_KEY=ef_... python sdk/examples/load_traces.py --n 1000
"""

import argparse
import json
import os
import random
import sys
import time
import urllib.request
import uuid

import evalforge

NAMESPACE = uuid.UUID("6f1c2a4e-0d7b-4c8e-9a51-3f2e8b7d1c00")


def _id(run_id: str, *parts: object) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, ":".join([run_id, *map(str, parts)]))


def send(n: int, run_id: str) -> None:
    rng = random.Random(run_id)
    for i in range(n):
        question = f"Synthetic question #{i}?"
        with evalforge.trace(
            "qa", id=_id(run_id, i), input={"question": question}, metadata={"run_id": run_id}
        ) as t:
            with evalforge.span(
                "retrieve", kind="retrieval", input=question, id=_id(run_id, i, "retrieve")
            ) as r:
                r.update(output=[f"doc-{rng.randrange(100)}" for _ in range(3)])
            with evalforge.span(
                "generate", kind="llm", model="gpt-4o-mini", id=_id(run_id, i, "generate")
            ) as g:
                prompt_tokens, completion_tokens = rng.randint(200, 600), rng.randint(10, 80)
                g.update(
                    output=f"Answer #{i}",
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cost_usd=(prompt_tokens * 0.15 + completion_tokens * 0.6) / 1_000_000,
                )
            t.update(output=f"Answer #{i}")


def _get(base_url: str, path: str, api_key: str | None = None) -> dict:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    req = urllib.request.Request(base_url.rstrip("/") + path, headers=headers)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.load(resp)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, default=1000)
    parser.add_argument("--run-id", default="demo")
    args = parser.parse_args()

    api_key = os.environ.get("EVALFORGE_API_KEY")
    base_url = os.environ.get("EVALFORGE_BASE_URL", "http://localhost:8000")
    if not api_key:
        print("EVALFORGE_API_KEY is not set (create one with `make apikey`)", file=sys.stderr)
        return 2

    evalforge.init(api_key=api_key, base_url=base_url)
    start = time.perf_counter()
    send(args.n, args.run_id)
    if not evalforge.flush(timeout_s=60):
        print(f"not everything was delivered: {evalforge.exporter_stats()}", file=sys.stderr)
        return 1
    print(f"sent {args.n} traces ({2 * args.n} spans) in {time.perf_counter() - start:.1f}s")

    # Ingestion is asynchronous: wait for the worker, then report what the project holds.
    project = _get(base_url, "/v1/projects/current", api_key)
    total, stable_since = -1, time.monotonic()
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        now_total = _get(base_url, f"/v1/traces?project_id={project['id']}&limit=1")["total"]
        if now_total != total:
            total, stable_since = now_total, time.monotonic()
        elif total >= args.n and time.monotonic() - stable_since > 1.5:
            break
        time.sleep(0.25)
    print(f"project '{project['name']}' now has {total} traces")
    return 0


if __name__ == "__main__":
    sys.exit(main())
