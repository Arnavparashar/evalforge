COMPOSE := docker compose
BACKEND_RUN := $(COMPOSE) run --rm --no-deps api sh -c
# Commands below run from /app (repo root inside the image); the image workdir is /app/api.

.PHONY: up down test lint migrate seed logs apikey load-traces sample-app dataset score experiment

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

PROJECT ?= demo
apikey: .env  ## Create project $(PROJECT) if needed and print a new API key for it
	$(COMPOSE) run --rm --no-deps api python -m evalforge_api.cli create-key --project $(PROJECT)

KEY ?= $(EVALFORGE_API_KEY)
N ?= 1000
load-traces: .env  ## Send N traces through the SDK twice-safe: make load-traces KEY=ef_...
	@$(COMPOSE) run --rm --no-deps -e EVALFORGE_API_KEY=$(KEY) -e EVALFORGE_BASE_URL=http://api:8000 api sh -c "cd .. && python sdk/examples/load_traces.py --n $(N)"

VERSION ?= A
LIMIT ?=
sample-app: .env  ## Run sample app version $(VERSION) over the dataset: make sample-app VERSION=B KEY=ef_...
	@$(COMPOSE) run --rm --no-deps -e EVALFORGE_API_KEY=$(KEY) -e EVALFORGE_BASE_URL=http://api:8000 api sh -c "cd .. && python -m sample_app.run --version $(VERSION) $(if $(LIMIT),--limit $(LIMIT))"

dataset: .env  ## Import the 60-question SQuAD subset as dataset squad-subset in project sample-app
	$(COMPOSE) run --rm --no-deps api sh -c "cd .. && python -m evalforge_api.cli import-dataset --project sample-app --name squad-subset --file sample_app/data/squad_subset/dataset.jsonl --format jsonl --mode replace"

SCORERS ?= f1,exact_match,judge:correctness
score: .env  ## Score version $(VERSION)'s traces: make score VERSION=B SCORERS=f1,judge:correctness LIMIT=
	$(COMPOSE) run --rm --no-deps api sh -c "cd .. && python -m evalforge_api.cli score --project sample-app --dataset squad-subset --app-version $(VERSION) --scorers $(SCORERS) $(if $(LIMIT),--limit $(LIMIT)) $(if $(OUT),--out $(OUT))"

NAME ?= $(VERSION)
EXP_SCORERS ?= f1,exact_match,judge:correctness
experiment: .env  ## Run squad-subset through sample app $(VERSION) in the worker: make experiment VERSION=B NAME=B-1
	$(COMPOSE) run --rm --no-deps api sh -c "cd .. && python -m evalforge_api.cli experiment --project sample-app --dataset squad-subset --name $(NAME) --config '{\"version\": \"$(VERSION)\"}' --scorers $(EXP_SCORERS) --wait"

seed:  ## Load demo data (implemented in Phase 7)
	@echo "seed: nothing to seed yet (demo data arrives in Phase 7)"

logs:
	$(COMPOSE) logs -f
