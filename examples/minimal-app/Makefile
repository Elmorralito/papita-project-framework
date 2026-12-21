.DEFAULT_GOAL := help
SHELL := /usr/bin/env bash
.SHELLFLAGS := -euo pipefail -c

.PHONY: help up down logs test lint requirements compose-check

help: ## List the targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-14s %s\n", $$1, $$2}'

up: ## Build and start the local stack (needs .env)
	@test -f .env || { echo "cp .env.example .env and fill it in first" >&2; exit 1; }
	docker compose up --build --detach
	docker compose ps

down: ## Stop the local stack (keeps the volumes)
	docker compose down

logs: ## Follow the local stack logs
	docker compose logs --follow

test: ## Backend tests
	cd backend && poetry run pytest

lint: ## Backend lint and types
	cd backend && poetry run ruff check . && poetry run ruff format --check . && poetry run mypy

requirements: ## Re-export backend/requirements/ after poetry lock
	scripts/export-requirements.sh
compose-check: ## Check the Compose-on-Proxmox contract
	papita compose check
