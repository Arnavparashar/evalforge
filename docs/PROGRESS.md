# Progress

## Phase 0: Scaffold

- [x] Monorepo layout: `api/`, `worker/`, `web/`, `sdk/`, `sample_app/`, `docs/`
- [x] Backend: FastAPI app with `/health` (checks Postgres + Redis), settings, JSON logging, async SQLAlchemy
- [x] Alembic configured (async), baseline migration `0001`
- [x] Worker: arq worker with a `ping` job and `--check` health check
- [x] Web: Next.js + TypeScript + Tailwind, `/api/health`, home page showing backend status
- [x] `docker-compose.yml`: postgres, redis, api, worker, web, each with a health check
- [x] `.env.example`, `.gitignore`, `Makefile` (up/down/test/lint/migrate/seed)
- [x] GitHub Actions: ruff lint + `make up` + `make test`
- [x] `make up` all healthy locally (verified from a clean volume)
- [x] `make test` passes locally (4 passed), `make lint` clean
- [x] CI green on a push: https://github.com/Arnavparashar/owl_eval/actions/runs/48089685206
