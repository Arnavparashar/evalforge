# Decisions

One line each: what, and why.

## Phase 0

- **Name: Evalforge.** The brief left `<project-name>` open; short and descriptive. Rename is a search-and-replace.
- **One backend image for api and worker** (`api/Dockerfile`). The worker needs the same models and settings; one image means one build and no version drift between them.
- **Shared persistence code lives in `evalforge_api`; `evalforge_worker` depends on it.** Simplest way to share models without a third package.
- **uv workspace (`api`, `worker`) with one committed `uv.lock`, uv pinned to 0.13.13.** It makes installs reproducible. The Docker build uses `uv sync --frozen` with a cached deps layer, and CI runs `uv lock --check` plus lint from the same lock (so the ruff version lives in one place). The host doesn't need uv: regenerate the lock with `docker run --rm -v "$PWD:/src" -w /src python:3.12-slim sh -c "pip install uv==0.13.13 && uv lock"`.
- **`pyproject.toml` ranges stay bounded by major version; `uv.lock` holds the exact pins.** The ranges say what's compatible and the lock says what's installed.
- **The api container runs `alembic upgrade head` before starting.** Without that step, `make up` would start with an unmigrated schema. It's fine for a single replica; with several replicas, use a one-shot migrate job.
- **Tests run inside the backend container against the live compose stack** (`make test`). The same command works locally and in CI, and the e2e tests hit the real api, worker, Postgres and Redis.
- **Dev dependencies (pytest, ruff) ship in the backend image.** It's a local and CI image; a slim production target can come later if it's needed.
- **JSON logging with the stdlib (`log_config.py`) instead of structlog.** It's about 30 lines and adds no dependency.
- **Postgres and Redis aren't published to host ports.** That avoids clashing with local installs, and nothing on the host needs them yet.
- **`.env` is created with make's built-in `$(file ...)` function.** Make on Windows may run recipes in cmd, which has no `cp`; the built-in needs no shell.
- **Next.js 16 (latest from `create-next-app`) with `output: "standalone"`.** It gives a small runtime image. Geist Google fonts are removed so the build makes no font fetch.
- **The web health check (`/api/health`) doesn't depend on the API.** A web container that's alive shouldn't report unhealthy because of a backend outage; compose ordering already waits for the api.
