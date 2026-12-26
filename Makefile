.PHONY: env up down test ci lint unit integration trace scan scan-image seed policy eval demo-m1 demo-m2 demo-m3 scan-pii trust-demo release-deposit gate redteam retrieval onboard gate-stack gate-ci gate-retrieval gate-down demo-m4 demo-m5 demo-m6 demo-m7 demo-m8 operate-demo pack dashboards validate
COMPOSE = docker compose
# Compose does not notice edits to mounted config files, so their hash is part of the environment.
export CONFIG_SHA := $(shell find deploy policies packs/*/policies -type f | sort | xargs cat | shasum | cut -c1-12)
TEST_ENV = STACK=agent-platform-test PORT_POSTGRES=18532 PORT_IDENTITY=18101 PORT_OTEL_HEALTH=18233 PORT_REGISTRY=18102 PORT_APPROVAL=18104 PORT_MCP=18105 PORT_GUARDRAIL=18106 PORT_MODEL=18107 PORT_CONTEXT=18108 PORT_CHANNEL=18100 PORT_RUNTIME=18109 PORT_EVAL=18110 PORT_KNOWLEDGE=18111 PORT_MEMORY=18112 PORT_TEMPORAL=18134 PORT_AUDIT=18113 PORT_POLICY=18103 PORT_LANGFUSE=18130 PORT_FINOPS=18114 PORT_PROMETHEUS=18115 PORT_GRAFANA=18116 PORT_PROVISIONING=18117
TEST = $(TEST_ENV) docker compose -p agent-platform-test

env:            ## create .env with fresh local secrets if missing
	uv run python scripts/gen_env.py
up: env         ## start the stack and wait until healthy
	$(COMPOSE) up -d --build
	uv run python scripts/wait_healthy.py 18133 $(COMPOSE)
down:           ## stop the stack, keep data
	$(COMPOSE) down
lint:
	PYTHONPATH=libs uv run python scripts/neutral.py
	uv run ruff check . && uv run ruff format --check . && uv run mypy libs services/identity-service services/registry-service services/policy-service services/approval-service services/mcp-gateway services/guardrail-service services/model-gateway services/context-service services/agent-runtime services/channel-gateway services/eval-service services/knowledge-service services/memory-service services/workflow-worker services/audit-service services/finops-service services/provisioning-service services/sandbox-tools packs/merchant
seed:           ## load the merchant pack and SCN-BAKERY; safe to repeat
	$(COMPOSE) run --rm seed
eval:           ## the regression set against the running stack; AGENTS picks which agents
	uv run python scripts/eval.py $(or $(AGENTS),merchant-support)
gate:           ## the release check on every dataset: make gate [AGENT=…] [PROMPT=deposit_explainer=support-deposit@14]
	uv run python scripts/gate.py $(or $(AGENT),merchant-support) $(addprefix --prompt ,$(PROMPT)) $(GATE_ARGS)
gate-stack: env  ## the disposable stack, for CI
	$(TEST) up -d --build && $(TEST_ENV) uv run python scripts/wait_healthy.py 18233 docker compose -p agent-platform-test && $(TEST) run --rm seed
gate-ci:
	mkdir -p reports && $(TEST_ENV) uv run python scripts/gate.py merchant-support --out reports/gate.json
gate-retrieval:
	$(TEST_ENV) uv run python scripts/retrieval.py
gate-down:
	$(TEST) down -v
redteam:        ## promptfoo attacks the agent in service: make redteam [AGENT=…]
	uv run python scripts/redteam.py $(or $(AGENT),merchant-support)
retrieval:      ## recall and precision of search, with and without splitting the question
	uv run python scripts/retrieval.py
onboard:        ## benchmark a model and put it in the catalog if it passes: make onboard MODEL=…
	uv run python scripts/onboard.py $(MODEL)
demo-m1: up seed ## start, reset the demo data, print where to look
	@echo "Device and chat:  http://localhost:18000/demo/"
	@echo "Traces:           http://localhost:18030  (admin@demo.example, LANGFUSE_UI_PASSWORD in .env)"
demo-m2: up seed ## start, reset the demo data, print where to look
	@echo "Device and chat:  http://localhost:18000/demo/   (steps: README.md)"
	@echo "Traces:           http://localhost:18030  (admin@demo.example, LANGFUSE_UI_PASSWORD in .env)"
demo-m3: up seed ## start, try the protections, scan every store, reset the demo data, print where to look
	$(MAKE) scan-pii trust-demo seed
	@echo "Device and chat:  http://localhost:18000/demo/   (steps: README.md)"
	@echo "Risk reviewer:    http://localhost:18000/demo/review.html"
	@echo "Traces:           http://localhost:18030  (admin@demo.example, LANGFUSE_UI_PASSWORD in .env)"
demo-m4: up seed ## start, simulate Maria, attack the agent, show prompt 14 blocked and 14.1 passing, print where to look
	uv run python scripts/simulate.py
	! uv run python scripts/gate.py merchant-support --prompt deposit_explainer=support-deposit@14 --datasets support-regression@latest --skip-red-team
	uv run python scripts/gate.py merchant-support --prompt deposit_explainer=support-deposit@14.1 --datasets support-regression@latest
	$(MAKE) seed
	@echo "Agent versions:   http://localhost:18000/demo/agent.html   (scorecards appear after a full \`make gate\`)"
	@echo "Red-team report:  reports/redteam/<version>/report.html"
	@echo "Device and chat:  http://localhost:18000/demo/   (steps: README.md)"
demo-m5: up seed ## start, cause five kinds of trouble, reset the demo data, print where to look
	$(MAKE) operate-demo seed
	@echo "Portal:           http://localhost:18000/demo/portfolio.html   (steps: README.md)"
	@echo "Dashboards:       http://localhost:18016  (admin, GRAFANA_PASSWORD in .env)"
	@echo "Device and chat:  http://localhost:18000/demo/"
demo-m6: up seed ## start, make agents from files and from nothing, print where to look
	PYTHONPATH=libs:. uv run --env-file .env python -m scripts.demo_m6
	@echo "Portal:           http://localhost:18000/demo/home.html   (steps: README.md)"
demo-m7: up seed ## start, make an agent in the builder, run the four sample agents, print where to look
	PYTHONPATH=libs:. uv run --env-file .env python -m scripts.demo_m7
	@echo "Builder:          http://localhost:18000/demo/builder.html   (steps: README.md)"
	@echo "Portal:           http://localhost:18000/demo/home.html"
pack:            ## make pack ACTION=install PACK=merchant ORG=org_beta (also check, upgrade, uninstall)
	PYTHONPATH=libs:. uv run --env-file .env python -m scripts.pack $(or $(ACTION),install) $(or $(PACK),merchant) --org $(or $(ORG),org_beta)
demo-m8: up seed ## start, install the pack for a second organization in the EU, show that nothing crosses over
	PYTHONPATH=libs:. uv run --env-file .env python -m scripts.demo_m8
	@echo "Packs:            http://localhost:18000/demo/packs.html   (steps: README.md)"
operate-demo:    ## a bad release, a spent budget, a switched-off tool and an outage on the running stack
	PYTHONPATH=libs:. uv run --env-file .env python scripts/operate_demo.py
validate:        ## check an agent definition: make validate FILE=packs/merchant/agents/merchant-support.yaml
	uv run python scripts/agent.py validate $(FILE)
dashboards:      ## write the Grafana dashboards again after editing scripts/dashboards.py
	uv run python scripts/dashboards.py
trust-demo:      ## try to break the rules on the running stack, one line per attempt
	PYTHONPATH=libs:. uv run --env-file .env python scripts/trust_demo.py
scan-pii:        ## send made-up private numbers through the running stack, then look for them everywhere
	PYTHONPATH=libs uv run --env-file .env python scripts/scan_pii.py
release-deposit: ## play the risk team: make release-deposit CASE=CASE-XXXXXXXX
	uv run python scripts/release_deposit.py $(CASE)
policy:
	docker run --rm -v "$(CURDIR)/policies/platform:/p:ro" -v "$(CURDIR)/packs/merchant/policies:/m:ro" openpolicyagent/opa:1.0.0-static test /p /m -v
unit:
	uv run pytest tests/unit --cov=libs --cov-fail-under=70 -q
integration: env ## disposable stack on its own ports and volumes
	$(TEST) up -d --build && $(TEST_ENV) uv run python scripts/wait_healthy.py 18233 docker compose -p agent-platform-test \
	  && $(TEST) run --rm seed && $(TEST) run --rm seed \
	  && $(TEST_ENV) uv run --env-file .env pytest tests/integration -q; s=$$?; $(TEST) down -v; exit $$s
test: unit integration
trace:
	uv run python scripts/traceability.py
scan:
	docker run --rm -v "$(CURDIR):/repo:ro" ghcr.io/gitleaks/gitleaks:v8.21.2 git /repo --redact --no-banner
	uv run pip-audit
scan-image:     ## critical, fixable vulnerabilities fail; the volume caches the scanner database
	docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v agent-platform-trivy:/root/.cache \
	  aquasec/trivy:0.58.1 image --severity CRITICAL --ignore-unfixed --exit-code 1 --quiet agent-platform:dev
ci: lint policy unit scan integration
	uv run python scripts/traceability.py --check
