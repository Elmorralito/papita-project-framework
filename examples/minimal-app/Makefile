.DEFAULT_GOAL := help
SHELL := /usr/bin/env bash
.SHELLFLAGS := -euo pipefail -c

CHART := deploy/chart

.PHONY: help up down logs test lint requirements vendor-chart helm-check deploy-plan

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

vendor-chart: ## Vendor papita-app-lib v0.1.0 into the chart
	scripts/vendor-chart.sh

helm-check: ## Lint and render every values overlay
	helm lint $(CHART)
	@for overlay in "" dev preprod prod; do \
	  args=(-f $(CHART)/values.yaml); \
	  if [[ -n "$$overlay" ]]; then args+=(-f $(CHART)/values.$$overlay.yaml); fi; \
	  if [[ -f $(CHART)/values.$$overlay.image.yaml ]]; then args+=(-f $(CHART)/values.$$overlay.image.yaml); fi; \
	  helm template minimal-app $(CHART) "$${args[@]}" > /dev/null && echo "render $${overlay:-base}: ok"; \
	done

deploy-plan: ## Plan a guarded lab deploy (read-only)
	deploy/scripts/papita-deploy.sh plan
