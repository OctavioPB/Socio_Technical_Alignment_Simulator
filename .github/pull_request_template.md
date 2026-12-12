## What & why

<!-- One or two sentences. Link the issue / sprint item if there is one. -->

## Area

- [ ] Simulation math (`simulation/`, `docs/math/`)
- [ ] API (`apps/api/`)
- [ ] Graph schema / Cypher (`graph/`)
- [ ] Pipelines (Kafka / Airflow)
- [ ] Web (`apps/web/`)
- [ ] Infra (Docker / k8s / Helm / CI)

## Checklist

- [ ] Tests added or updated for changed behaviour
- [ ] Formula changes are reflected in `docs/math/closeness_centrality.tex`
- [ ] New schema change is a new numbered migration (applied ones untouched)
- [ ] Avro schema changes are backward compatible
- [ ] No secrets, PII or real employee data in code, fixtures or logs
- [ ] ADR added/updated if an architectural decision changed
