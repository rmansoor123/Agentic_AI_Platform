.PHONY: env up down test ci lint unit integration trace scan
COMPOSE = docker compose
TEST_ENV = PORT_POSTGRES=18532 PORT_IDENTITY=18101 PORT_OTEL_HEALTH=18233
TEST = $(TEST_ENV) docker compose -p agent-platform-test

env:            ## create .env with fresh local secrets if missing
	uv run python scripts/gen_env.py
up: env         ## start the stack and wait until healthy
	$(COMPOSE) up -d --build
	uv run python scripts/wait_healthy.py 18133 $(COMPOSE)
down:           ## stop the stack, keep data
	$(COMPOSE) down
lint:
	uv run ruff check . && uv run ruff format --check . && uv run mypy libs services/identity-service
unit:
	uv run pytest tests/unit --cov=libs --cov-fail-under=70 -q
integration: env ## disposable stack on its own ports and volumes
	$(TEST) up -d --build && $(TEST_ENV) uv run python scripts/wait_healthy.py 18233 docker compose -p agent-platform-test \
	  && $(TEST_ENV) uv run --env-file .env pytest tests/integration -q; s=$$?; $(TEST) down -v; exit $$s
test: unit integration
trace:
	uv run python scripts/traceability.py
scan:
	docker run --rm -v "$(CURDIR):/repo:ro" ghcr.io/gitleaks/gitleaks:v8.21.2 git /repo --redact --no-banner
	uv run pip-audit
ci: lint unit integration scan
	uv run python scripts/traceability.py --check
