# Verificación empírica (coordinador, 2026-12-12)

Ejecutado localmente sobre el código actual del repo (`simulation/monte_carlo.py`), usando los
fixtures `_make_snapshot()` y `_make_candidate()` de `simulation/tests/test_monte_carlo.py`,
500 iteraciones, seed=7:

| Métrica | mean | std | p5–p95 |
|---|---|---|---|
| closeness_centrality | 1.0 | 0.0 | 1.0–1.0 |
| silo_risk_score | 0.231515 | 0.0 | 0.231515–0.231515 |
| betweenness_delta | -0.08 | 0.0 | (una sola observación) |
| time_to_value_weeks | 2.0 | 0.0 | (una sola observación) |

Conclusión: CONFIRMADO. La perturbación Poisson no produce varianza en ninguna métrica:
closeness usa `single_source_shortest_path_length` (saltos, sin pesos), silo risk usa
`nx.average_clustering` sin pesos, y `_perturb` fija peso ≥1 así que ninguna arista desaparece
→ la topología es idéntica en cada iteración. Betweenness y TTV se calculan una sola vez.
Los intervalos de confianza que muestra la UI son por tanto degenerados.
