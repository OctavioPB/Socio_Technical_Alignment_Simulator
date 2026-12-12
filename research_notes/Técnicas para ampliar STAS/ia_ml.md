# AI / ML techniques to extend STAS (Socio-Technical Alignment Simulator)

Scope note: research done 2026-12-12. Code anchors were checked in the repo:
- `simulation/monte_carlo.py::_compute_candidate_edges` (lines ~144-155). It links the candidate to **every** engineer who shares at least one skill, and the edge weight is the shared-skill count. It ignores graph structure, recency, edge type (PR review / Slack / Jira) and the weights of existing edges.
- `simulation/monte_carlo.py::_perturb`: Poisson-perturbed weights, clamped to at least 1.
- `simulation/monte_carlo.py::_skill_gap_coverage`: deterministic set coverage over exact skill strings.
- `apps/api/services/nlp_agent.py`: Claude tool use with a forced `tool_choice={"type":"tool","name":"extract_candidate_profile"}`, a flat skill set loaded from `apps/api/data/skill_taxonomy.json`, a Redis cache keyed by (github_url, transcript hash), and `_MODEL` pinned to `claude-sonnet-4-20250514`.

Labelled-data flag: STAS has **no outcome labels** today. That means no record of "the candidate was hired, then their real edges / ramp-up time / tenure turned out to be X". Each technique below says whether it needs such labels. The existing collaboration graph *does* give self-supervised labels for link prediction, because existing edges can be held out as positives.

---

## 1. Link prediction / graph ML to replace the heuristic candidate-edge predictor

### Takeaway
The candidate is a strict cold-start node: it has features (skills, seniority, possibly a GitHub history) but no edges. Transductive embeddings such as node2vec and FastRP alone therefore cannot place it. The realistic path for 10-500-node graphs has three stages, in order:
- (a) Train a feature-plus-heuristic link predictor on held-out existing edges, with the Neo4j GDS link prediction pipeline or scikit-learn logistic regression / gradient boosting.
- (b) Move to an inductive GNN (GraphSAGE in PyG) with a cold-start trick such as Cold Brew, NodeDup or LEAP once several teams' graphs can be pooled.
- (c) Add temporal models (TGN/TGAT) only if event-level timestamps are kept. Benchmarks show simple recency heuristics are hard to beat.

### Cited Findings
**Neo4j GDS link prediction pipeline (fits the existing stack, ADR-001)**
- A GDS link prediction pipeline has three phases:
  - node property steps that create properties
  - link feature steps that combine the node properties of each pair
  - training that compares model candidates with cross-validation
- Training yields a model that stores those steps, and only that trained model can be used for prediction. — [Neo4j GDS docs: Link prediction pipelines](https://neo4j.com/docs/graph-data-science/current/machine-learning/linkprediction-pipelines/)
- FastRP is added as a node-property step via `gds.beta.pipeline.linkPrediction.addNodeProperty`. The pipeline runs it in mutate mode both before training and when the model is applied. The pipeline is in the **beta** tier. — [GDS 2026.07 docs: Configuring the pipeline](https://neo4j.com/docs/graph-data-science/2026.07/machine-learning/linkprediction-pipelines/config/)
- Classifier candidates are logistic regression (the default), random forest and MLP. Link feature combiners such as Hadamard, cosine and L2 are symmetric, and the pipeline handles only undirected relationships. — [Towards Data Science deep dive](https://towardsdatascience.com/a-deep-dive-into-neo4j-link-prediction-pipeline-and-fastrp-embedding-algorithm-bf244aeed50d); [GDS config docs](https://neo4j.com/docs/graph-data-science/2026.07/machine-learning/linkprediction-pipelines/config/)
- The GraphAcademy example pairs FastRP embeddings with a degree property and uses cosine and L2 link features. — [Neo4j GraphAcademy: link prediction](https://graphacademy.neo4j.com/courses/graph-data-science-fundamentals/2-machine-learning-procedures/4-link-prediction)
- GDS has GraphSAGE as a beta embedding algorithm (`gds.beta.graphSage.train/.mutate/.write/.stream`). — [GDS operations reference](https://neo4j.com/docs/graph-data-science/current/operations-reference/model-operation-references)

**Cold-start, inductive link prediction (the candidate node has no edges)**
- Inductive GNNs such as GraphSAGE need node features to handle unseen nodes. Transductive models cannot handle new nodes at all. — [Cold Brew, arXiv 2111.04840](https://arxiv.org/pdf/2111.04840v1); [Kumo/PyG cold-start note](https://kumo.ai/pyg/production/cold-start/)
- **Cold Brew (2021)** targets "strict cold start", meaning nodes with no neighbours, where prediction must rely only on features. It distils a GNN teacher into an MLP student, and the teacher adds node-wise structural embeddings. — [arXiv 2111.04840](https://arxiv.org/pdf/2111.04840v1)
- **NodeDup (2024)** duplicates cold nodes and links each to its copy, then trains a standard GNN. It reports gains on isolated and low-degree nodes. — [arXiv 2402.09711](https://arxiv.org/html/2402.09711v2)
- **LEAP (2025)** targets newcomer nodes with no edges. It learns to add predicted edges from the newcomer to anchor nodes, then runs message passing over the augmented graph. Code is public. Its authors argue that MLP-encoder approaches that ignore structure at inference (G2G, Graph2Feat) limit expressivity. — [arXiv 2503.03331](https://arxiv.org/html/2503.03331v1)

**Temporal models**
- TGB (NeurIPS 2023 Datasets & Benchmarks) reports that link prediction performance "can vary drastically across datasets", and that simple heuristics often beat state-of-the-art temporal graph models on node affinity prediction. — [TGB, arXiv 2307.01026](https://arxiv.org/pdf/2307.01026)
- Among link prediction heuristics for dynamic graphs, recency (how recently a node appeared as a destination) is one of the most effective on TGB and BenchTemp. — [On the Power of Heuristics in Temporal Graphs, arXiv 2502.04910](https://arxiv.org/html/2502.04910v1)
- Evaluation caveat: heuristic-based comparisons can show a Simpson's paradox on some datasets. — [arXiv 2506.12588](https://arxiv.org/html/2506.12588v1)

**Canonical references** (primary papers; not re-fetched in this session):
- GraphSAGE — [Hamilton et al. 2017, arXiv 1706.02216](https://arxiv.org/abs/1706.02216)
- GAT — [Veličković et al. 2018, arXiv 1710.10903](https://arxiv.org/abs/1710.10903)
- SEAL, enclosing-subgraph link prediction — [Zhang & Chen 2018, arXiv 1802.09691](https://arxiv.org/abs/1802.09691)
- node2vec — [Grover & Leskovec 2016, arXiv 1607.00653](https://arxiv.org/abs/1607.00653)
- FastRP — [Chen et al. 2019, arXiv 1908.11512](https://arxiv.org/abs/1908.11512)
- TGN — [Rossi et al. 2020, arXiv 2006.10637](https://arxiv.org/abs/2006.10637)
- TGAT — [Xu et al. 2020, arXiv 2002.07962](https://arxiv.org/abs/2002.07962)

### Inferences
**Phase 1: quick win in `simulation/`, no outcome labels needed**
- Replace `_compute_candidate_edges` with a pairwise scorer that predicts P(edge) and expected weight for (candidate, engineer). Train it on the existing graph by holding out 10-20% of edges.
- Use only features that are available for a featureless newcomer:
  - skill Jaccard / weighted overlap, and later embedding similarity (see §2)
  - seniority difference
  - the engineer's degree / closeness / betweenness (the "preferential attachment" prior)
  - whether the engineer owns repos matching the candidate's skills
  - engineer tenure
- A logistic regression or LightGBM fits easily into the existing NetworkX path, under `SIMULATION_GDS_THRESHOLD`.
- Feed the predicted probabilities into Monte Carlo as Bernoulli edge draws, instead of fixed edges, with Poisson weights around the predicted mean. This also fixes a modelling issue: today the candidate deterministically connects to everyone with any skill overlap, which likely inflates closeness gains.

**Phase 2: in-graph training with GDS**
- Use the GDS link prediction pipeline for graphs above the threshold.
- Caveat: FastRP/node2vec embeddings of the *candidate* are meaningless with no edges. Use them only for the engineer side, or use FastRP's `propertyRatio` / feature-property mode so the candidate's embedding comes from its features. GraphSAGE in GDS is the inductive option, but it is beta.
- Medium difficulty.

**Phase 3: PyG GraphSAGE + Cold Brew / NodeDup across many teams**
- This needs dozens of team graphs, or one large org graph, to avoid overfitting.
- With 10-500 nodes in a single team, a GNN is unlikely to beat a well-featured GBM. This is an inference, not a measured result.
- High difficulty. New dependency: torch + torch_geometric.

**SEAL and TGN/TGAT**
- SEAL needs an enclosing subgraph around both endpoints, so it adds little for a node with zero edges.
- TGN/TGAT need event streams with timestamps. The Kafka pipeline has them, but the Neo4j projection likely aggregates them into weights. Given the TGB/heuristics findings, a recency-weighted heuristic baseline should come first.

**Edge typing**
- Predict separate edge types: PR review, Slack, Jira block.
- Possibly use GDS's heterogeneous support or PyG `HeteroData`, because "blocks" edges mean something different from "reviews".

### Gaps
- No found benchmark of GNN versus GBM link prediction specifically on graphs of 10-500 nodes. The claim that GNNs are overkill at this scale is an inference.
- I did not confirm whether GDS allows GraphSAGE as a node-property step inside the link prediction pipeline, or which GDS version STAS runs. Verify this in the GDS docs.
- Ground truth for the *candidate's* real edges only exists after hire. Validating the predictor on actual new hires needs post-hire telemetry, which STAS could collect from its own Kafka feed: track the edges each real new hire forms in their first 90 days.

---

## 2. Skill extraction and matching

### Takeaway
STAS's flat exact-string taxonomy is the weak link. Both edge prediction and skill-gap coverage depend on exact string overlap. The 2023-2026 literature converges on two stages:
1. span extraction (by LLM)
2. retrieval plus LLM re-rank against a standard taxonomy (ESCO / O*NET / Lightcast)

Separately, code-derived expertise embeddings (World of Code "Skill Space", dev2vec) give a second evidence source from GitHub.

### Cited Findings
**LLM extraction and linking to ESCO**
- "LLMs as Batteries-Included Zero-Shot ESCO Skills Matchers":
  - uses an LLM to generate synthetic training data for **all ESCO skills**
  - trains a classifier to find skill mentions
  - a similarity retriever proposes candidates and a second LLM re-ranks them
  - needs no human annotations
  - — [arXiv 2307.03539](https://arxiv.org/abs/2307.03539v1)
- A 2026 contrastive bi-encoder uses ESCO definitions as supervision, with hierarchy-constrained synthetic generation, to align job-ad sentences to skills without labelled job-ad data. — [arXiv 2601.09119](https://arxiv.org/html/2601.09119)
- A two-stage pipeline (span identification, then taxonomy linking) for Turkish found the best setup was Claude Sonnet 3.7 with few-shot prompting, embedding retrieval and LLM re-ranking. Its end-to-end score was **0.56**, which shows linking is still far from solved. — [arXiv 2601.22885](https://arxiv.org/html/2601.22885)
- Entity linking for occupations, skills and qualifications to ESCO and EQF comes with new annotated datasets. Code is public at tabiya-tech/tabiya-livelihoods-classifier. — [arXiv 2512.03195](https://arxiv.org/html/2512.03195v1)
- JOBSKAPE generates synthetic job postings to improve skill matching. — [arXiv 2402.03242](https://arxiv.org/pdf/2402.03242)
- A knowledge-graph skill extraction and matching framework planned for deployment on a European job portal is positioned as an aid to human recruiters rather than full automation. — [ACL Anthology GENAIK 2025](https://aclanthology.org/2025.genaik-1.15.pdf)

**Inferring expertise from code**
- Dey, Karnauch & Mockus, "Skill Space":
  - uses World of Code to extract the APIs in the files each developer changed
  - trains Doc2Vec embeddings that place developers, projects and APIs in one space
  - developer vectors align with self-reported API expertise
  - — [arXiv 2005.10176](https://arxiv.org/abs/2005.10176v2)
- dev2vec embeds developers' domain expertise from three GitHub sources and is used for job-role classification. — [arXiv 2207.05132](https://arxiv.org/pdf/2207.05132v1.pdf)

**Taxonomies (official sites; not re-fetched this session)**
- [ESCO](https://esco.ec.europa.eu/): EU multilingual skills/occupations taxonomy with a public API and downloads.
- [O*NET](https://www.onetcenter.org/): US occupations, with technology-skills / "Hot Technologies" lists.
- [Lightcast Open Skills](https://lightcast.io/open-skills): free skills taxonomy with an API.

### Inferences
**Upgrade `nlp_agent.py`: extract → normalise → link**
- Claude extracts free-text skill spans with evidence quotes.
- An embedding retriever maps each span to top-k taxonomy IDs. Embed the ESCO/Lightcast skill labels and definitions once and store them in Neo4j as a vector index; Neo4j 5 supports vector indexes.
- Claude re-ranks or chooses among the top-k with strict tool use.
- Store canonical skill IDs on `Engineer` and `Candidate` nodes, as `(:Engineer)-[:HAS_SKILL {level, evidence, source}]->(:Skill {esco_uri})`. This makes the graph heterogeneous and gives link prediction better features.

**Matching**
- Replace exact `set &` in `_compute_candidate_edges` and `_skill_gap_coverage` with soft overlap: cosine similarity between skill embeddings, or taxonomy-hierarchy distance.
- Example: "PostgreSQL" ≈ "SQL databases" partially covers a gap.
- Low-medium difficulty.

**GitHub evidence**
- Extend `_fetch_github_context` to compute language/API histograms from the candidate's public commits. This is a lightweight Skill-Space-style approach that uses import statements and package manifests.
- Pass the histograms to Claude as structured evidence rather than raw README text. This is a hedge against self-reported skill inflation.
- Medium difficulty. Note: World of Code itself is a research infrastructure, not a turnkey API.

**Evaluation of extraction accuracy (no outcome labels needed, but needs ~50-200 hand-annotated profiles)**
- Measure span-level precision, recall and F1, and linking accuracy@k against a gold set.
- Track inter-annotator agreement.
- Run as a CI eval (see §4).

### Gaps
- I did not verify current ESCO (v1.2.x?) or Lightcast API terms and rate limits in this session.
- There is no published benchmark specifically on extracting *software engineering* skills from GitHub profiles plus interview transcripts. STAS would need its own gold set.

---

## 3. LLM-agent social simulation (generative agents) as a complement to graph Monte Carlo

### Takeaway
Generative agents can reproduce *individual* survey attitudes surprisingly well when built from rich interviews. However, LLM agents show far lower behavioural variance than humans, and their validity outside surveys or controlled experiments is unestablished. For STAS they suit a qualitative "what-if narrative" side channel, not a replacement for the quantitative Monte Carlo, and certainly not an input to hiring scores.

### Cited Findings
- Generative Agents (Park et al. 2023) introduced memory, reflection and planning architectures for believable agent behaviour in a sandbox town. — [arXiv 2304.03442](https://arxiv.org/abs/2304.03442) (canonical; not re-fetched)
- "Generative Agent Simulations of 1,000 People" (Park et al., Nov 2024):
  - Agents built from 2-hour qualitative interviews with 1,052 real people reproduced their General Social Survey answers with **85% of the accuracy** with which participants reproduced their own answers two weeks later.
  - Results were comparable for personality traits and experimental outcomes.
  - Interview-based agents reduced accuracy bias across racial and ideological groups compared with demographic-only agents.
  - — [arXiv 2411.10109](https://arxiv.org/abs/2411.10109); [Stanford HAI policy brief](https://hai.stanford.edu/policy/simulating-human-behavior-with-ai-agents)
- Position paper (ICML 2026, Wu et al.): LLM agents tend to act as an "average persona", and their homogeneous outputs limit their ability to capture the behavioural diversity that social dynamics need. The authors advocate explicit validity boundaries rather than abandoning the method. — [arXiv 2506.19806](https://arxiv.org/html/2506.19806v2); [PMLR v306](https://proceedings.mlr.press/v306/wu26co.html)
- A 2025/26 study reports that LLM agents' response variability is **20-300× smaller** than humans'. They suit central tendencies, not heterogeneity or tails. — [arXiv 2604.01520](https://arxiv.org/pdf/2604.01520) (figure reported via search summary; verify against the paper)
- A counter-position argues LLM social simulations are a promising research method. — [arXiv 2504.02234](https://arxiv.org/html/2504.02234v1)

### Inferences
**Possible STAS use: a scenario narrator, not a predictor**
- Seed N agents with each engineer's role, skills and observed interaction style, summarised from the graph's edge types. Run a few simulated sprint rituals (PR review, an incident) with the candidate agent.
- Surface qualitative friction points, for example "candidate would be the only Rust reviewer, so they become a bottleneck for X".
- Treat the output as hypothesis generation for interviewers.
- Cost: N agents × M turns of Claude calls. Use Haiku 5.5 or Sonnet 5.5 with prompt caching of agent personas.
- High difficulty, low validity evidence.

**Validity risks are amplified in hiring**
- The candidate agent would be built from thin data (CV / GitHub), not 2-hour interviews. That is exactly the demographic-only regime where Park et al. found more bias.
- Homogeneity means the agent will likely predict "average" integration for everyone.
- Recommendation: never feed agent-simulation outputs into the score. Label them clearly as illustrative.

**Cheaper complement**
- Use Claude to *explain* the Monte Carlo results in natural language (§4) rather than simulate people.

### Gaps
- I found no study validating LLM multi-agent simulations against real *software team* communication patterns, such as PR-review graphs. The literature validates against surveys and economic games.
- I found no evidence on whether agent simulations predict new-hire integration.

---

## 4. Using Claude more: model lineup, API features, agentic explanation, evals

### Takeaway
**Urgent:** `claude-sonnet-4-20250514`, which is pinned in `nlp_agent.py` and CLAUDE.md, was **retired on 15 June 2026**, and requests to it now return an error. STAS's NLP extraction is broken against the live API.

Migrating to a current model (Sonnet 5.5 or Opus 5.5) is not a pure ID swap. Both models **reject forced `tool_choice` `{"type":"tool"}`** with a 400. The fix is `tool_choice: auto` plus `strict: true`, or structured outputs via `output_config.format` / `messages.parse()`.

Beyond the migration:
- prompt caching for the system prompt plus the taxonomy
- the Batch API for the Airflow `candidate_profile_extraction` DAG
- citations for evidence-grounded recruiter explanations
- an eval suite for the extractor

### Cited Findings
**Retirement**
- Claude Sonnet 4 (`claude-sonnet-4-20250514`) and Opus 4 were retired, and all API requests return errors. The changelog is dated June 15, 2026. — [Claude changelog: Sonnet 4 and Opus 4 retired](https://claude.com/changelog/sonnet-4-and-opus-4-retired)
- The deprecation was announced April 14, 2026. The official deprecation page lists `claude-sonnet-4-6` as the recommended replacement. Third-party pages name other replacements. — [Model deprecations](https://platform.claude.com/docs/en/about-claude/model-deprecations)

**Current lineup** (from Anthropic's claude-api reference bundled with Claude Code, cached 2026-11-03; the authoritative live source is the [Models overview](https://platform.claude.com/docs/en/about-claude/models/overview) and [Pricing](https://platform.claude.com/docs/en/about-claude/pricing) pages). All models below have a 1M context unless noted.

| Model | ID | Price per MTok in/out |
|---|---|---|
| Claude Opus 5.5 | `claude-opus-5-5` | $4/$20 |
| Claude Sonnet 5.5 | `claude-sonnet-5-5` | $2/$10 |
| Claude Haiku 5.5 | `claude-haiku-5-5` | $0.10/$0.50 (≤100K-token prompts) |
| Claude Sonnet 4.6 | `claude-sonnet-4-6` | $3/$15 |
| Claude Haiku 4.5 | `claude-haiku-4-5` (200K context) | $1/$5 |
| Claude Fable 5.2 (top tier) | `claude-fable-5-2` | $8/$40 |

Behaviour changes on current models (same source):
- On Opus 5.5 and Sonnet 5.5, forced `tool_choice` `any` / `tool` returns a 400, and thinking can't be disabled with `{type:"disabled"}`.
- Effort is controlled with `output_config.effort`. The default is `medium` on Opus 5.5 and Haiku 5.5, and `high` on Sonnet 5.5.
- `temperature`/`top_p`/`top_k` return a 400 on all models from API version `2026-10-21`.

**API features relevant to STAS**
- **Strict tool use / structured outputs:**
  - `strict: true` on a tool definition guarantees schema-valid `tool_use.input`.
  - `output_config.format` / `client.messages.parse()` constrains the response to a JSON schema.
  - The old `output_format` is deprecated.
  - — [Structured outputs docs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)
- **Prompt caching:**
  - prefix-match cache with up to 4 breakpoints
  - cache reads at ~0.1× input price and writes at ~1.25×
  - 5-minute default TTL, with a 1-hour TTL option
  - minimum cacheable prefix of 512-4096 tokens, depending on model
  - — [Prompt caching docs](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)
- **Message Batches API:** asynchronous, at 50% of the standard price. Results arrive in any order and are keyed by `custom_id`. — [Batch processing docs](https://platform.claude.com/docs/en/build-with-claude/batch-processing)
- **Citations:**
  - Set `citations: {enabled: true}` on document blocks.
  - Responses carry `cited_text` with char or page locations.
  - Citations are **incompatible with `output_config.format`** and return a 400 if combined.
  - — [Citations docs](https://platform.claude.com/docs/en/build-with-claude/citations)
- **Refusal handling:** check `stop_reason == "refusal"` and `stop_details`. Server-side `fallbacks` (beta `server-side-fallback-2026-07-01`) is available on Opus 5.5 and Sonnet 5.5. — [Refusals and fallback](https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback)

### Inferences
**1. Migrate `nlp_agent.py` (P0, low difficulty)**
- Change `_MODEL` to `claude-sonnet-5-5`, or to `claude-haiku-5-5` for cost if evals hold.
- Replace the forced `tool_choice` with `client.messages.parse()` and a Pydantic `CandidateProfile` schema, or with `tool_choice: auto` plus `strict: true`.
- Handle `stop_reason == "refusal"`.
- Update CLAUDE.md, as its own rule requires.
- Re-baseline token counts, because newer models use a different tokenizer.

**2. Prompt caching**
- Put the system prompt and the full taxonomy, or the ESCO top-k candidates, first with `cache_control`.
- If the flattened taxonomy exceeds the minimum cacheable size, each extraction call reads it at ~10% cost.
- Keep volatile content (transcript, GitHub context) after the breakpoint.

**3. Batch API**
- Route the Airflow `candidate_profile_extraction` DAG through Message Batches for a 50% cost cut. The DAG is not latency-sensitive.
- The synchronous FastAPI path stays on Messages.

**4. Recruiter explanation agent (new `apps/api/services/explainer.py`)**
- A tool-use workflow, not a free-roaming agent.
- Tools:
  - `get_simulation_result(id)`
  - `get_top_changed_nodes`
  - `get_skill_gaps`
  - `get_link_predictor_attributions` (from §6)
- Claude writes a plain-language rationale ("closeness of team rises 0.04 ± 0.01 mainly because the candidate bridges the data and infra sub-groups…").
- Citations can ground claims in the simulation JSON passed as a document. Because citations and structured outputs don't mix, use two calls: (a) a cited narrative, (b) structured fields.

**5. Evals for the NLP agent (needs a gold set, no hire outcomes)**
- 100-200 anonymised transcripts / GitHub profiles with hand-labelled canonical skills.
- Metrics:
  - span F1
  - linking accuracy@1/@5
  - seniority accuracy
  - hallucinated-skill rate (skills with no evidence quote)
- Run in CI on model or prompt changes, with an LLM-as-judge only for evidence faithfulness.

**6. Data protection**
- Transcripts and CVs are personal data. Check ZDR eligibility and retention settings before sending them.
- Some newest tiers (Fable 5.2) require 30-day retention, according to Anthropic's reference.

### Gaps
- The model table comes from Anthropic's bundled API reference cached 2026-11-03, not from a live fetch of the models page in this session. Re-check the live page before pinning.
- Exact prompt-cache minimum token thresholds per model, and whether the STAS taxonomy JSON is large enough to cache, were not measured.

---

## 5. Predictive modelling for attrition and time-to-productivity

### Takeaway
Survival analysis (Kaplan-Meier, Cox PH, Random Survival Forests) is the right formalism for both attrition and ramp-up time, because most employees are right-censored: they are still employed, or still ramping. The research evidence on ramp-up says **proximity to the core team, mentorship and team interaction** speed up new hires. That maps directly onto STAS's graph features, such as the candidate's predicted distance to core nodes. However, both models need **labelled outcome data STAS does not have**: tenure and exit dates, and per-engineer productivity time series.

### Cited Findings
**Ramp-up (time-to-productivity)**
- Microsoft (ISEC '17), "Ramp-up Journey of New Hires": new hires **in proximity to the core development team** and those **with prior internship experience** performed better early on. — [Microsoft Research](https://www.microsoft.com/en-us/research/?p=630489)
- Microsoft case study (32 developers moving teams, 15 managers): mentoring, team interaction and well-planned early tasks helped ramp-up, while poor documentation and setup slowed it. — [arXiv 2103.05055](https://www.arxiv.org/pdf/2103.05055)
- Google (IEEE Software 2023, "Developer Productivity for Humans, Part 5"):
  - Ramp-up metrics were built to evaluate interventions such as orientation programs and the pandemic.
  - Normalised active coding time per LOC and normalised submitted LOC were reasonable proxies for ramp-up time.
  - — [Google Research](https://research.google/pubs/developer-productivity-for-humans-part-5-onboarding-and-ramp-up/)
- Industry, not peer reviewed: Pluralsight Flow reports an average ~6 months to full ramp, with faster firms at 3-4 months and slower at 11-12 months. — [Pluralsight](https://pluralsight.com/product/flow/flow-academy/how-to-improve-onboarding-and-decrease-your-software-engineer-ramp-time)

**Attrition / survival analysis**
- A 2025 study compares Kaplan-Meier, Cox PH and Random Survival Forests on 1,480 employees using Python `lifelines` and `scikit-survival`. It notes that standard classifiers ignore censoring. — [JAIEP article](https://jaiep.journals.ekb.eg/article_458957.html)
- RFRSF / CoxRF hybrid methods combine survival analysis for censored data with ensembles and report improved turnover prediction. — [Springer 2020](https://link.springer.com/doi/10.1007/978-3-030-62008-0_35); [AMiner CoxRF](https://aminer.org/pub/5ea0166691e01173f5bbf761/coxrf-employee-turnover-prediction-based-on-survival-analysis)
- Tutorial example: a conditional survival forest on an IBM-style attrition dataset, giving individual survival curves. — [PySurvival tutorial](https://square.github.io/pysurvival/tutorials/employee_retention.html)

### Inferences
**Time-to-value**
- STAS's current "time-to-value" output could be grounded in a ramp-up survival model:
  - event = engineer reaches team-median weekly PRs merged / review count
  - covariates = predicted shortest-path distance to core nodes (closeness), skill overlap with the team, mentor availability (high-degree neighbours with matching skills), seniority
- Kafka telemetry already contains the needed signals for *existing* engineers' first 90 days, *if* hire dates are recorded. Label creation is retrospective, with no new data collection beyond hire dates.
- Medium difficulty: `lifelines` CoxPH, `scikit-survival` RSF. Extends `apps/api/services/attrition_service.py` and `simulation/`.

**Attrition**
- Attrition needs exit dates. These are HR data, sensitive, likely few events per org, and therefore low statistical power.
- With fewer than ~50 exit events, prefer a simple Cox model with a handful of graph covariates (degree change, betweenness load / bus-factor burden, isolation) and report wide CIs.
- Don't train RSF or deep survival models at that size. This is an inference from standard events-per-variable guidance, not sourced here.

**Monte Carlo integration**
- Sample ramp-up time from the fitted survival curve per iteration, replacing any fixed assumption. This keeps determinism per seed.

**Fairness**
- Attrition predictions about *individuals* used in hiring are high-risk, as are protected-attribute proxies like career gaps. Keep the attrition model team-level ("does this hire reduce bus-factor exposure?") rather than "will this candidate quit".

### Gaps
- I didn't open the full Microsoft and Google papers. The findings are from abstracts and summaries.
- No source quantifies how much graph-position features predict ramp-up beyond "proximity to core team". STAS would need to validate this on its own data.
- I found no public dataset linking collaboration graphs to tenure that could be used for pretraining.

---

## 6. Explainability for graph models and regulatory context

### Takeaway
If STAS moves from transparent heuristics to learned predictors, it needs explanations at two levels:
- **feature-level**: SHAP on the tabular link-prediction/GBM features
- **structure-level**: GNNExplainer / Captum via PyG's `torch_geometric.explain`, if a GNN is adopted

Hiring-tool regulation such as NYC Local Law 144 bias audits makes explanations and disparate-impact testing a product requirement, not a nice-to-have.

### Cited Findings
- PyG ships `gnn_explainer_link_pred.py`, which uses GNNExplainer for link prediction (Cora, `RandomLinkSplit`), and `captum_explainer_hetero_link.py` for heterogeneous link prediction. — [PyG explain examples README](https://sources.debian.org/src/pytorch-geometric/2.7.0-1/examples/explain/README.md); [gnn_explainer_link_pred.py](https://sources.debian.org/src/pytorch-geometric/2.6.1-7/examples/explain/gnn_explainer_link_pred.py)
- PyG's `CaptumExplainer` wraps Captum attribution methods, such as Integrated Gradients, for homogeneous and heterogeneous models. `Explainer` supports `explanation_type` `model` versus `phenomenon`. The docs warn the explain API may still change. — [PyG explain tutorial](https://pytorch-geometric.readthedocs.io/en/2.4.0/tutorial/explain.html); [PyG 2.8 docs source](https://pytorch-geometric.readthedocs.io/en/2.8.0/_sources/tutorial/explain.rst.txt)
- GNNExplainer original paper — [Ying et al. 2019, arXiv 1903.03894](https://arxiv.org/abs/1903.03894) (canonical; not re-fetched)
- NYC Local Law 144:
  - requires an annual independent bias audit of automated employment decision tools used for hiring or promotion in NYC, covering disparate impact by sex, race and ethnicity
  - requires a public summary with selection/scoring rates
  - penalties run from $375 to $1,500 per violation
  - — [Deloitte](https://www2.deloitte.com/us/en/pages/audit/articles/nyc-local-law-144-algorithmic-bias.html); [Epstein Becker Green](https://www.ebglaw.com/workforce-bulletin/taking-stock-of-new-york-citys-automated-employment-decision-tools-law)
- A December 2025 NY State Comptroller audit found the city's LL144 enforcement "ineffective", and employers are cautioned not to assume vendor audits are compliant. — [DLA Piper, Jan 2026](https://www.dlapiper.com/en/insights/publications/2026/01/critical-audit-of-nyc-ai-hiring-law-signals-increased-risk-for-employers)

### Inferences
**Phase 1 (GBM link predictor)**
- Use `shap.TreeExplainer` on the pairwise features. Return the top contributing features per predicted candidate edge, e.g. "predicted to review with Alice because both own the Kafka consumers and Alice is the main infra hub".
- Surface these in the web A/B simulator and pass them to the Claude explainer (§4).
- Low difficulty.

**Simulation-level explanation (no ML needed)**
- Run ablations: remove each predicted candidate edge, re-run the mean-graph closeness, and attribute ΔCC to edges. This is a Shapley-style decomposition over a handful of edges.
- It is cheap because `_mean_graph` already exists.

**Phase 3 (GNN)**
- Use PyG `Explainer` with `GNNExplainer` for edge masks on the candidate's computation subgraph.
- Use it as a debugging aid. GNN explanations are known to be unstable, and they should not be the sole justification shown to candidates. This is an inference; stability literature was not searched here.

**Compliance**
- If STAS outputs influence hiring decisions for NYC roles, LL144 bias audits apply. EU AI Act Annex III also lists employment/recruitment AI as high-risk; this is from background knowledge, and current obligations and dates were not verified in this session.
- STAS needs:
  - logging of scores per candidate
  - demographic-free inputs
  - an impact-ratio report
- The skill-based link predictor could proxy protected attributes, e.g. through university or bootcamp-specific skills, so audit it.

### Gaps
- EU AI Act high-risk obligations and the application date for recruitment systems were not confirmed by the searches. They need a dedicated legal source, especially given reported 2025-26 "digital omnibus" timeline changes, which are unverified here.
- I did not find studies on the stability or faithfulness of GNNExplainer on very small graphs.
- Whether STAS legally counts as an "AEDT" depends on how its output is used (a "substantially assisting" decision standard). That is a legal question beyond this research.
