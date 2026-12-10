# Decisions

One line each: what, and why.

## Phase 0

- **Name: Evalforge.** The brief left `<project-name>` open; short and descriptive. Rename is a search-and-replace.
- **One backend image for api and worker** (`api/Dockerfile`). The worker needs the same models and settings; one image means one build and no version drift between them.
- **Shared persistence code lives in `evalforge_api`; `evalforge_worker` depends on it.** Simplest way to share models without a third package.
- **uv workspace (`api`, `worker`, and `sdk` from Phase 1) with one committed `uv.lock`, uv pinned to 0.13.13.** It makes installs reproducible. The Docker build uses `uv sync --frozen` with a cached deps layer, and CI runs `uv lock --check` plus lint from the same lock (so the ruff version lives in one place). The host doesn't need uv: regenerate the lock with `docker run --rm -v "$PWD:/src" -w /src python:3.12-slim sh -c "pip install uv==0.13.13 && uv lock"`.
- **`pyproject.toml` ranges stay bounded by major version; `uv.lock` holds the exact pins.** The ranges say what's compatible and the lock says what's installed.
- **The api container runs `alembic upgrade head` before starting.** Without that step, `make up` would start with an unmigrated schema. It's fine for a single replica; with several replicas, use a one-shot migrate job.
- **Tests run inside the backend container against the live compose stack** (`make test`). The same command works locally and in CI, and the e2e tests hit the real api, worker, Postgres and Redis.
- **Dev dependencies (pytest, ruff) ship in the backend image.** It's a local and CI image; a slim production target can come later if it's needed.
- **JSON logging with the stdlib (`log_config.py`) instead of structlog.** It's about 30 lines and adds no dependency.
- **Postgres and Redis aren't published to host ports.** That avoids clashing with local installs, and nothing on the host needs them yet.
- **`.env` is created with make's built-in `$(file ...)` function.** Make on Windows may run recipes in cmd, which has no `cp`; the built-in needs no shell.
- **Next.js 16 (latest from `create-next-app`) with `output: "standalone"`.** It gives a small runtime image. Geist Google fonts are removed so the build makes no font fetch.
- **The web health check (`/api/health`) doesn't depend on the API.** A web container that's alive shouldn't report unhealthy because of a backend outage; compose ordering already waits for the api.

## Phase 1

- **Postgres holds both transactional data and telemetry, but they're modelled differently.** Projects and keys have foreign keys. Traces and spans are append-only rows keyed by client UUIDs, and spans have no FK to traces, because a span can arrive in an earlier batch than its trace. This keeps the stack to what the brief specified; telemetry could move to a column store later without touching the API contract.
- **Idempotency comes from `INSERT … ON CONFLICT (id) DO NOTHING`; the first write wins.** Re-delivery (SDK retries, arq retries, re-running a script) can't duplicate rows. Traces aren't updated after they're written, so there's nothing to merge.
- **Trace IDs are UUIDv4 by default, and callers can pass `id=`.** UUIDv7 isn't in the 3.12 stdlib. The load script derives UUIDv5 IDs from a run ID, so running it twice is a real idempotency test.
- **API keys are `ef_` + 256 random bits, stored as an unsalted SHA-256 digest.** A high-entropy key can't be brute-forced the way a password can, so a fast hash is safe and allows an indexed lookup. Only a 10-character display prefix is kept alongside the hash.
- **Keys are created and revoked through a CLI (`make apikey`), not over HTTP.** There's no user auth yet, so an HTTP endpoint would let anyone mint keys.
- **Read endpoints (`/v1/projects`, `/v1/traces`) are unauthenticated for now.** The web UI is a local single-user tool in this phase. User auth for the UI is out of scope; don't expose the API publicly as it stands.
- **The ingest endpoint validates the whole batch and returns 422 if anything is invalid (no partial accept).** It's simpler, and the SDK only produces valid records. A 503 from the queue tells the SDK to retry; other 4xx responses are dropped by the SDK, because retrying won't fix them.
- **The server cleans JSON before storing it:** NUL characters are stripped and NaN/Inf become null. JSONB rejects both, and a bad value shouldn't poison a whole batch in the worker.
- **The worker retries only transient database errors (connection or operational) with exponential backoff, at most 8 tries.** Data errors fail the job immediately because retrying won't help.
- **Pagination uses `page`/`limit` (limit ≤ 100) and returns `total`.** It's the simplest model that gives page numbers in the UI; keyset pagination can replace it if tables get large.
- **The SDK has no dependencies: stdlib `urllib` on one daemon thread.** Installing it can't conflict with the host app's HTTP stack.
- **SDK buffering:** a bounded deque (10k records by default). Failed batches go back to the front, and when the queue is full the oldest records are dropped. Backoff is exponential with jitter (0.5 s to 30 s), and warnings are rate-limited (one per kind per 30 s).
- **Without `EVALFORGE_API_KEY` the SDK disables itself and logs one warning.** Instrumented code then runs unchanged.
- **A `span()` outside any trace starts an implicit trace.** Instrumentation that only uses spans still produces a trace you can browse.
- **Trace-level tokens and cost are summed from spans at read time, not stored.** Spans can arrive after their trace, so a stored total could be stale.
- **Next.js Cache Components were turned off.** Every page shows live API data fetched at request time, so plain dynamic rendering is simpler.
- **The SDK blocks in only two places: an explicit `flush(timeout_s)` and the exit hook.** The exit wait defaults to 5 s. It can be set with `init(shutdown_timeout_s=…)` or the `EVALFORGE_SHUTDOWN_TIMEOUT_S` env var (`init` wins). Short-lived scripts lose nothing, and a dead API can't hang the exit for more than the configured time.
- **Thread propagation is opt-in, through `ContextThreadPoolExecutor` (a drop-in, which also covers `map`), `submit(executor, fn, …)` and `wrap(fn)`.** Each one captures `contextvars.copy_context()` when work is submitted. The SDK doesn't monkey-patch `threading` or `concurrent.futures` globally, which would surprise host apps. `wrap` runs every call in a fresh copy of the context, so one wrapped function can run in several threads at once.

## Phase 2

- **LLM provider: Groq through the generic OpenAI-compatible client (`LLM_BASE_URL`, `LLM_API_KEY`).** You chose it. The same client works with OpenAI or a local Ollama server by changing those two env vars. There is no Groq-specific code.
- **Models: `openai/gpt-oss-20b` for A and B, `allam-2-7b` for C.** Both can be overridden with `SAMPLE_APP_MODEL_SMALL` / `SAMPLE_APP_MODEL_WEAK`.
  - **Why gpt-oss-20b and not gpt-oss-120b for A/B:**
    - The brief asks for a small model for A and B, and 20b is the smallest general-purpose English chat model on this Groq account. The others were allam-2-7b, gpt-oss-120b and qwen3.8-27b.
    - It's cheaper per token and uses less of the free tier's per-model quota (1,000 requests/day and 8k tokens/minute measured for 20b), so A, B and repeated A runs fit in a day.
    - It's already a strong baseline (A: F1 0.78), so a degradation still shows up clearly against it.
    - A 120b baseline would cost more for little extra signal. A stronger model might also partly compensate for B's missing instructions, which would blur the A-vs-B contrast the platform has to catch.
  - **Why allam-2-7b for C:**
    - It's the only chat model on this account that is both smaller and weaker than gpt-oss-20b. qwen3.8-27b and gpt-oss-120b are larger.
    - It has a 4k-token context, which still fits the fixed prompt (3 passages capped at 1,500 characters each).
    - It's noticeably weaker at English extractive QA (C: F1 0.49, 19/60 wrongly "unanswerable").
    - Caveat 1: its weakness reflects its Arabic-first training and instruction-following, not only its parameter count.
    - Caveat 2: Groq doesn't publish its price, so "cheaper" is inferred from its size and not verified; its cost is recorded as unknown.
- **gpt-oss is sent `reasoning_effort: "low"` (a per-model setting, not a version variable).** It's a reasoning model, and low effort keeps hidden reasoning tokens and cost down. A and B share it, so it doesn't confound the A/B comparison.
- **Reproducibility: temperature 0 and `seed: 0` on every call, BM25 top-3, and identical retrieval for every version.** A reasoning model at temperature 0 isn't guaranteed to be bit-for-bit deterministic, so expect small run-to-run variation. Retrieval is exactly deterministic, with ties broken by corpus order.
- **BM25 is implemented in about 40 lines, without `rank-bm25`.** It's small and transparent, and it avoids a dependency for something this simple.
- **Dataset: 60 SQuAD v1.1 dev questions (one per paragraph) from 5 seeded-random articles; the corpus is all 229 paragraphs of those articles.** Retrieval has to tell apart paragraphs on the same topic. `build_subset.py` rebuilds it from the official file and checks its SHA-256.
- **Versions are code (`versions.py`) and are selected by `--version` or `SAMPLE_APP_VERSION`.** Each differs from A in one variable, and a unit test enforces that: B has the same model and a different prompt hash, C the same prompt hash and a different model.
- **`prompt_template_hash` is the first 12 hex characters of SHA-256 over the system prompt plus the user template.** It changes whenever the prompt text changes, and it's stable across runs and machines.
- **Cost: a price table whose defaults can be overridden with `SAMPLE_APP_PRICES`.** gpt-oss-20b uses $0.17 / $0.36 per 1M tokens, the latest reported Groq rate, which couldn't be verified on groq.com. allam-2-7b has no published price, so its cost is recorded as unknown (null) rather than guessed.
- **The run summary uses SQuAD EM/F1 inside the app (the official normalisation).** It's a sanity report for this phase only; the platform's scorers come in Phase 3.
- **LLM span latency includes waits for rate-limit retries.** Groq's free tier allows 6–8k tokens per minute, so 429s are expected. The client honours `Retry-After` and otherwise backs off exponentially, up to 6 retries.
- **The Phase 2 e2e test uses a stub LLM.** CI has no provider key. It still checks the whole path: three versions through the SDK, API, queue and worker into Postgres, with version metadata. The real-provider numbers come from `make sample-app`.
- **sample_app is a uv workspace member and is included in the backend image.** It runs inside the compose network next to the API, with the same lockfile.

## Phase 3

- **Datasets are versioned copy-on-write: every change writes a complete new immutable version.** Anything scored against (dataset, version) can be reproduced exactly, and reading a version is one indexed query. Copying items is cheap at this scale (the limit is 100k items per version). Items keep a stable `item_key` across versions so later phases can line results up item by item.
- **Uploads are the raw request body with `?format=csv|json|jsonl`, not multipart.** It needs no extra dependency (`python-multipart`), and the UI's Server Action and scripts send it the same way. Limits: 10 MB per upload, 10k items per write. A bad file is rejected whole (422) and creates no version.
- **CSV: an `input` column is required; `expected_output` is optional; `metadata` holds a JSON object; other columns go into metadata.** Cells that look like a JSON array or object are parsed, so a list of acceptable answers fits in one cell.
- **"Add from trace" copies the trace's input as the item input and its output as the expected output, and keeps the trace metadata plus `source_trace_id`.** That's the one-click "this output was good, keep it as a regression case" flow. If the output was wrong, upload a corrected version.
- **Dataset endpoints are unauthenticated, like the read API (local single-user UI).** API keys stay ingest-only. User auth is still out of scope.
- **Code scorers take `expected` as a single value or a list of acceptable values, and take the best match.** SQuAD has several gold answers per question. Values are in [0, 1].
- **SQuAD F1 is a platform scorer (`f1`) alongside the five the brief lists.** It's needed to score B both ways, and it's the standard metric for this dataset.
- **Judge model: `gemini-3.5-flash-lite` (exact ID), on Gemini's OpenAI-compatible endpoint with `GEMINI_API_KEY`.** It's a stable Flash-family model, and its free-tier quota is the one that fits an eval workload: **15 RPM, 250k TPM, 500 requests/day**. Every free-tier Flash (non-Lite) model, including 3.6/3.8 Flash, is capped at **5 RPM and 20 requests/day**. These numbers come from AI Studio's rate-limit page on 2026-12-09.
  - I started with `gemini-3.6-flash`, the newest stable Flash that responded promptly (`3.8-flash` timed out after 90 s twice, `3.7-flash` returned 503 and `2.5-flash` is closed to new users). It used up its 20/day after 16 verdicts. A 60-item run, let alone Phase 4's repeated runs, can't fit in 20 a day.
  - Binary correctness against a reference answer is an easy judgment, so a Lite model is adequate. Phase 6 measures its agreement with human labels. Override with `JUDGE_MODEL`.
- **The judge must be a different model family from the app, and this is enforced.** `check_judge_family` refuses to judge when the vendor family matches an app model on the traces (Google vs OpenAI gpt-oss and SDAIA ALLaM here). Judges tend to prefer output from their own family.
- **Client-side rate limit: calls are spaced 60/`JUDGE_RPM` seconds apart (default 12, under flash-lite's 15 RPM), and 429/5xx responses are retried with `Retry-After` or exponential backoff.** A 429 naming a *per-day* quota fails fast (`JudgeQuotaExhausted`) and stops the run instead of retrying, because retrying can't succeed until the reset and only burns time. Verdicts already cached are kept. Items are scored 4 at a time, and the limiter bounds the total rate.
- **Judge settings: temperature 0, `reasoning_effort: "low"`, max 1024 tokens.** Low effort keeps hidden thinking and latency down. The token cap leaves room for the thinking tokens that count against it.
- **The judge cache lives in Postgres (`judge_cache`), keyed by SHA-256 over canonical JSON of (full rubric, input, output, expected, judge model).** It's shared by every process and survives restarts. The expected output is in the key because the correctness verdict depends on it. Changing any part of the rubric text makes a new key, so stale verdicts can't leak through.
- **Rubrics are code (`RUBRICS`), with an integer scale normalised to [0, 1].** Built in: `correctness`, binary 0/1. Binary verdicts are more reliable from a judge than fine-grained scales, and they make Phase 6's agreement and kappa straightforward. The `Rubric` type supports any min..max scale.
- **The judge returns JSON `{"rationale", "score"}`, and the rationale comes first.** The parser tolerates code fences. An unparseable reply or an out-of-range score counts as a scorer error for that item, not as a 0.
- **`retry_wait_ms` on LLM spans means the wall time before the attempt that succeeded** (backoff, `Retry-After` waits and failed attempts). The read API derives `model_latency_ms = latency_ms - retry_wait_ms`, so latency comparisons reflect the model, not throttling. It's one nullable column (migration `0003`). The judge client measures the same split, including rate-limiter waits.
- **Phase 3 scoring joins dataset items to existing traces on a metadata key (`question_id`; the latest trace per item wins), and prints a report instead of storing scores.** Storing per-item scores belongs to Phase 4 experiments, which will link outputs to items directly.

## Phase 4

- **Experiments run in the arq worker, one job per experiment; items run concurrently inside the job (per-experiment `concurrency`, default 4, in threads because app code is synchronous).** One job per item would flood the queue and make per-experiment concurrency hard to bound.
- **Crash recovery uses a lease plus a reaper, not arq retries.**
  - A job works on an experiment only while it holds a 60 s lease in Postgres, renewed every 15 s.
  - Every item's progress is committed as it happens: pending → generated (output saved) → done | error.
  - The `resume_stalled` cron job runs every minute and at startup. It re-enqueues active experiments whose lease has expired.
  - The resumed job skips done items and only re-scores generated ones, so a crash never repeats a paid LLM call that already succeeded.
  - arq's own retry (`max_tries=1`) is off for this job. A hard-killed arq job only comes back after its timeout, which is hours for a long job.
  - **Verified live:** I SIGKILLed the worker during five real runs. All five resumed within a minute, and finished items were kept.
- **Two layers of retries with exponential backoff.** The LLM client retries 429/5xx (it honours `Retry-After`, up to 6 times). The runner then retries a failed item up to 3 attempts (2^n s backoff with jitter). An item that still fails is recorded as `error`, and `POST /v1/experiments/{id}/resume` gives errored items a fresh set of attempts.
- **Per-provider rate limiting: one limiter per `host/model` (or `host`) in the worker process (`PROVIDER_RPM`), shared by every experiment.** Groq's free tier limits tokens per minute per model, so the default budgets are 9 RPM for gpt-oss-20b and 7 RPM for allam-2-7b (about 750 tokens per call). Waiting on the limiter counts as `retry_wait_ms`, not model latency. The limiter lives in one process; several workers would need a Redis-backed limiter.
- **A daily-quota stop from the judge fails the experiment, and it can be resumed.** Generated outputs are kept, so a resume after the quota resets only re-scores.
- **Targets live in a registry in the worker (`sample_app`, plus `echo`, a deterministic stub for CI).** The API only accepts registered names. It never imports a path given by the caller, so the API can't be made to run arbitrary code.
- **Experiment runs don't emit traces.** The per-item row already stores output, tokens, cost, latency and retry wait. Tracing from the worker would need an API key per project for no new information.
- **Pinned to a dataset version (latest by default) at creation, one row per item.** Comparison pairs items by `item_key`, which is stable across versions. Only items that are done in both experiments count towards the deltas.
- **Comparison rules:**
  - An item regresses on a scorer if its score drops by more than `item_threshold` (default 0.1, so any pass→fail on a 0/1 judge).
  - A scorer is flagged when its paired mean drops by more than `threshold`.
  - The API returns cost, token, latency and output-length deltas.
  - It uses model latency (total minus rate-limit waits) as the latency to compare, so throttling doesn't show up as a slower model.
- **Judge verdict changes are flagged per item (`verdict_changed`) and counted per direction (pass→fail, fail→pass), separately from regressions.** This makes the judge's own behaviour visible across versions.
- **Possible judge verbosity bias, which must be tested in Phase 6 against human labels.**
  - In Phase 3, B was judged correct more often than A (0.950 vs 0.917) even though its answers are about 5× longer and its F1 is far lower. A lenient or length-biased judge would look like this.
  - Phase 6 must label the items where the A/B verdicts differ, plus a random sample of the rest, by hand.
  - It must report judge-vs-human agreement separately for short and long outputs.
  - Until then, judge scores aren't trusted on their own to pass a candidate whose output length changed a lot. The comparison shows the output-length delta next to every judged score for this reason.
- **Latency is measured inside the worker thread, and each experiment has its own thread pool sized to its `concurrency`.** The first version timed the call around `asyncio.to_thread` on the shared default pool. When Groq back-offs kept threads asleep for minutes, other items queued for a free thread and that queueing was counted as model latency (C read 11.4 s against a real ~180 ms). A slow experiment could also starve other experiments of threads. Runs from before the fix keep their scores, tokens and cost; latency comes from the clean `*-lat` runs.
- **Tests that share the live worker wait only for their own jobs.** The load test waits until no `ingest_batch` job is queued, not until the whole queue is idle, so real experiments running on the same worker don't fail it.
- **Phase 5 gate threshold: 0.05 on the paired mean of a scorer, above the measured run-to-run noise.**
  - Version A was run 4 times (3 with the judge). Largest paired difference between any two A runs: exact match 0.033 (2 of 60 items), F1 0.013, judged correctness 0.000. No A-vs-A comparison was flagged at 0.05.
  - 0.05 is 3 items of 60. The margin is wide for F1 and the judge and thin for exact match (1.5×), so the gate should block on F1 and the judge and report exact match without blocking on it.

## Phase 5

- **The gate is a command of the platform (`evalforge_api.cli gate`), not a separate script.** It runs a baseline and a candidate as ordinary experiments in the worker and decides from the same `compare` the UI uses, so CI and the UI can't disagree. It prints a Markdown report (CI appends it to the job summary).
- **Exit codes: 0 pass, 1 a blocking scorer regressed, 2 the gate couldn't decide.** Incomplete evidence is never a pass: a failed experiment, or any item missing a blocking score (an unrecorded response, a missing verdict), gives 2.
- **Gate rule (from the Phase 4 noise measurement): threshold 0.05 on the paired mean; F1 and judged correctness block; exact match is reported but never blocks.** "Drops by more than 0.05" is compared with a 1e-9 tolerance, because 57/60 − 1 is −0.050000000000000044 in floating point.
- **CI has no LLM keys, so the gate replays committed recordings.**
  - App outputs: `recordings.jsonl`, keyed by SHA-256 of the exact request (model, full messages including the retrieved context, temperature, max tokens, extra parameters). Any change to the prompt, retriever, corpus or model misses the recording and fails with a "re-record" message, rather than replaying a stale answer.
  - Judge verdicts: `judge_verdicts.jsonl` is imported into the judge cache. Without a key, the worker's judge is cache-only (`CacheOnlyBackend`); an output without a recorded verdict is a scorer error, so the gate errors rather than passes.
  - `make gate-record` (local, with keys) re-records outputs for A, B and C and their verdicts. A fixture test checks, offline, that the recordings and verdicts cover every item for every version.
- **What replay can't catch:** drift in the live model or provider, and live latency and cost. Those need periodic re-recording or a scheduled live run with keys, which CI deliberately doesn't have.
- **`RELEASE_VERSION` in `sample_app/versions.py` is what a commit ships; the baseline is pinned to A (`GATE_BASELINE`).** Switching the release to B is a one-line change, and CI's `eval-gate` job blocks it.
- **The gate is its own CI job (`eval-gate`), in parallel with the tests,** so a quality regression shows up as its own red check, separate from a code failure.
