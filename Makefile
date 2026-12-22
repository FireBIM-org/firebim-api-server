.PHONY: help install dev test test-db test-db-down lint format openapi dev-up up-build docker-down docker-build logs migrate

# The tests' throwaway PostgreSQL (the major version staging and production run). The tests empty its database.
TEST_DB_CONTAINER := firebim-test-postgres
TEST_DB_PORT ?= 55432
TEST_POSTGRES_URL ?= postgresql://postgres:test@localhost:$(TEST_DB_PORT)/test

help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-20s\033[0m %s\n", $$1, $$2}'

install: ## Install all dependencies (including dev and worker groups)
	uv sync --all-groups

dev: ## Run the API dev server with auto-reload
	uv run fastapi dev app/main.py

test: test-db ## Run tests with coverage, on the throwaway PostgreSQL
	TEST_POSTGRES_URL=$(TEST_POSTGRES_URL) uv run pytest tests/ --cov=app --cov-report=term-missing

test-db: ## Start the tests' throwaway PostgreSQL in Docker (kept between runs)
	@docker start $(TEST_DB_CONTAINER) >/dev/null 2>&1 || docker run -d --name $(TEST_DB_CONTAINER) \
		-e POSTGRES_PASSWORD=test -e POSTGRES_DB=test -p $(TEST_DB_PORT):5432 postgres:16-alpine >/dev/null
	@# Over TCP: during its first start the image runs a temporary server on the socket only.
	@until docker exec $(TEST_DB_CONTAINER) pg_isready -q -h 127.0.0.1 -U postgres -d test; do sleep 1; done

test-db-down: ## Remove the tests' PostgreSQL container
	docker rm -f $(TEST_DB_CONTAINER)

lint: ## Check code with ruff
	uv run ruff check .

format: ## Format and auto-fix code with ruff
	uv run ruff format .
	uv run ruff check --fix .

openapi: ## Generate openapi.json from the app
	uv run python scripts/generate_openapi.py

up-build: ## Start all services with build
	docker compose up -d --build

dev-up: ## Start all services with docker compose
	docker compose up -d

docker-down: ## Stop all services
	docker compose down

docker-build: ## Rebuild API and worker images
	docker compose build api celery-worker

logs: ## Tail logs for the API service (override SERVICE= for others)
	docker compose logs -f $(or $(SERVICE),api)

migrate: ## Run alembic database migrations
	uv run alembic upgrade head
