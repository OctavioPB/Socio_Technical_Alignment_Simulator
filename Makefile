SHELL := bash
.SHELLFLAGS := -euo pipefail -c

.PHONY: help install dev dev-down dev-logs test test-python test-graph test-web lint lint-python \
        lint-web typecheck graph-migrate graph-seed validate validate-gate dag-test kafka-events \
        telemetry-logs deploy-staging deploy-prod k8s-apply k8s-diff helm-lint load-test load-test-graph pii-audit \
        bundle-analyze

PYTHON ?= python
PY_SRC := apps/api simulation pipelines validation

# ─── Default target ────────────────────────────────────────────────────────────
help:
	@echo "STAS — Socio-Technical Alignment Simulator"
	@echo ""
	@echo "Setup:"
	@echo "  make install         Install Python (editable, dev extras) and web dependencies"
	@echo ""
	@echo "Local stack (Docker Compose):"
	@echo "  make dev             Start the full stack"
	@echo "  make dev-down        Stop containers and delete volumes"
	@echo "  make dev-logs        Tail logs from all services"
	@echo "  make graph-seed      Apply migrations and seed Neo4j with demo data"
	@echo ""
	@echo "Quality (runs on the host, same as CI):"
	@echo "  make test            Python tests (Neo4j tests skip without NEO4J_URI)"
	@echo "  make test-graph      Python tests against Neo4j (needs NEO4J_URI)"
	@echo "  make test-web        Web unit tests (vitest)"
	@echo "  make lint            ruff + next lint"
	@echo "  make typecheck       TypeScript type check"
	@echo ""
	@echo "Validation (ADR-019):"
	@echo "  make validate        Synthetic backtest report -> validation-reports/"
	@echo "  make validate-gate   Release gate: current engine vs committed baseline"
	@echo ""
	@echo "Pipelines:"
	@echo "  make dag-test        Run Airflow DAGs with 'airflow dags test'"
	@echo "  make kafka-events    Produce synthetic telemetry events to Kafka"
	@echo ""
	@echo "Deployment:"
	@echo "  make deploy-staging VERSION=x.y.z   Build, push, deploy to staging"
	@echo "  make deploy-prod    VERSION=x.y.z   Deploy to production (asks to confirm)"
	@echo "  make k8s-diff                       Diff manifests against the live cluster"
	@echo "  make helm-lint                      Lint the Helm chart"
	@echo ""
	@echo "Performance + security:"
	@echo "  make load-test                      k6 load test (50 VUs)"
	@echo "  make load-test-graph                k6: /graph latency under 10 simulations (ADR-014)"
	@echo "  make pii-audit ARGS='--log-dir /var/log/stas'   PII scan"
	@echo "  make bundle-analyze                 Next.js bundle report"

# ─── Setup ─────────────────────────────────────────────────────────────────────
install:
	$(PYTHON) -m pip install -e ".[dev]"
	cd apps/web && npm ci

# ─── Docker Compose ────────────────────────────────────────────────────────────
dev:
	docker compose up --build -d
	$(info )
	$(info Services:)
	$(info   Next.js app    -> http://localhost:3001)
	$(info   FastAPI docs   -> http://localhost:8000/docs)
	$(info   Neo4j Browser  -> http://localhost:7476  (bolt://localhost:7688))
	$(info   Airflow UI     -> http://localhost:8080  (admin / admin))
	$(info   Grafana        -> http://localhost:3002)

dev-down:
	docker compose down -v

dev-logs:
	docker compose logs -f

# ─── Testing (host, same as CI) ────────────────────────────────────────────────
test: test-python

test-python:
	$(PYTHON) -m pytest tests/ simulation/tests/

test-graph:
ifndef NEO4J_URI
	$(error Set NEO4J_URI, e.g. NEO4J_URI=bolt://localhost:7688 make test-graph)
endif
	$(PYTHON) -m pytest tests/graph tests/telemetry

test-web:
	cd apps/web && npm test

# ─── Linting ───────────────────────────────────────────────────────────────────
lint: lint-python lint-web

lint-python:
	ruff check $(PY_SRC)

lint-web:
	cd apps/web && npm run lint

typecheck:
	cd apps/web && npx tsc --noEmit

# ─── Graph schema + seeding ────────────────────────────────────────────────────
graph-migrate:
	docker compose run --rm api python -m graph.migrations.runner

graph-seed: graph-migrate
	docker compose run --rm api python -m simulation.scripts.seed_graph

# ─── Predictive validation (ADR-019) ───────────────────────────────────────────
validate:
	$(PYTHON) -m validation.run --synthetic --out validation-reports

validate-gate:
	$(PYTHON) -m pytest tests/validation/test_backtest.py -k TestGate

# ─── Airflow DAG testing ────────────────────────────────────────────────────────
dag-test:
	docker compose run --rm airflow-scheduler airflow dags test stas_graph_rebuild
	docker compose run --rm airflow-scheduler airflow dags test stas_candidate_profile_extract \
	  --conf '{"candidate_id":"test_cand_001","github_url":"https://github.com/apache/airflow"}'
	docker compose run --rm airflow-scheduler airflow dags test stas_telemetry_health

# ─── Kafka event production ────────────────────────────────────────────────────
kafka-events:
	docker compose run --rm api python -m pipelines.kafka.produce_events $(ARGS)

telemetry-logs:
	docker compose logs -f telemetry

# ─── Deployment ────────────────────────────────────────────────────────────────

# Diff k8s manifests against live cluster (dry-run)
k8s-diff:
	kubectl diff -R -f k8s/ --namespace stas

# Apply all raw manifests (use Helm for production)
k8s-apply:
	kubectl apply -f k8s/namespace.yaml
	kubectl apply -f k8s/configmap.yaml
	kubectl apply -R -f k8s/neo4j/
	kubectl apply -R -f k8s/redis/
	kubectl apply -R -f k8s/kafka/
	kubectl apply -R -f k8s/api/
	kubectl apply -R -f k8s/worker/
	kubectl apply -R -f k8s/web/
	kubectl apply -f k8s/ingress.yaml

# Lint Helm chart
helm-lint:
	helm lint k8s/helm/

# Deploy to staging
deploy-staging:
	@echo "Deploying to staging..."
	docker build -t ghcr.io/stas/api:$(VERSION) -f docker/Dockerfile.api . && \
	docker build -t ghcr.io/stas/web:$(VERSION) -f docker/Dockerfile.web apps/web && \
	docker push ghcr.io/stas/api:$(VERSION) && \
	docker push ghcr.io/stas/web:$(VERSION)
	helm upgrade --install stas k8s/helm/ \
	  --namespace stas \
	  --create-namespace \
	  --set global.imageTag=$(VERSION) \
	  --set config.environment=staging \
	  --values k8s/helm/values.staging.yaml \
	  --wait --timeout 5m
	@echo "Staging deploy complete: https://app.staging.stas.io"

# Deploy to production (requires VERSION and explicit confirm)
deploy-prod:
	@echo "Deploying $(VERSION) to PRODUCTION..."
	@read -p "Type 'yes' to confirm: " confirm && [ "$$confirm" = "yes" ]
	helm upgrade --install stas k8s/helm/ \
	  --namespace stas \
	  --create-namespace \
	  --set global.imageTag=$(VERSION) \
	  --set config.environment=production \
	  --values k8s/helm/values.prod.yaml \
	  --wait --timeout 10m
	@echo "Production deploy complete: https://app.stas.io"

# ─── Performance testing ───────────────────────────────────────────────────────

load-test:
	@which k6 > /dev/null || (echo "k6 not found. Install: https://k6.io/docs/get-started/installation/" && exit 1)
	k6 run $(ARGS) tests/load/sim_load_test.js

# ADR-014: /graph/* latency while 10 simulations run (SIMS=0 for the baseline)
load-test-graph:
	@which k6 > /dev/null || (echo "k6 not found. Install: https://k6.io/docs/get-started/installation/" && exit 1)
	k6 run $(ARGS) tests/load/graph_latency_under_sim.js

# ─── Security tooling ─────────────────────────────────────────────────────────

pii-audit:
	python scripts/pii_audit.py $(ARGS)

# ─── Bundle analysis ───────────────────────────────────────────────────────────

bundle-analyze:
	docker compose run --rm -e ANALYZE=true web npm run build
