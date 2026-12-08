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

- API health: http://localhost:8000/health
- Web: http://localhost:3000

## Layout

| Path | What |
|---|---|
| `api/` | FastAPI service, shared settings/logging/DB layer, Alembic migrations |
| `worker/` | arq background workers (same image as the api) |
| `web/` | Next.js + TypeScript + Tailwind UI |
| `sdk/` | Python tracing SDK |
| `sample_app/` | RAG app under test |
| `docs/` | Progress checklist and decision log |
