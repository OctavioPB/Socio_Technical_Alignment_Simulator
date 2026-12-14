# Socio-Technical Alignment Simulator (STAS)

[![CI](https://github.com/OctavioPB/Socio_Technical_Alignment_Simulator/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/OctavioPB/Socio_Technical_Alignment_Simulator/actions/workflows/ci.yml)
[![Security](https://github.com/OctavioPB/Socio_Technical_Alignment_Simulator/actions/workflows/security.yml/badge.svg?branch=master)](https://github.com/OctavioPB/Socio_Technical_Alignment_Simulator/actions/workflows/security.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.11](https://img.shields.io/badge/python-3.11-blue)
![Node 20](https://img.shields.io/badge/node-20-green)

**Replace subjective "culture fit" with graph-topology simulation.**

STAS models a software team as a collaboration network built from code reviews, resolved Slack
threads, Jira dependencies and commits. It inserts a candidate as a new node and runs a Monte
Carlo simulation to estimate how the team's knowledge flow would change. The outputs include
the candidate's closeness centrality, brokerage, silo and modularity change, robustness and
time-to-value, each with uncertainty intervals.

> **Status — research software.** The engine is tested and deterministic, but its predictions
> have **not yet been validated on real hires**. The [model card](docs/model-card.md) states what
> STAS can and cannot claim today. STAS informs a human decision and must not make it.

![A/B candidate simulation on the backend-api team graph](docs/screenshots/simulator.png)

---

## Contents

- [Features](#features)
- [How it works](#how-it-works)
- [Quick start](#quick-start)
- [Repository layout](#repository-layout)
- [Documentation](#documentation)
- [Development](#development)
- [Tech stack](#tech-stack)
- [Contributing](#contributing) · [Security](#security) · [License](#license)

## Features

All screenshots use the synthetic demo data from `make graph-seed`; the people are fictional.

### Candidate simulator

Drag two staged candidates onto a team's live graph. Each drop runs 1,000 Monte Carlo
iterations and streams the results:
- predicted closeness, with a p5–p95 band and Monte Carlo standard error;
- time-to-value and silo risk;
- brokerage;
- a head-to-head panel with P(A better) computed on common random numbers.

The dashed lines are the ties projected from shared skills. Above, candidate A overlaps the
team's core stack and becomes central, while B (Go, Kubernetes) connects more weakly.

### Team topology and health

| | |
|---|---|
| ![Dashboard with team cohesion cards](docs/screenshots/dashboard.png) | ![backend-api collaboration graph](docs/screenshots/team-graph.png) |
| **Dashboard**: engineers, teams and candidate profiles, plus average closeness per team with its most central engineer (hub). | **Team graph**: the collaboration network. Edge colour shows the layer (PR review, knowledge help, pairing, ticket block); node size is betweenness; rings mark seniority. |

### Risk, attrition and candidate intake

| | |
|---|---|
| ![Silo and risk analysis](docs/screenshots/risk.png) | ![Attrition impact analysis](docs/screenshots/attrition.png) |
| **Silo & risk**: resilience score, truck factor from commit authorship (the demo has no commits, so the legacy bus factor appears instead), a robustness curve as the most central engineers leave, and socio-technical congruence. Below the fold, a per-engineer ranking by removal impact. | **Attrition impact**: simulate one engineer leaving and see the drop in team connectivity, the effect on components, and which colleagues lose the most access. |
| ![Candidate profile extraction form](docs/screenshots/candidate-intake.png) | |
| **Candidate intake**: the Claude-based agent reads a public GitHub repository and an optional interview transcript, and builds a skill profile with evidence. | |

## How it works

```
GitHub / Slack / Jira ──webhooks──▶ Kafka (Avro) ──▶ :Interaction log in Neo4j
                                                          │ as-of, time-decayed snapshot
Candidate repo + transcript ──Claude──▶ skill profile     ▼
                                   └──────────────▶ Monte Carlo engine ──▶ API (REST + SSE) ──▶ Web UI
                                                          ▲
                        past hires ──▶ validation backtest ┘ (model card, release gate)
```

1. **Telemetry.** Collaboration events form an append-only, bitemporal interaction log. Ties are
   weighted by layer (review, help, pairing) and decay with age.
   See [ADR-008](docs/ADR/ADR-008-bitemporal-graph-and-hire-cohort.md) and
   [ADR-009](docs/ADR/ADR-009-multiplex-temporal-collaboration-model.md).
2. **Candidate profile.** A Claude-based agent extracts skills, with evidence, from a GitHub
   repository and an optional interview transcript.
3. **Simulation.** The candidate's ties are projected from skill overlap. Each iteration samples
   edge counts from Gamma-Poisson posteriors and recomputes the metrics on weighted shortest
   paths. Comparing candidates uses common random numbers.
   See [ADR-006](docs/ADR/ADR-006-weighted-stochastic-monte-carlo.md),
   [ADR-007](docs/ADR/ADR-007-uncertainty-model-and-paired-comparison.md) and
   [ADR-010](docs/ADR/ADR-010-metric-suite-revision.md).
4. **Results.** Results stream to a force-directed graph UI. Two candidates can be compared
   side by side and the results shared as a 7-day report.
5. **Validation.** A monthly backtest replays past hires as of their start date and scores the
   predictions against what actually happened
   ([ADR-019](docs/ADR/ADR-019-predictive-validation-program.md)).

The full picture is in [docs/architecture.md](docs/architecture.md).

## Quick start

Requirements: Docker with Compose. Python 3.11 and Node 20 are needed only to run things
outside Docker.

```bash
git clone https://github.com/OctavioPB/Socio_Technical_Alignment_Simulator.git
cd Socio_Technical_Alignment_Simulator
cp .env.example .env        # works as is; Claude and Clerk keys are optional locally
make dev                    # docker compose up --build -d
make graph-seed             # migrations + demo teams
```

On Windows: `.\scripts\demo.ps1` does all of the above and opens the browser.

| | URL |
|---|---|
| Web app | http://localhost:3001 |
| API docs | http://localhost:8000/docs |
| Neo4j Browser | http://localhost:7476 |
| Airflow | http://localhost:8080 (`admin` / `admin`) |
| Grafana | http://localhost:3002 |

Without Clerk keys, the stack runs in passthrough mode with authentication bypassed; never
deploy that way. Without an Anthropic key, everything works except candidate extraction.

## Repository layout

```
.
├── apps/
│   ├── api/            FastAPI backend: routers, services (Cypher, engine wrapper, NLP agent), auth
│   └── web/            Next.js 14 frontend: simulator, teams, risk, attrition, admin, shared report
├── simulation/         Pure-Python Monte Carlo engine and graph metrics (no I/O)
├── validation/         Predictive-validation harness: backtest, leakage check, stats, release gate
├── pipelines/
│   ├── kafka/          Avro schemas (+ history), consumers, interaction log, replay, registry
│   └── airflow/        DAGs and operators: graph rebuild, hire cohort, validation, health
├── graph/              Neo4j schema and numbered migrations
├── tests/              API, auth, graph (Neo4j), telemetry, Airflow, validation, load (k6)
├── docs/               Architecture, ADRs, maths, model card, validation reports, runbook, research, screenshots
├── k8s/                Raw manifests and Helm chart
├── docker/             Dockerfiles, Prometheus and Grafana provisioning
├── scripts/            demo.ps1 (Windows launcher), pii_audit.py
├── .github/            CI workflows, issue and PR templates, Dependabot
├── docker-compose.yml  Full local stack
└── Makefile            `make help` lists every task
```

Each main folder has its own README that explains its modules and rules.

## Documentation

| | |
|---|---|
| [docs/development.md](docs/development.md) | Setup, ports, running every test suite, common tasks |
| [docs/architecture.md](docs/architecture.md) | Components, data flow, DAGs, tenancy and auth |
| [docs/ADR/](docs/ADR/README.md) | Architecture decisions and the WS0–WS6 roadmap |
| [docs/math/closeness_centrality.tex](docs/math/closeness_centrality.tex) | Metric definitions and derivations |
| [docs/model-card.md](docs/model-card.md) | Validation evidence and known weaknesses |
| [docs/runbook.md](docs/runbook.md) | Incident response |
| [docs/research/](docs/research/research.md) | Literature review behind the roadmap (Spanish) |
| [CHANGELOG.md](CHANGELOG.md) | Notable changes |

## Development

```bash
make install            # pip install -e ".[dev]" + npm ci
make lint               # ruff + next lint
make test               # pytest (Neo4j tests use NEO4J_URI or testcontainers)
make typecheck          # tsc --noEmit
make validate           # synthetic validation report
make help               # everything else
```

CI (`CI OK` check) runs the same commands, plus Avro compatibility, the Airflow DAG checks, E2E,
security scans and infrastructure validation. See [docs/development.md](docs/development.md) for
running the Neo4j and Airflow suites locally.

## Tech stack

| Layer | Technology |
|---|---|
| Frontend | Next.js 14 (App Router), TypeScript, `react-force-graph-2d`, Zustand, Clerk |
| API | FastAPI (Python 3.11), SSE, slowapi rate limits, Prometheus, Sentry |
| Graph store | Neo4j 5.19 Community + GDS |
| Simulation | NumPy, SciPy, NetworkX; vectorised kernels checked against NetworkX references |
| NLP | Anthropic Claude API (`NLP_MODEL_ID`), structured outputs, prompt caching, Message Batches for bulk extraction |
| Streaming | Apache Kafka 3.7 (KRaft), Avro, Karapace schema registry |
| Orchestration | Apache Airflow 2.8 |
| Cache | Redis 7 |
| Infrastructure | Docker Compose (dev), Kubernetes + Helm (prod) |

## Contributing

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first. STAS scores people, so
changes to scoring or data collection come with extra review obligations, which are described
there.

## Security

Report vulnerabilities privately; see [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE)
