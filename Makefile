-include .env
export

.PHONY: up
up: ## Start the API, its database and Redis with Docker.
	docker compose up --build --wait

.PHONY: down
down: ## Stop them.
	docker compose down

.PHONY: install
install: ## Install what the project needs.
	uv sync

.PHONY: run
run: ## Run the API without Docker.
	uv run alembic upgrade head && uv run python -m src.main

.PHONY: test-database
test-database: ## Make the database of the tests, in the Postgres of `make up`.
	docker compose exec db createdb -U postgres gestao_test || true
	POSTGRES_DATABASE=gestao_test uv run alembic upgrade head

.PHONY: check
check: ## Format, lint and test. The first time, run `make test-database` before.
	uv run ruff format --check . && uv run ruff check . && uv run pytest --cov

.PHONY: evals
evals: ## Measure how well the model reads. It spends credits of the AI.
	uv run python -m evals.run && uv run python -m evals.run --as image

.PHONY: revision
revision: ## Make a migration with what changed in the models: make revision MESSAGE="..."
	uv run alembic revision --autogenerate -m "$(MESSAGE)"

.PHONY: requirements
requirements: ## Write requirements.txt, which Docker and Vercel use, from uv.lock.
	uv export --no-dev --no-hashes --no-header -q -o requirements.txt

.DEFAULT_GOAL := help
help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' Makefile | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-15s\033[0m %s\n", $$1, $$2}'
