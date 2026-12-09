# Backend image shared by the `api` and `worker` services. Build context: repository root.
# Dependencies come from uv.lock (`--frozen`): builds are reproducible and fail if the lock is stale.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_NO_CACHE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

# Third-party dependencies first, so source edits don't invalidate this layer.
COPY pyproject.toml uv.lock ./
COPY api/pyproject.toml api/pyproject.toml
COPY worker/pyproject.toml worker/pyproject.toml
COPY sdk/pyproject.toml sdk/pyproject.toml
COPY sample_app/pyproject.toml sample_app/pyproject.toml
RUN uv sync --frozen --all-packages --all-extras --no-install-workspace

# Then the workspace packages themselves (non-editable: the image doesn't depend on mounts).
COPY api api
COPY worker worker
COPY sdk sdk
COPY sample_app sample_app
RUN uv sync --frozen --all-packages --all-extras --no-editable

RUN useradd --create-home --uid 10001 app
USER app

EXPOSE 8000
WORKDIR /app/api
CMD ["sh", "-c", "alembic upgrade head && uvicorn evalforge_api.main:app --host 0.0.0.0 --port 8000 --no-access-log"]
