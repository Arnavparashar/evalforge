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
