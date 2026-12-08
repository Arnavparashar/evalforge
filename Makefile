COMPOSE := docker compose
BACKEND_RUN := $(COMPOSE) run --rm --no-deps api sh -c
# Commands below run from /app (repo root inside the image); the image workdir is /app/api.

.PHONY: up down test lint migrate seed logs

.env:
	$(file >$@,$(file <.env.example))
	@echo "created .env from .env.example"

up: .env  ## Build and start every service, waiting until all are healthy
	$(COMPOSE) up -d --build --wait

down:  ## Stop services (data volume is kept; `docker compose down -v` wipes it)
	$(COMPOSE) down

test: .env  ## Run backend tests against the running stack (run `make up` first)
	$(BACKEND_RUN) "cd .. && pytest -p no:cacheprovider"

lint:
	$(BACKEND_RUN) "cd .. && ruff check --no-cache . && ruff format --no-cache --check ."

migrate: .env  ## Apply database migrations
	$(COMPOSE) run --rm --no-deps api alembic upgrade head

seed:  ## Load demo data (implemented in Phase 7)
	@echo "seed: nothing to seed yet (demo data arrives in Phase 7)"

logs:
	$(COMPOSE) logs -f
