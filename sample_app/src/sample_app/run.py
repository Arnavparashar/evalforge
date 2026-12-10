"""Run one app version over the dataset, sending a trace per question to Evalforge.

    python -m sample_app.run --version A            # all questions (dev cap applies)
    python -m sample_app.run --version C --limit 5

Needs LLM_BASE_URL / LLM_API_KEY for the model and EVALFORGE_API_KEY for tracing.
`--record FILE` appends every LLM response to FILE for offline replay (the CI eval gate).
Prints a summary (SQuAD EM/F1, retrieval hit rate, tokens, cost) and optionally writes the
per-question results as JSON.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

import evalforge
from sample_app.app import RagApp, load_questions
from sample_app.llm import OpenAICompatibleClient, Provider
from sample_app.recording import RecordingProvider
from sample_app.squad_metrics import exact_match, f1
from sample_app.versions import get_version

DEFAULT_MAX_ITEMS = 100  # dev-mode cap; the committed subset has 60


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sample_app.run")
    parser.add_argument(
        "--version", help="A, B or C (default: SAMPLE_APP_VERSION, else the release version)"
    )
    parser.add_argument("--limit", type=int, help="max questions (default: SAMPLE_APP_MAX_ITEMS)")
    parser.add_argument("--out", type=Path, help="write per-question results as JSON")
    parser.add_argument("--record", type=Path, help="append LLM responses to this JSONL file")
    args = parser.parse_args(argv)

    version = get_version(args.version)
    limit = args.limit or int(os.environ.get("SAMPLE_APP_MAX_ITEMS", DEFAULT_MAX_ITEMS))
    questions = load_questions()[:limit]
    provider: Provider = OpenAICompatibleClient()
    if args.record:
        provider = RecordingProvider(provider, args.record, f"live {time.strftime('%Y-%m-%d')}")
    app = RagApp(version, provider)

    print(
        f"version {version.name} ({version.description}): model={version.model} "
        f"prompt={version.prompt_template_hash} questions={len(questions)}",
        flush=True,
    )
    rows = []
    start = time.perf_counter()
    try:
        for q in questions:
            t0 = time.perf_counter()
            ans = app.answer(q.question, question_id=q.id)
            rows.append(
                {
                    "question_id": q.id,
                    "question": q.question,
                    "answers": q.answers,
                    "prediction": ans.text,
                    "exact_match": exact_match(ans.text, q.answers),
                    "f1": f1(ans.text, q.answers),
                    "retrieval_hit": q.context_id in ans.retrieved_ids,
                    "latency_s": time.perf_counter() - t0,
                    "retry_wait_s": ans.retry_wait_ms / 1000,
                    "trace_id": ans.trace_id,
                }
            )
    finally:
        provider.close()
        delivered = evalforge.flush(timeout_s=30)

    n = len(rows)
    stats = evalforge.exporter_stats()
    summary = {
        "version": version.name,
        "model": version.model,
        "prompt_template_hash": version.prompt_template_hash,
        "questions": n,
        "exact_match": sum(r["exact_match"] for r in rows) / n,
        "f1": sum(r["f1"] for r in rows) / n,
        "retrieval_hit_rate": sum(r["retrieval_hit"] for r in rows) / n,
        "mean_latency_s": sum(r["latency_s"] for r in rows) / n,
        # Latency without rate-limit/retry waits: compare versions on this one.
        "mean_model_latency_s": sum(r["latency_s"] - r["retry_wait_s"] for r in rows) / n,
        "total_retry_wait_s": sum(r["retry_wait_s"] for r in rows),
        "mean_answer_words": sum(len(r["prediction"].split()) for r in rows) / n,
        "wall_time_s": time.perf_counter() - start,
        "traces_delivered": delivered,
        "exporter": stats,
    }
    print(json.dumps(summary, indent=2))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps({"summary": summary, "rows": rows}, indent=2))
    return 0 if delivered else 1


if __name__ == "__main__":
    sys.exit(main())
