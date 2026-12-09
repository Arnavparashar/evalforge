# Evalforge

An eval-first platform for LLM applications: dataset → experiment → scores → side-by-side comparison → CI release gate.

> Work in progress. See [docs/PROGRESS.md](docs/PROGRESS.md) and [docs/DECISIONS.md](docs/DECISIONS.md). A full README arrives in Phase 7.

## Quickstart

Requires Docker (with Compose v2) and GNU make.

```sh
make up      # build and start postgres, redis, api, worker, web; waits until all are healthy
make test    # backend tests (unit + end-to-end) against the running stack
make lint    # ruff
make down
```

Send traces:

```sh
make apikey PROJECT=demo          # prints a project-scoped key once (only its hash is stored)
make load-traces KEY=ef_...       # 1,000 traces via the SDK; run it twice, still 1,000
```

Then open http://localhost:3000/traces.

Instrument your own code with the SDK (`sdk/`, zero dependencies):

```python
import evalforge  # reads EVALFORGE_API_KEY and EVALFORGE_BASE_URL

@evalforge.observe
def answer(question: str) -> str:
    with evalforge.span("generate", kind="llm", model="gpt-4o-mini") as s:
        text = "..."
        s.update(output=text, prompt_tokens=120, completion_tokens=30, cost_usd=0.00004)
    return text
```

The SDK never raises into or blocks your code. If the API is down it buffers, retries with backoff, and drops the oldest records when its queue is full.

- Short-lived scripts: call `evalforge.flush(timeout_s=10)` before exiting. An exit hook also waits up to `EVALFORGE_SHUTDOWN_TIMEOUT_S` (default 5 s).
- Thread pools: use `evalforge.ContextThreadPoolExecutor` (or `evalforge.submit(pool, fn, ...)` / `evalforge.wrap(fn)`), so work in threads nests under the current span.

- API health: http://localhost:8000/health
- Web: http://localhost:3000

## Layout

| Path | What |
|---|---|
| `api/` | FastAPI service, shared settings/logging/DB layer, Alembic migrations |
| `worker/` | arq background workers (same image as the api) |
| `web/` | Next.js + TypeScript + Tailwind UI |
| `sdk/` | Python tracing SDK |
| `sample_app/` | RAG app under test: versions A/B/C over a SQuAD subset ([README](sample_app/README.md)) |
| `docs/` | Progress checklist and decision log |
