# STAS documentation

| If you want to… | Read |
|---|---|
| Run the project and its tests | [development.md](development.md) |
| Understand how the system fits together | [architecture.md](architecture.md) |
| Know why something is built the way it is | [ADR/](ADR/README.md): architecture decision records and the WS0–WS6 roadmap |
| Check the maths behind a metric | [math/closeness_centrality.tex](math/closeness_centrality.tex) |
| Know what STAS can and cannot claim | [model-card.md](model-card.md) and [validation/](validation/) reports |
| Handle an incident | [runbook.md](runbook.md) |
| See the evidence behind the roadmap | [research/research.md](research/research.md) (Spanish), with the [deep-research report](research/deep-research-report.md) and [source notes](research/notes/) |
| Contribute | [../CONTRIBUTING.md](../CONTRIBUTING.md) |

## Module guides

| Module | Guide |
|---|---|
| `apps/api` | [apps/api/README.md](../apps/api/README.md) |
| `apps/web` | [apps/web/README.md](../apps/web/README.md) |
| `simulation` | [simulation/README.md](../simulation/README.md) |
| `validation` | [validation/README.md](../validation/README.md) |
| `pipelines` | [pipelines/README.md](../pipelines/README.md) |
| `graph` | [graph/README.md](../graph/README.md) |

## Conventions for docs

- An architectural decision gets an ADR (`docs/ADR/ADR-NNN-<slug>.md`), added to the index.
  When a later ADR overrides an earlier one, mark the earlier one *amended* or *superseded*; do
  not delete it.
- A formula change updates `docs/math/` in the same PR.
- Validation reports in `docs/validation/` are generated with `python -m validation.run`, never
  edited by hand. Reports built on synthetic data say so in their title.
