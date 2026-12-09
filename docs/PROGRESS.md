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
