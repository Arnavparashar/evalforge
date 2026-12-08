# Progress

## Phase 0: Scaffold (done)

- [x] Monorepo layout, compose stack with health checks, Makefile, CI, uv lockfile
- [x] CI green: https://github.com/Arnavparashar/owl_eval/actions/runs/48089685206

## Phase 1: Ingestion and traces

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
