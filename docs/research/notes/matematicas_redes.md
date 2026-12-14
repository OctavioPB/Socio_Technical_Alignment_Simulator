# Mathematical and network-science techniques to extend STAS

Scope note: web findings below come mostly from search-result abstracts and snippets. I did not open most full texts, so the details are as reported in abstracts or documentation. Facts about the STAS code come from reading the repository (paths given) on 2026-12-12.

## Baseline: what the current STAS code actually does (context for every recommendation)

### Takeaway
The current Monte Carlo is mostly degenerate. Closeness and silo risk are computed on the unweighted topology, and Poisson perturbation (clamped to >= 1) never adds or removes an edge, so those per-iteration samples should come out identical. Betweenness and time-to-value are single point values. The largest rigor gain would come from making the uncertainty touch the topology or the weights the metrics actually read, before adding any new model.

### Cited Findings
- `closeness_centrality` uses `nx.single_source_shortest_path_length` (BFS hop counts, ignores `weight`) with Wasserman-Faust scaling `(n_r/Σd)·((n_r-1)/(n-1))` — [simulation/metrics.py](../../../simulation/metrics.py) lines 27-52.
- `silo_risk_score` = Δ `nx.average_clustering` (unweighted) between G_with and G_with minus v — [simulation/metrics.py](../../../simulation/metrics.py) lines 92-117.
- `_perturb` draws `w' ~ Poisson(max(λ,1))` and clamps to `max(w',1)`, so no edge disappears and no edge appears — [simulation/monte_carlo.py](../../../simulation/monte_carlo.py) lines 157-172.
- Betweenness delta is computed once on the mean graph, and `ttv = 2/max(C̄_C, 1/26)` is one deterministic value, each wrapped as a one-sample "distribution" — [simulation/monte_carlo.py](../../../simulation/monte_carlo.py) lines 94-102.
- `nx.betweenness_centrality(..., weight="weight")` treats the weight as a path *length*. A heavier collaboration weight therefore makes the tie "longer", which inverts the meaning (strong ties should be short) — [simulation/metrics.py](../../../simulation/metrics.py) lines 77-78; NetworkX treats weight as distance in shortest-path betweenness ([NetworkX centrality reference](https://networkx.org/documentation/latest/reference/algorithms/centrality.html)).
- Candidate edges link the candidate to **every** engineer who shares at least one skill, with weight = number of shared skills. Attachment is deterministic and not a statistical model — [simulation/monte_carlo.py](../../../simulation/monte_carlo.py) lines 141-152.
- Multi-relational edges (REVIEWS_PR_OF, RESOLVES_DOUBT_FOR, BLOCKS_TICKET_OF, PAIR_PROGRAMS_WITH) are summed into one undirected weight. Direction and type are lost, and BLOCKS (a negative or dependency relation) is added to positive ties — `_build_base_graph` in [simulation/monte_carlo.py](../../../simulation/monte_carlo.py) and `_to_nx` in [apps/api/services/attrition_service.py](../../../apps/api/services/attrition_service.py).
- "Bus factor" = the number of engineers whose single removal drops mean (unweighted) closeness by more than 15% (`_BUS_FACTOR_THRESHOLD`). Resilience = 1 − max single-node impact. Neither is a truck-factor algorithm in the SE-literature sense — [apps/api/services/attrition_service.py](../../../apps/api/services/attrition_service.py) lines 28, 132-186.

### Inferences
- Since the clamped Poisson perturbation never changes adjacency, and closeness and clustering ignore weights, `cc_samples` and `silo_samples` should have zero variance. The p5–p95 bands shown to users would then be artificial. This is worth confirming with a test that asserts `std > 0` (or documents that it is 0) before investing in UQ refinements. It is the quickest, highest-value fix: (a) use weighted shortest paths with `distance = 1/w` (or `-log(w/w_max)`), and/or (b) let edges vanish when the sampled count is 0 (drop the clamp), so topology uncertainty propagates.
- Betweenness should use `distance=1/w` for the same reason, and should run inside the loop (n ≤ 500 is cheap enough with Brandes; see the cost note below) so it gets a real distribution.

### Gaps
- I did not run the test suite to confirm the zero-variance claim empirically. It follows from reading the code.

## Temporal and multilayer network models

### Takeaway
Collaboration edges should be modelled as time-stamped events, using decay-weighted aggregation as the cheap step and time-respecting-path centrality as the rigorous step. Relationship types should become layers of a multiplex, not a summed weight. The literature shows that collapsing layers changes node rankings materially.

### Cited Findings
- Holme & Saramäki's review "Temporal networks" (Physics Reports 2012) defines time-respecting paths, latency (the shortest time to reach a node from a start time using only time-respecting paths), and temporal closeness/betweenness built on those paths. It notes that reachability is not transitive in temporal graphs — [arXiv:1108.1780](https://arxiv.org/pdf/1108.1780).
- For temporal betweenness, one must choose the temporal boundaries (the whole observation window vs fastest paths) — [Holme & Saramäki, arXiv:1108.1780](https://arxiv.org/pdf/1108.1780); later overview "A map of approaches to temporal networks" — [arXiv:2103.13615](https://arxiv.org/pdf/2103.13615).
- A recent survey (*Centrality Measures in Temporal Networks: A Critical and Comparative Survey*) covers temporal betweenness, closeness and PageRank and stresses their computational cost and sensitivity to time granularity — [arXiv:2609.00011](https://arxiv.org/pdf/2609.00011) (seen as a search snippet only).
- De Domenico et al. (2013) showed that aggregating a multilayer network into a weighted monoplex leads "in general, to relevant differences in ranking the nodes" — [arXiv:1311.2906](https://arxiv.org/abs/1311.2906).
- "Versatility" (De Domenico, Solé-Ribalta, Omodei, Gómez, Arenas, *Nature Communications* 6, 2015) aggregates per-layer centralities computed on the full multilayer structure. It favours nodes that bridge layers and predicts diffusive and congestion processes better than per-layer or aggregate rankings — [Nature Comms 6:6868](https://www.nature.com/articles/ncomms7868).
- Eigenvector versatility is not well-defined when layers or the aggregate are disconnected — [arXiv:1712.01790 review](https://arxiv.org/pdf/1712.01790).
- Peixoto's SBM work treats layers as edge covariates (layered SBM), which allows inference on multiplex data — [arXiv:1504.02381](https://arxiv.org/pdf/1504.02381.pdf).

### Inferences
- **Exponential decay weights (easy, do first).** `w_ij(t) = Σ_events exp(-(t - t_e)/τ)`, with τ ≈ a sprint or a quarter, and a separate τ per layer. This extends `_build_base_graph` / `_to_nx`, or better the Cypher in `GraphService`/`graph_rebuild` DAG, so Neo4j stores decayed weights. It is a design choice, not a literature-derived constant; τ should be tuned by back-testing.
- **Snapshot sequences (medium).** Build monthly snapshots and compute the metrics per snapshot. This gives an empirical distribution of closeness over time, which is a real uncertainty source that Poisson noise is not. It also gives the panel-data input that SAOMs need (next section).
- **Time-respecting closeness (medium-hard).** For n ≤ 500 and tens of thousands of events, a single-source earliest-arrival scan sorted by time costs about O(E_events) per source. That is feasible in Python per simulation, but not inside a 1k-iteration loop. Use it as a deterministic diagnostic ("how many days for knowledge to reach X"), which maps naturally onto time-to-value. Libraries: `raphtory`, `teneto`, `pathpy` (I did not verify their late-2026 maintenance status; see Gaps).
- **Multiplex (medium).** Keep 4 layers. Treat BLOCKS_TICKET_OF as a dependency/coordination-requirement layer, not a friendship tie (it feeds socio-technical congruence below). Compute per-layer closeness plus a supra-adjacency versatility. In NetworkX this means building a supra-graph with node copies `(v, layer)` and inter-layer coupling edges of weight ω. Extends `simulation/metrics.py` (new `multiplex.py`) and `simulation/models.py` (edge type must survive into the snapshot).

### Gaps
- No benchmark found for temporal centrality runtimes at n ≈ 500 in Python. Current (late-2026) maintenance status of teneto, pathpy and raphtory was not verified.
- No source found giving an empirically validated decay constant for developer collaboration ties.

## Statistical models for how a new node attaches (ERGM, SAOM, SBM/DC-SBM, latent space, preferential attachment)

### Takeaway
For teams of 10–500, the most tractable and useful option in Python is a Bayesian (degree-corrected, nested, weighted) SBM in graph-tool. It gives posterior edge probabilities for a new node from its block plus covariates, and averaging over partitions supplies uncertainty. Latent-space models are a good interpretable second option. ERGMs and SAOMs are statistically the most principled but R-only, fragile (degeneracy) and data-hungry (SAOM needs panel waves), so they suit offline calibration studies rather than the request path.

### Cited Findings
- ERGM MLE requires Monte Carlo because the normalising constant is intractable. MCMC-MLE is sensitive to starting values, and model degeneracy can put almost all probability mass on the empty or complete graph — [Fast MLE via Equilibrium Expectation, arXiv:1802.10311](https://arxiv.org/pdf/1802.10311); [MPLE + parametric bootstrap, arXiv:1708.02598](https://arxiv.org/pdf/1708.02598).
- Reported MLE applications reach at most a few thousand nodes (one paper's account). MPLE is faster but diverges from the MLE under strong dependence — [arXiv:1802.10311](https://arxiv.org/pdf/1802.10311); [arXiv:1708.02598](https://arxiv.org/pdf/1708.02598).
- Count-valued (valued) ERGMs exist and have been compared for estimation; MPLE gives speed gains as size grows — [arXiv:2111.02372](https://arxiv.org/pdf/2111.02372). statnet's `ergm` 4 brought substantial MCMC speedups — [ergm 4: Computational Improvements, arXiv:2203.08198](https://ar5iv.labs.arxiv.org/html/2203.08198).
- SAOMs (RSiena) model longitudinal **panel** network data on a (mostly) fixed actor set. Power depends strongly on network size, number of waves, effect sizes, missing data and turnover — [Stadtfeld, Snijders, Steglich, van Duijn 2020](https://www.stats.ox.ac.uk/~snijders/siena/StadtfeldSnijdersSteglichVanDuijn2020.pdf). The current CRAN release is RSiena 1.5.0 (2025-07-07) — [CRAN RSiena](https://cran.r-project.org/web/packages/RSiena/refman/RSiena.html).
- Latent space models (Hoff, Raftery, Handcock, JASA 97(460), 2002): tie probability depends on distance between latent positions plus covariates, with MCMC inference and quantified uncertainty in the latent space. They are implemented in R `latentnet`; Handcock–Raftery–Tantrum 2007 added Gaussian clusters — [Hoff et al. 2002 PDF](https://sites.stat.washington.edu/raftery/Research/PDF/hoff2002.pdf).
- Degree-corrected and nested SBMs are implemented in graph-tool (Peixoto). The nested SBM infers a hierarchy of groups — [graph-tool inference docs](https://graph-tool.skewed.de/doc/demos/inference/inference.html); [Peixoto 2014, arXiv:1310.4377](https://arxiv.org/pdf/1310.4377v1); [Bayesian stochastic blockmodeling, arXiv:1705.10225](https://arxiv.org/abs/1705.10225v7).
- Peixoto states that averaging over partitions is better for link prediction, and that link prediction is a valid model-selection criterion — [graph-tool mailing list](https://www.mail-archive.com/graph-tool@skewed.de/msg03714.html).
- The nonparametric **weighted** SBM (Peixoto, PRE 97, 012306, 2018) models edge weights (discrete or continuous) as covariates, infers the number of groups, supports nesting and is implemented in graph-tool — [arXiv:1708.01432](https://arxiv.org/pdf/1708.01432.pdf).

### Inferences
- **Recommended pipeline (medium difficulty):** (1) Fit a nested DC-SBM with a weighted (Poisson or geometric count) edge model on the current team graph in graph-tool. (2) Assign the candidate to a block via a classifier on skills, seniority and role (or let the NLP agent profile supply covariates). (3) Sample the candidate's edges from the posterior block-pair rates, re-drawing the partition from MCMC each iteration so structural uncertainty propagates. This replaces `_compute_candidate_edges` in `simulation/monte_carlo.py` and naturally produces a topology distribution. Caveat: graph-tool is C++/conda-only (not pip), which affects the Docker image (`docker/`). Check licensing (LGPL) and build time.
- **Lighter alternative without graph-tool (easy-medium):** a logistic/Poisson "attachment" GLM, `P(edge c–j) = σ(β0 + β1·skill_overlap + β2·same_team + β3·log(deg_j+1) + β4·seniority_gap)`, fitted on observed *recent joiners* (each new hire's first-90-day ties). The `log deg` term is preferential attachment, `same_team` is homophily/SBM-like, and β uncertainty is obtained via PyMC or bootstrap. This is the most direct empirical upgrade over "shared skill count with everyone".
- **ERGM/SAOM** are best kept for offline validation (e.g., an Airflow job using rpy2) that tests whether reciprocity, triadic closure or skill homophily are significant in the org's data. The result tells you which terms the Python attachment model needs. SAOM needs several waves, which the snapshot-sequence work above would supply.
- Pure Barabási–Albert preferential attachment is too crude alone: teams are small and hierarchical. Use it only as a covariate.

### Gaps
- No source found that benchmarks SBM vs latent-space vs ERGM link prediction specifically on developer collaboration graphs of 10–500 nodes.
- Exact current graph-tool API for SBM link-prediction marginals was not verified (a commit "Add link prediction to layered and nested SBMs" exists per search results).
- No mature pure-Python ERGM/SAOM implementation found in this search.

## Better uncertainty quantification (Bayesian edge models, bootstrap, MC diagnostics, variance reduction)

### Takeaway
Replace "Poisson around the observed count" with a posterior predictive over edge *rates* (Gamma-Poisson, i.e. negative binomial, with hierarchical pooling by layer and team). Add an event-stream bootstrap, report Monte Carlo standard errors, and use common random numbers for A/B candidate comparison. CRN is the cheapest big win for the comparison feature.

### Cited Findings
- Common random numbers (CRN) apply "when comparing two or more alternative configurations": the same random stream drives both systems, which induces positive correlation and reduces the variance of the difference. Antithetic variates pair U with 1−U — [UMass CS590M lecture (Haas)](https://people.cs.umass.edu/~phaas/CS590M/slides/slecture11a.pdf); [Variance reduction overview](https://en.wikipedia.com/wiki/Variance_reduction).
- Kleijnen (1975, *Management Science* 21(10)) analysed antithetics and CRN jointly and found that combining them can create undesirable negative cross-correlations. Haas's lecture (citing Law) warns that CRN + AV together can backfire — [Kleijnen 1975](https://pubsonline.informs.org/doi/fpi/10.1287/mnsc.21.10.1176); [Haas lecture](https://people.cs.umass.edu/~phaas/CS590M/slides/slecture11h.pdf).
- Reported magnitudes are context-specific: one reliability example cut the SD to about 69% with AV and about 16% with control variates, and a runway-scheduling study found a 10.2% variance reduction from CRN — [Haas lecture](https://people.cs.umass.edu/~phaas/CS590M/slides/slecture11h.pdf); [arXiv:2502.05594](https://arxiv.org/pdf/2502.05594).
- Peixoto's weighted SBM already provides a Bayesian treatment of count-valued edge weights, keeping non-edges distinct from zero-weight edges — [arXiv:1708.01432](https://arxiv.org/pdf/1708.01432.pdf).

### Inferences (standard statistics; no STAS-specific source)
- **Gamma-Poisson / NB edge model (easy-medium, `simulation/monte_carlo.py::_perturb`).** Over a window of T weeks the observed count is `y_ij`. Model `y_ij ~ Poisson(λ_ij·T)` with `λ_ij ~ Gamma(α_layer, β_layer)`. The posterior `λ_ij | y ~ Gamma(α+y, β+T)` is conjugate, so no MCMC is needed per request; the hyperparameters (α, β) per layer and team are fitted offline with PyMC or method-of-moments. Each iteration draws λ from the posterior, then a predictive count, and **an edge with count 0 is absent**. This yields overdispersion (a negative-binomial predictive) and real topology uncertainty, including for unobserved pairs (prior mass on new ties). Current Poisson(λ=observed) understates variance when the data are overdispersed and ignores estimation uncertainty in λ.
- **Event-stream bootstrap (easy).** Resample whole events, or better, *weeks* (a block bootstrap preserves burstiness and autocorrelation) from the Kafka/Neo4j event log, then rebuild the graph. This is model-free and complements the parametric NB model. It lives in a pipeline/Airflow operator or a new `simulation/bootstrap.py`.
- **Monte Carlo error and iteration count (easy).** Report MCSE = s/√N for means. For quantiles, use a binomial/order-statistic CI or batch means. N=1000 gives MCSE ≈ 3% of SD for the mean; tail quantiles (p5/p95) are much noisier (only ~50 samples beyond each). Add an adaptive stopping rule (run until MCSE < tolerance or N_max) and report ESS. Since draws are iid, ESS = N, so R-hat/ESS diagnostics matter only if MCMC (PyMC/SBM) is introduced, in which case use ArviZ `rhat`/`ess`. Determinism per seed is preserved by `np.random.default_rng(seed)` with `SeedSequence.spawn` per candidate/iteration.
- **CRN for A/B candidates (easy, high value).** In the A/B simulator, draw the *team* perturbation (existing-edge weights) from the same stream for candidates A and B (e.g., `SeedSequence(seed).spawn` keyed by iteration, not by candidate), and draw candidate-specific edges from separate streams. Then report the distribution of the paired difference Δ_i = metric_A,i − metric_B,i, with P(A > B). This extends `SimulationEngine.run` (a new `compare(candidates, ...)`). Avoid combining with antithetics, per Kleijnen/Law.
- **Credible intervals.** Once edge rates are posterior draws, the percentile bands in `make_distribution` become proper posterior predictive intervals. Label them as such in the API. HDI via ArviZ is optional.
- **Propagate TTV and betweenness per iteration.** Compute `time_to_value_estimate(cc_samples[i])` per sample (a vectorised transform) instead of TTV(mean), because the function is nonlinear (Jensen gap). At n ≤ 500, weighted Brandes betweenness is O(nm + n² log n) per iteration; a few hundred iterations are likely fine, or use `nx.betweenness_centrality(k=...)` sampling.

### Gaps
- No empirical study found on overdispersion of GitHub/Slack/Jira pairwise interaction counts specifically. The NB assumption should be checked on STAS data (dispersion index var/mean per layer).
- No published guidance found on the Monte Carlo iteration count for network-centrality simulation specifically; the MCSE reasoning above is generic.

## Alternative and robustness metrics (truck factor, knowledge loss, percolation, structural holes, brokerage, modularity, group closeness, information/current-flow centrality, effective resistance)

### Takeaway
STAS's "bus factor" should be replaced, or complemented, by a file-ownership-based truck factor (Avelino's DOA + greedy removal). That algorithm is validated in the MSR literature and can be computed from the GitHub events STAS already ingests. On the network side, current-flow (random-walk) closeness and betweenness, Burt constraint, group closeness and sequential-removal robustness curves are all one-line NetworkX calls at n ≤ 500.

### Cited Findings
- Avelino, Passos, Hora, Valente, "A Novel Approach for Estimating Truck Factors" (ICPC 2016). Authorship is inferred with the Degree-of-Authorship (DOA) metric from commit history, and the truck factor is computed with a greedy heuristic that removes top authors until more than 50% of files are orphaned. On 133 popular GitHub projects, 65% had TF ≤ 2. Tool: github.com/aserg-ufmg/truck-factor — [arXiv:1604.06766](https://arxiv.org/abs/1604.06766v1); [tool](https://github.com/mtov/Truck-Factor).
- Comparative studies (Ferreira, Valente, Ferreira: SBCARS 2016, ICPC 2017; journal version Software Quality Journal 27:1583–1617, 2019) evaluate the truck-factor algorithms and threshold sensitivity — [ICPC 2017 PDF](https://homepages.dcc.ufmg.br/~mtov/pub/2017-icpc.pdf); [SBCARS 2016](https://sol.sbc.org.br/index.php/sbcars/article/view/28983).
- "Bus Factor In Practice" (2022) reports the Avelino et al. and Cosentino et al. algorithms as the most accurate for both bus-factor and key-engineer identification, with Avelino slightly better — [arXiv:2202.01523](https://arxiv.org/pdf/2202.01523) (as summarised in search results).
- NetworkX provides `current_flow_betweenness_centrality` (random-walk betweenness; undirected only; solvers "full"/"lu"/"cg"), `current_flow_closeness_centrality` (information centrality) and `group_closeness_centrality(G, S, weight)` — [NetworkX centrality reference](https://networkx.org/documentation/latest/reference/algorithms/centrality.html); [current-flow source](https://networkx.org/documentation/stable/_modules/networkx/algorithms/centrality/current_flow_betweenness.html).
- NetworkX `structuralholes` provides Burt's `constraint`, `local_constraint` and `effective_size` (NaN for isolates; Borgatti's simplified effective size for unweighted graphs), citing Burt 1995 and Burt 2004, "Structural holes and good ideas" — [NetworkX structuralholes source](https://networkx.org/documentation/latest/_modules/networkx/algorithms/structuralholes.html); a matrix formulation for fast computation is in [arXiv:2102.05114](https://arxiv.org/pdf/2102.05114).

### Inferences
- **Truck factor (medium; new `simulation/truck_factor.py` + `attrition_service.py`).** Needs commit → file mapping (from GitHub webhook/push events; check whether `pipelines/kafka/models.py` keeps file paths). Compute DOA per (dev, file) and greedy TF. For *candidate* simulation, estimate the TF change if the candidate takes ownership of the files in their predicted skill areas. This is a knowledge-loss metric independent of the communication graph and complements topology-based "removal impact".
- **Robustness curve (easy).** Instead of a single-removal 15% threshold, compute the size of the largest connected component (or global efficiency `nx.global_efficiency`) under sequential targeted removal (by betweenness) and random removal. Report the area under the curve, R = (1/N)Σ s(q) (the Schneider et al. robustness index; standard in percolation literature, not verified in this search). Then compare G_base vs G_with to show "the candidate raises robustness by X". Extends `_compute_team_risk`.
- **Current-flow closeness/betweenness (easy).** These are more appropriate than shortest-path metrics for knowledge diffusion (information flows along all paths, not only geodesics). They are equivalent to effective-resistance-based measures and need a connected graph (compute per component). At n ≤ 500 the `lu` solver is fast. Also, the network's Kirchhoff index (sum of effective resistances = n·tr(L⁺)) gives a single "team communication resistance" number whose Δ when the candidate is inserted is well defined. Add these to `metrics.py`.
- **Burt constraint/brokerage for the candidate (easy).** Low constraint on the candidate's predicted ego network = a structural-hole spanner. This is a better-founded "silo-breaking" signal than Δ average clustering. Gould–Fernandez brokerage roles need group labels (team attribute exists).
- **Modularity Δ (easy).** Compute `nx.community.modularity` on a fixed partition (teams, or Louvain/Leiden on G_base) before and after insertion. A decrease, and edges spanning communities, mean bridging. This is a cleaner silo metric than average clustering.
- **Group closeness (easy).** Measures how close a team (or "seniors" set) is to everyone; useful for "does this hire shorten paths between squad A and squad B".
- **Semantics:** for all path-based metrics, use `distance = 1/weight`.

### Gaps
- Did not verify whether STAS ingestion retains file-level paths needed for DOA.
- Did not fetch a primary source for the Schneider et al. robustness index or Gould–Fernandez brokerage in this session; these are cited from domain knowledge and should be checked.

## Socio-technical congruence and Conway's law measurement

### Takeaway
Socio-technical congruence (STC) is directly implementable in STAS. Coordination requirements are computed as C_R = T_A · T_D · T_Aᵀ (task-assignment × task-dependency), and congruence is the fraction of required coordination pairs actually present in the communication graph. A hire can then be scored by how many unmet coordination requirements their predicted edges would fill. Evidence on STC's productivity effect is mixed, so present it as a diagnostic, not a guarantee.

### Cited Findings
- Cataldo & Herbsleb, "Coordination Breakdowns and Their Impact on Development Productivity and Software Failures" (IEEE TSE 39(3):343–360, 2013): gaps between coordination requirements and coordination actions are associated with lower productivity (and with failures) — [NSF PAR PDF](https://par.nsf.gov/servlets/purl/10038372).
- Coordination requirements are computed from change-management and version-control data; when actual coordination matches them, change requests are resolved faster — [Herbsleb talk, Microsoft Research](https://www.microsoft.com/en-us/research/?p=183427).
- Early operationalisations defined a coordination requirement between two developers who contributed to the same file. A 2020 OSS study finds that developers fulfil coordination requirements mainly where they are feature-related — [Saarland 2020 paper](https://www.se.cs.uni-saarland.de/publications/docs/HSA+20.pdf).
- A 2021 large-scale longitudinal study ("In Search of Socio-Technical Congruence") found weaker effects than earlier work and suggested that achievable STC effects are likely "perturbative" relative to major factors — [arXiv:2105.08198](https://arxiv.org/pdf/2105.08198).

### Inferences
- **Implementation (medium; new `simulation/congruence.py`, plus a new `analysis` route).** T_A is developers × files (from commits; DOA weights from the truck-factor work). T_D is files × files (co-change coupling from commits, or import graphs; BLOCKS_TICKET_OF gives ticket-level dependencies). C_R = T_A T_D T_Aᵀ. C_A is the actual coordination adjacency (REVIEWS + RESOLVES_DOUBT + PAIR layers). Congruence = |C_R ∧ C_A| / |C_R|. Candidate value = Δcongruence when the candidate's predicted file ownership (from skills) and predicted communication edges are added. Both matrices are small at n ≤ 500 developers; file dimension can be large but sparse (SciPy sparse).
- This is also an operational "Conway's law" measure: the alignment between the module-dependency structure and the communication structure. It fits the product name ("Socio-Technical Alignment") better than closeness alone.
- Given the 2021 null-ish replication, report STC with caveats and validate on the user's own data (e.g., correlate per-team congruence with PR cycle time).

### Gaps
- Not verified whether STAS currently ingests file-level or module-dependency data; without it, only ticket-level dependencies (BLOCKS_TICKET_OF) are available for T_D.

## Optimisation framings (team formation, submodularity, choosing among N candidates)

### Takeaway
"Pick the best of N candidates" (or best k hires) can be framed as Lappas-style team formation: cover the required skills while minimising communication cost. The problem is NP-hard, but greedy algorithms with approximation guarantees apply when the objective is monotone submodular (e.g., skill coverage, or group-closeness-type coverage). For STAS, k is small, so exact enumeration over N candidates with CRN-paired simulation is feasible, with greedy used for k > 1.

### Cited Findings
- Lappas, Liu, Terzi, "Finding a Team of Experts in Social Networks" (KDD 2009, pp. 467–476, DOI 10.1145/1557019.1557074): select individuals who jointly cover the required skills and minimise communication cost (graph diameter or MST cost of the induced subgraph). Both variants are NP-hard; approximation algorithms are evaluated on DBLP — [DBLP](https://dblp.org/rec/conf/kdd/LappasLT09.html); [PDF](https://faculty.cc.gatech.edu/~zha/CSE8801/social-network/p467-lappas.pdf).
- Follow-up work on expert team formation (e.g., Kargar & An) extends the costs and objectives — [York U. paper](https://www.eecs.yorku.ca/~aan/research/paper/ExpertTeamCRC.pdf); [arXiv:1611.02992](https://www.arxiv.org/pdf/1611.02992).

### Inferences
- **Single hire among N (easy).** Run the simulation for all N with CRN and rank by expected utility U = w1·E[Δcloseness] + w2·E[Δcongruence] − w3·E[silo] − w4·TTV, or rank by P(best), which is estimated directly from the paired Monte Carlo draws (Bayesian ranking). Extends the A/B comparison endpoint in `apps/api/routers/simulation.py` and the engine.
- **k hires (medium).** Skill coverage (weighted set cover) is monotone submodular, so greedy achieves the (1 − 1/e) guarantee (Nemhauser–Wolsey–Fisher 1978; standard result, not re-verified here). Group-closeness maximisation is also commonly treated with greedy submodular-style algorithms. Combining with the Lappas communication cost gives a bi-criteria problem; use a Lagrangian/weighted sum, or a Pareto front, for the UI.
- **Ranking-and-selection** (statistical simulation-optimisation, e.g., OCBA or KN procedures) can allocate Monte Carlo iterations adaptively to close contenders instead of 1000 each. This is a good fit with the adaptive-MCSE stopping rule.

### Gaps
- Did not retrieve a primary source on submodularity of group closeness or on ranking-and-selection procedures in this session.

## Causal inference on network data (effect of a hire with interference/spillovers)

### Takeaway
STAS currently *predicts* a structural effect. To *validate* those predictions, it needs a causal design across past hires. Each hire is a "treatment" whose effects spill over to neighbours (interference), so exposure-mapping estimators (Aronow–Samii) and panel designs (difference-in-differences or synthetic control across teams, with event time = hire date) are the right tools. This is the main route to calibrating the TTV heuristic and the attachment model against reality.

### Cited Findings
- Aronow & Samii, "Estimating Average Causal Effects Under General Interference, with Application to a Social Network Experiment" (Annals of Applied Statistics 11(4):1912–1947, 2017): define exposure mappings (each unit's effective treatment depends on its own and its neighbours' treatments) and give Horvitz–Thompson/IPW unbiased estimators with conservative variance estimators and asymptotic normality under local dependence — [Project Euclid](https://projecteuclid.org/journals/annals-of-applied-statistics/volume-11/issue-4/Estimating-average-causal-effects-under-general-interference-with-application-to/10.1214/16-AOAS1005.full); [arXiv:1305.6156](https://arxiv.org/abs/1305.6156).
- Sävje, Aronow & Hudgens study treatment-effect estimators when the interference structure is unknown — [arXiv:1711.06399](https://pdf.arxiv.org/pdf/1711.06399).

### Inferences
- **Observational validation study (hard; offline, Airflow + notebook).** Unit = team-week. Treatment = a hire joins the team. Exposure for engineer j = "a new hire is within distance 1/2 of j". Outcomes: j's closeness, PR review latency, cycle time. Use staggered-adoption difference-in-differences or synthetic control across teams, and estimate direct effects (on the team) and spillovers (on adjacent teams via cross-team edges). Hires are not randomised, so identification rests on parallel trends. Report this as a limitation.
- **Calibration loop.** Compare STAS's predicted Δcloseness and TTV for past hires with realised values at 30/60/90 days. Fit a calibration map (isotonic regression) and report coverage of the predicted intervals. That single feedback loop would do the most to convert the TTV heuristic (`ttv = 2/C_C`, currently uncalibrated per `metrics.py` docstring) into an empirically grounded estimate.
- Ethics/fairness note: models trained on past hires' integration can encode bias (e.g., homophily terms). Any attachment model with demographic-correlated covariates needs fairness review. This is out of scope here but relevant to a hiring tool.

### Gaps
- Found no published study that applies network-interference causal methods specifically to hiring or onboarding in software teams.
- Did not verify late-2026 Python tooling for interference-aware estimators (most reference implementations are in R).

## Summary priority table (synthesised from the sections above)

| # | Technique | Module extended | Difficulty | Why first |
|---|---|---|---|---|
| 1 | Weighted paths with distance = 1/w; drop the clamp so edges can vanish; per-iteration TTV and betweenness | `simulation/metrics.py`, `monte_carlo.py` | Easy | Current MC appears to produce degenerate closeness and silo distributions, and betweenness weight semantics are inverted |
| 2 | Gamma-Poisson (NB) posterior edge rates + block bootstrap | `monte_carlo.py::_perturb`, pipelines | Easy-Med | Real UQ, overdispersion, new-tie mass |
| 3 | CRN paired A/B and P(best) ranking, MCSE + adaptive N | `monte_carlo.py`, `routers/simulation.py` | Easy | Sharper candidate comparisons at the same cost |
| 4 | Current-flow closeness/betweenness, Burt constraint, modularity Δ, robustness curve | `metrics.py`, `attrition_service.py` | Easy | Better-founded silo/brokerage/resilience metrics |
| 5 | Avelino DOA truck factor | new `truck_factor.py`, `attrition_service.py` | Medium | Validated SE bus-factor replacement |
| 6 | Decay-weighted, multiplex (4-layer) graph + versatility | `_build_base_graph`, Neo4j/graph_rebuild | Medium | Stops mixing BLOCKS with positive ties; recency |
| 7 | Attachment model (GLM → weighted nested DC-SBM in graph-tool) | replaces `_compute_candidate_edges` | Medium-Hard | Statistically grounded candidate edges |
| 8 | Socio-technical congruence C_R = T_A T_D T_Aᵀ | new `congruence.py` | Medium | Matches product thesis (alignment) |
| 9 | Greedy submodular k-hire selection | engine/API | Medium | Multi-hire planning |
| 10 | Interference-aware causal calibration on past hires | offline Airflow/notebook | Hard | Validates TTV and predictions |
