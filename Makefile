SHELL := /bin/bash
PYTHON ?= python3

.PHONY: help env up demo replay seed rotate-key logs down reset test config

help:
	@grep -E "^[a-z]+:.*##" Makefile | sed -E "s/:.*## /\t/"

env: ## create .env with random keys
	@bash scripts/init_env.sh

up: env ## build and start the whole stack on http://127.0.0.1:8100
	docker compose up -d --build --wait

demo: ## the whole story on made up data
	docker compose run --rm demo

replay: ## recompute every stored decision and compare
	@docker compose exec -T parallax parallax replay

seed: ## refresh the made up market data
	docker compose run --rm seed-market

rotate-key: ## replace the signing key, keeping old records verifiable
	@bash scripts/rotate_signing_key.sh

logs: ## follow the logs
	docker compose logs -f

down: ## stop, keeping the data
	docker compose down

reset: ## stop and delete all data
	docker compose down -v

test: ## unit tests of the decision service
	cd decision && $(PYTHON) -m pytest

config: env ## check the compose file
	docker compose config -q
