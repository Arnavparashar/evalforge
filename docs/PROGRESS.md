# Progress

## Phase 0: Scaffold (done)

- [x] Monorepo layout, compose stack with health checks, Makefile, CI, uv lockfile
- [x] CI green: https://github.com/Arnavparashar/owl_eval/actions/runs/48089685206

## Phase 1: Ingestion and traces (done)

- [x] Schema + migration `0002`: projects, api_keys (hash only), traces, spans
- [x] Project-scoped API keys: generate via CLI (`make apikey`), store SHA-256 only, revoke
- [x] `POST /v1/ingest`: Bearer key required (401 otherwise), validates batch, enqueues to arq (202)
- [x] Worker `ingest_batch`: writes to Postgres with `ON CONFLICT DO NOTHING` (idempotent), retries on DB errors
- [x] Read API: `GET /v1/projects`, `GET /v1/projects/current`, `GET /v1/traces` (paginated), `GET /v1/traces/{id}`
- [x] SDK: `trace()` / `span()` context managers, `@observe` decorator (sync + async), input/output/model/tokens/cost/latency/errors
- [x] SDK export: background thread, batching, client-generated IDs, key from `EVALFORGE_API_KEY`
- [x] SDK resilience: never raises into or blocks the host; bounded queue (drop oldest + warning), retry with backoff
- [x] SDK `flush(timeout_s)`; exit-hook wait configurable (`EVALFORGE_SHUTDOWN_TIMEOUT_S`, default 5 s); test: 500 traces from a short-lived script all arrive
- [x] Thread context propagation: `ContextThreadPoolExecutor`, `submit`, `wrap` (tests for pool, map, plain threads)
- [x] Web: paginated trace list, trace detail with span tree
- [x] Load script: 1,000 traces, run twice, exactly 1,000 in the DB (verified: demo project has 1000 traces, 2000 spans)
- [x] Tests: auth (401), validation (422), idempotent writes, read API, SDK unit tests incl. API-down, e2e 1,000×2

## Phase 2: App under test, with known-bad versions (done)

- [x] SQuAD v1.1 subset in `sample_app/data` (60 questions, 229-paragraph corpus), README with attribution and CC BY-SA 4.0
- [x] OpenAI-compatible provider client (`LLM_BASE_URL` / `LLM_API_KEY`), retries on 429/5xx
- [x] BM25 retrieval (no embeddings), temperature 0, seed 0
- [x] Versions A (baseline), B (grounding removed), C (weaker model), selected by config
- [x] Every trace carries `app_version`, `model`, `prompt_template_hash` metadata
- [x] Instrumented with the SDK: `rag_qa` trace with `retrieve` and `generate` spans (tokens, cost)
- [x] Tests: unit (versions, BM25, metrics, client, metadata) and e2e (A/B/C traces land in the platform)
- [x] CI: `actions/checkout@v5`
- [x] All three versions run end to end against Groq; 180 traces delivered, 0 dropped

Results (60 questions, 2026-12-09):

| Version | Model | EM | F1 | BM25 hit@3 | Mean answer words |
|---|---|---|---|---|---|
| A | gpt-oss-20b | 0.617 | 0.779 | 0.95 | 5.1 |
| B | gpt-oss-20b (grounding removed) | 0.083 | 0.333 | 0.95 | 25.4 |
| C | allam-2-7b | 0.400 | 0.487 | 0.95 | 4.2 |

## Phase 3: Datasets and scorers (done)

- [x] Schema + migration `0003`: datasets, dataset_versions (immutable), dataset_items, judge_cache, `spans.retry_wait_ms`
- [x] Dataset API: create, list (paginated), versions, items per version (paginated), add items, CSV/JSON/JSONL upload, add from trace
- [x] Web: dataset list + create, dataset detail (versions, items, upload), "Add to dataset" on the trace page
- [x] CLI: `import-dataset`, `score`; `make dataset` imports the SQuAD subset (60 items)
- [x] Code scorers: exact match, contains, regex, JSON-schema valid, numeric tolerance, SQuAD F1
- [x] LLM judge: configurable rubric (scale, instructions), score + rationale, cache keyed by SHA-256 of (rubric, input, output, expected, judge model)
- [x] Judge on Gemini (`gemini-3.5-flash-lite`, free tier 15 RPM / 500 RPD) via the OpenAI-compatible endpoint; client-side RPM limiter; judge/app model-family guard
- [x] `retry_wait_ms` recorded per LLM span (SDK, sample app client, API), `model_latency_ms` in the read API and UI
- [x] Tests: scorer unit tests, judge tests (mock endpoint, cache, rate limiter, family guard), dataset API, scoring e2e
- [x] Judge scored 10 version-A outputs; rerun served all 10 from cache (0 calls)
- [x] B scored with F1 and judged correctness (60 items); A scored the same way for reference
- [x] Live check of `retry_wait_ms`: 15 allam-2-7b calls, mean span latency 4,050 ms = 3,889 ms rate-limit wait + 161 ms model

Results (60 questions, judge `gemini-3.5-flash-lite`, 2026-12-09):

| Version | EM | F1 | Judged correctness | F1 < 0.5 but judged correct |
|---|---|---|---|---|
| A | 0.617 | 0.779 | 0.917 (55/60) | 7 |
| B | 0.083 | 0.333 | 0.950 (57/60) | 45 |

Paired by question: F1 B−A = −0.446; correctness B−A = +0.033 (A✓B✓ 55, A✓B✗ 0, A✗B✓ 2, both ✗ 3).
Judge cache: A×10 first run 10 calls; identical rerun 0 calls, 10 hits (4 s). The A×60 run reused those 10 plus 1 more cached verdict (49 calls, 11 hits).
