# Engineering / data-platform techniques to scale, harden and extend STAS

Repo anchors checked (2026-12-12): `apps/api/services/simulation_engine.py` runs `SimulationEngine` (1,000 iterations default) via `asyncio.to_thread` inside the API process and caches in Redis; `pipelines/kafka/` has Avro schemas for `pr_review_event`, `slack_thread_event`, `jira_block_event` plus webhook source connectors (GitHub/Slack/Jira JSON); `pipelines/airflow/dags/graph_rebuild.py` rebuilds edge weights nightly and takes a centrality snapshot via a custom `Neo4jSnapshotOperator`, comparing the last two snapshots; docker-compose pins `neo4j:5.19-community`, `apache/kafka:3.7.0`, `apache/airflow:2.8.0`, `redis:7`. Difficulty scale: S (days), M (1–3 weeks), L (month+). Scope target: ≤500 nodes/team, a few thousand/org.

## 1. Temporal graph storage, snapshots and time travel

### Takeaway
Stay on Neo4j Community and add valid-time intervals on edges (`valid_from`/`valid_to`) plus a transaction-time field written by the consumer; that gives "graph as of T" queries without a new database. Neo4j-native CDC is Enterprise-only, so event sourcing must come from the Kafka topics STAS already owns (they are the source of truth), not from the DB.

### Cited Findings
- Neo4j's official versioning guidance: give entities `validFrom/validTo` so you can ask "what was valid at time T" (snapshots, diffs, traversals); changing state means duplicating the node with a new interval, and Neo4j concedes duplicated data is unavoidable — [Neo4j docs: Versioning](https://neo4j.com/docs/getting-started/data-modeling/versioning/)
- Neo4j developer blog pattern: separate the stable identity node from its state nodes, link with a time-ranged relationship; covers retroactive (bitemporal) corrections — [Medium/Neo4j: temporal versioning](https://medium.com/neo4j/keeping-track-of-graph-changes-using-temporal-versioning-3b0f854536fa)
- Community pattern for "graph as of T": filter `r.StartDate <= $T AND (r.EndDate IS NULL OR r.EndDate > $T)` — [DEV: temporal versioning in Neo4j](https://dev.to/satyam_shree_087caef77512/a-practical-guide-to-temporal-versioning-in-neo4j-nodes-relationships-and-historical-graph-1m5g)
- Academic note: Neo4j temporal types give valid-time semantics at property level but no transaction-time tracking (must be modelled by hand) — [arXiv 2304.12212](https://arxiv.org/pdf/2304.12212v1); see also [Towards Temporal Graph Databases](https://arxiv.org/pdf/1604.08568) and [Efficient Snapshot Retrieval over Historical Graph Data](https://arxiv.org/pdf/1207.5777) (DeltaGraph-style snapshot+delta storage)
- Neo4j CDC (5.13+) requires Enterprise Edition or Aura Enterprise; not available in Community; the Kafka source connector can only use the "custom query" strategy on Community. CDC source connector declares exactly-once from v5.2.0 — [Neo4j Kafka connector: CDC quickstart](https://neo4j.com/docs/kafka/current/source/quickstart-cdc/), [CDC strategy](https://neo4j.com/docs/kafka/current/source/cdc/)
- Neo4j Community vs Enterprise: Enterprise adds backups (online), clustering, failover; forum reports Community uses the slotted Cypher runtime vs Enterprise's pipelined runtime — [Neo4j operations manual intro](https://neo4j.com/docs/operations-manual/current/introduction/index.html), [community forum](https://community.neo4j.com/t/neo4j-community-edition-limitations-deep-dive/71005)
- GDS Community caps algorithm concurrency at 4 regardless of DB edition; all algorithms are available in Community; GDS EE (separate license) lifts the cap and adds cluster/operational features — [GDS introduction](https://neo4j.com/docs/graph-data-science/current/introduction/)
- Kùzu (embedded Cypher graph DB, often cited as a Neo4j alternative): repo archived 10 Oct 2025 (final 0.11.3); Apple's acquisition disclosed Feb 2026 — [The Register](https://www.theregister.com/2025/10/14/kuzudb_abandoned/), [U. Waterloo news](https://uwaterloo.ca/computer-science/news/waterloo-based-graph-database-start-up-kuzu-acquired-apple). A maintainer forum post points to a fork "LadybugDB" (unverified) — [Julia discourse](https://discourse.julialang.org/t/kuzudb-or-general-graphdbs/133139.md)
- Memgraph markets a production-ready open-source Community Edition (in-memory, Cypher-compatible) as an alternative — [Memgraph blog](https://memgraph.com/blog/get-a-feature-rich-open-source-community-edition-graph-database-ready-for-production) (vendor source)

### Inferences
- **T1 Valid-time edges (S–M, `graph/` migrations, `pipelines/kafka/consumers/base.py`, `GraphService`)**: add `valid_from`, `valid_to`, `recorded_at` to `REVIEWED`/`HELPED`/etc. relationships; never overwrite weights — close the interval and open a new one. Enables "simulate this candidate against the team as of Q2" and honest backtesting.
- **T2 Snapshot as materialised artefact (S, `neo4j_snapshot` operator)**: today's snapshot stores centrality; also persist the edge list (Parquet in object storage, keyed by `snapshot_id` + content hash). Lets simulations reference an immutable snapshot (see §6 reproducibility) and lets the Airflow topology-change check diff full edge sets, not just a scalar.
- **T3 Event sourcing from Kafka (M)**: since STAS consumers already are idempotent (`ProcessedEvent`), the Kafka topics (with long/compacted retention or a raw archive to S3) can be the event log; Neo4j becomes a rebuildable projection. Rebuild = replay from offset 0 into a fresh DB. Cheaper than waiting for Enterprise CDC.
- **When Community bites**: no online backup/clustering (HA), 4-core GDS cap, no CDC, no role-based access control. At ≤ few thousand nodes none of these is a compute problem; HA/backup is the realistic trigger. Swapping DB (Memgraph, TigerGraph) is overkill at this scale; Kùzu is no longer a safe bet given archival. graph-tool is a library, not a store — relevant for compute (§2), not storage.

### Gaps
- Did not verify current Neo4j Community licence features for 2026.x calendar releases (e.g. whether any CDC/backup features moved to Community).
- No primary benchmark found comparing Memgraph vs Neo4j at STAS scale; TigerGraph not researched (judged overkill).

## 2. Scaling simulation compute

### Takeaway
At ≤500 nodes the bottleneck is Python-level loops over 1k iterations, not algorithmic complexity: move simulations out of the request process to a job queue (arq fits the asyncio/Redis stack), and vectorise each iteration with SciPy sparse BFS or igraph/graph-tool. GPU (nx-cugraph) is overkill and does not even support closeness.

### Cited Findings
- NetworkX dispatches to installed backends via `backend=` kwarg, `NX_CUGRAPH_AUTOCONFIG=True` env, or type-based dispatch — [nx-cugraph: How it works](https://docs.nvidia.com/cugraph/latest/nx_cugraph/how-it-works/)
- nx-cugraph supported centrality list: betweenness, degree, edge betweenness, eigenvector, katz (in/out degree); **closeness_centrality not listed** — [nx-cugraph supported algorithms](https://docs.nvidia.com/cugraph/latest/nx_cugraph/supported-algorithms/); NVIDIA blog on GPU NetworkX — [NVIDIA developer blog](https://developer.nvidia.com/blog/accelerating-networkx-on-nvidia-gpus-for-high-performance-graph-analytics)
- graph-tool's own benchmark (2020, vendor): faster than igraph single-threaded; NetworkX ~40–250× slower than graph-tool — [graph-tool performance](https://graph-tool.skewed.de/performance.html)
- Independent 2019 benchmark: graph-tool and NetworKit won most tests; all C/C++-backed libraries ~an order of magnitude faster than NetworkX — [timlrx benchmark v2](https://www.timlrx.com/blog/benchmark-of-popular-graph-network-packages-v2), [code](https://GitHub.com/timlrx/graph-benchmarks)
- 2025 study: NetworkX slower in most benchmarks than graph-tool and igraph — [Springer SNAM 2025](https://link.springer.com/article/10.1007/s13278-025-01409-y)
- NetworKit: exact closeness O(nm); KADABRA approximate betweenness claimed fastest multithreaded — [NetworKit paper](https://arxiv.org/pdf/2209.13355), [centrality API](https://networkit.github.io/dev-docs/python_api/centrality.html)
- Incremental closeness (Sarıyüce et al., IEEE BigData 2013) updates closeness on edge insert/delete with level-based filtering; NetworkX implements it as `incremental_closeness_centrality` but **only for undirected, unweighted graphs** — [arXiv 1303.0422](https://arxiv.org/pdf/1303.0422.pdf), [NetworkX docs](https://networkx.org/documentation/networkx-2.4/reference/algorithms/generated/networkx.algorithms.centrality.incremental_closeness_centrality.html)
- Fully-dynamic top-k closeness (uses harmonic closeness because classic closeness is undefined on disconnected graphs) — [Bisenius et al., arXiv 1710.01143](https://arxiv.org/abs/1710.01143v1); dynamic betweenness updates — [Faster Betweenness Centrality Updates in Evolving Networks, arXiv 1704.08592](https://arxiv.org/pdf/1704.08592)
- Job queues (practitioner sources, directional): arq is asyncio-native, Redis-only, recommended for async FastAPI; Celery is mature with chains/chords but awkward async; Dramatiq is LGPL-3.0 — [DEV 2026 decision guide](https://dev.to/datanestdigital/background-jobs-in-python-celery-vs-rq-vs-dramatiq-vs-arq-2026-decision-guide-37m6), [Judoscale](https://judoscale.com/blog/choose-python-task-queue), [Encore: Celery alternatives](https://encore.dev/articles/celery-alternatives)

### Inferences
- **C1 Job queue (M, `apps/api/services/simulation_engine.py`, `routers/simulation.py`, new `worker` deployment in Helm)**: `asyncio.to_thread` keeps CPU work in the API pod under the GIL; 2–3 concurrent simulations will starve request handling. arq on the existing Redis: API enqueues `run_simulation(team_id, candidate, seed, snapshot_id)`, worker publishes progress to a Redis pub/sub channel, SSE endpoint relays it. Scale workers via HPA on queue depth. Celery only if workflows become complex; Ray/Dask = overkill at this graph size (they shine for multi-node parallelism).
- **C2 Vectorise iterations (S–M, `simulation/monte_carlo.py`, `simulation/metrics.py`)**: for n≤500, all-pairs shortest paths via `scipy.sparse.csgraph.shortest_path` (Dijkstra, C-implemented) on a CSR matrix per perturbed graph, then closeness = row-reduction with Wasserman-Faust correction. Expected order-of-magnitude speedup over NetworkX per the benchmarks above (inference; must verify locally with graph-math-reviewer to preserve WF normalisation and per-seed determinism). Use `numpy.random.Generator(PCG64(seed)).spawn()` per iteration so parallel workers stay deterministic.
- **C3 Exploit structure**: Monte Carlo inserts one candidate node into a fixed base graph — only distances through the new node change. Compute base APSP once; for each perturbed sample, d'(u,v)=min(d(u,v), d(u,c)+d(c,v)) is O(n²) instead of O(n·m log n) when perturbation only touches candidate edges. Inference — valid only if Poisson perturbation is restricted to candidate edges; check the engine.
- **C4 Incremental centrality for live telemetry (M)**: for the dashboard (not the sim), update closeness on each Kafka edge event instead of nightly recompute. The NetworkX implementation is unweighted-only, so STAS's weighted edges would need a custom or harmonic variant; probably not worth it below ~5k nodes where full recompute is sub-second.
- **C5 Cache key discipline (S)**: key Redis results by `(snapshot_id, candidate_hash, seed, n_iter, engine_version)` so cache hits are exact and invalidate on rebuild.
- GPU: overkill and closeness unsupported in nx-cugraph; also adds CUDA images to k8s.

### Gaps
- No measured runtime of STAS's current engine; recommendation magnitude is inferred from general benchmarks.
- Did not verify the nx-parallel backend's closeness support or current graph-tool pip availability on Windows (graph-tool is conda/Linux-friendly; not verified here).

## 3. Streaming: incremental aggregation, CDC, schemas, exactly-once

### Takeaway
STAS's current at-least-once + idempotent-sink design (ProcessedEvent dedupe) is the right pattern for a Neo4j sink; Kafka EOS transactions only help Kafka→Kafka hops. Biggest wins: a real Schema Registry with BACKWARD_TRANSITIVE compatibility enforced in CI, and a small windowed-aggregation stage (Bytewax/Quix/Faust-style Python, or Flink only if a JVM team exists) that turns raw events into decayed edge weights.

### Cited Findings
- Kafka transactions: offsets are a topic write, so atomic read-process-write is possible; consumers with `isolation.level=read_committed` skip aborted/open transactional records; Kafka Streams enables EOS via `processing.guarantee` — [Confluent: Transactions in Apache Kafka](https://www.confluent.io/en-gb/blog/transactions-apache-kafka/), [Spring blog on EOS](https://spring.io/blog/2023/10/16/apache-kafkas-exactly-once-semantics-in-spring-cloud-stream-kafka)
- Schema Registry: default compatibility is BACKWARD (checks against last version) — chosen so consumers can rewind to topic start; BACKWARD_TRANSITIVE checks against all previous versions; consumers upgrade first for BACKWARD modes; Kafka Streams only supports BACKWARD — [Confluent schema evolution](https://docs.confluent.io/platform/current/schema-registry/fundamentals/schema-evolution.html)
- Neo4j Kafka connector sink supports a CDC strategy (replicating changes into Neo4j) and source CDC is Enterprise-only — [Neo4j sink CDC](https://www.neo4j.com/docs/kafka/current/sink/cdc/), [source CDC](https://neo4j.com/docs/kafka/current/source/cdc/)

### Inferences
- **K1 Schema Registry + CI gate (S, `pipelines/kafka/serialization.py`, `.github/workflows/ci.yml`)**: run Apicurio or Confluent SR in compose; set subjects to BACKWARD_TRANSITIVE (matches CLAUDE.md rule "Avro changes must be backward compatible"; transitive protects replays from offset 0 needed for event sourcing T3). Add a CI step that tests new `.avsc` files against the registry compatibility endpoint.
- **K2 Exactly-once is not needed end-to-end**: the sink is Neo4j, outside Kafka's transaction scope; idempotent MERGE keyed by event id (already present) gives effectively-once. Use EOS only if a Kafka→Kafka aggregation stage (K3) is added.
- **K3 Windowed edge aggregation (M, new `pipelines/streams/`)**: compute per-(u,v) exponentially-decayed interaction counts in tumbling windows and emit `edge_weight_updated` events; the nightly `rebuild_edge_weights` task then becomes a reconciliation job. Python options keep the team monolingual; Flink is overkill at these volumes (a few thousand people produce at most thousands of events/hour). Inference: no benchmark sourced.
- **K4 Debezium**: only relevant if STAS reads from a relational HRIS DB (e.g., Postgres employee directory) — CDC that into Kafka for org-chart changes; not needed for Neo4j itself.
- **K5 Raw archive (S)**: sink raw topics to object storage (Kafka Connect S3 sink or a tiny consumer) to enable replay beyond retention.

### Gaps
- Bytewax/Quix Streams current maintenance status (2026) not verified in this session.
- Did not confirm whether `apache/kafka:3.7.0` image config in compose already sets idempotent producer defaults (Kafka 3.x defaults `enable.idempotence=true`; not re-verified here).

## 4. Ingestion breadth and API/webhook hygiene

### Takeaway
Webhooks first, polling only for backfill. Respect GitHub's 10-second ack window by enqueuing to Kafka immediately (STAS already does via connectors), dedupe on `X-GitHub-Delivery`, and run a scheduled redelivery sweep. Slack's 2025 rate-limit cut makes history backfill impractical for non-Marketplace distributed apps — rely on Events API, or run as an internal/customer-built app.

### Cited Findings
- GitHub: expects a 2XX within 10 s (GitHub.com; GHES 30 s); otherwise delivery marked failed. `X-GitHub-Delivery` is unique per delivery and identical on redelivery (use for dedupe/replay protection). GitHub does **not** auto-redeliver failed deliveries — redeliver manually or via scheduled script using the REST API — [GitHub: best practices for webhooks](https://docs.github.com/en/enterprise-server@3.23/webhooks/using-webhooks/best-practices-for-using-webhooks), [Handling failed deliveries](https://docs.github.com/webhooks/using-webhooks/handling-failed-webhook-deliveries); Hookdeck notes redelivery window of past 3 days — [Hookdeck guide](https://hookdeck.com/webhooks/github/guide-duplicates-ordering-retries-timeouts.md)
- GitHub REST: prefer webhooks over polling; authenticated requests get higher limits; make requests serially; conditional requests (ETag) only save quota on 304; continuing while rate-limited may get the integration banned — [GitHub REST best practices](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api), [REST rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)
- Slack (29 May 2025): for commercially distributed non-Marketplace apps, `conversations.history` and `conversations.replies` dropped to Tier 1 — 1 request/min, 15 messages/request — for new apps/installs; internal customer-built apps and Marketplace apps unaffected — [Slack changelog](https://docs.slack.dev/changelog/2025/05/29/rate-limit-changes-for-non-marketplace-apps), [FAQ](https://api.slack.com/changelog/2025-05-terms-rate-limit-update-and-faq), [Rate limits](https://docs.slack.dev/apis/web-api/rate-limits). Third-party sources claim existing installs lost the grace period on 3 Mar 2026 — [DEV](https://dev.to/helen_mireille_47b02db70c/slack-just-throttled-your-openclaw-agent-you-probably-havent-noticed-yet-d4) — not confirmed by an official Slack page found.
- Microsoft Teams via Microsoft Graph change notifications: subscribe per channel (`/teams/{id}/channels/{id}/messages`) or tenant-wide (`/teams/getAllMessages`); channel message subscriptions max 60 min lifetime and must be renewed; endpoint validated before notifications flow — [Teams chatMessage notifications](https://learn.microsoft.com/graph/teams-changenotifications-chatmessage), [Change notifications overview](https://learn.microsoft.com/graph/change-notifications-overview)

### Inferences
- **I1 Redelivery sweeper (S, new Airflow task in `telemetry_health.py`)**: list failed GitHub hook deliveries hourly and redeliver; idempotency already makes replays safe.
- **I2 Code-ownership edges (S–M, new Airflow DAG)**: parse `CODEOWNERS` and `git blame`/commit history per path to build `OWNS`/`TOUCHES` edges (person↔module); this enables bus-factor per module and lets the candidate's skill vector map onto ownership gaps. Batch job, not streaming. (GitHub CODEOWNERS doc not fetched in this session.)
- **I3 Teams (M)**: a subscription-renewal job (every <60 min) is mandatory; model as an Airflow sensor or a small k8s CronJob.
- **I4 GitLab / Linear / Google Calendar (M each)**: all offer webhooks/push; normalise into the existing Avro event envelopes (`pr_review_event` generalises to GitLab MR approvals; Linear issue relations → `jira_block_event`). Calendar meetings are the most privacy-sensitive source — ingest only co-attendance counts, never titles (see §5).
- **I5 Source-agnostic envelope (S)**: introduce a common `collaboration_event` Avro record (`source`, `actor_pseudo_id`, `counterpart_pseudo_id`, `kind`, `ts`, `weight_hint`) so each new connector is a mapper, not a new consumer.

### Gaps
- GitLab webhook timeouts/retry rules, Linear webhook signing, Google Calendar push-notification channel expiry and Jira Cloud webhook limits were not researched in this session (search budget).
- GitHub primary rate-limit numeric values (e.g., 5,000/h for user tokens) not confirmed from fetched text.

## 5. Privacy-by-design for workplace analytics

### Takeaway
Adopt the Viva Insights pattern as a baseline: pseudonymise identities at ingestion, enforce a minimum group size (≥5) on any aggregate shown to managers, and add differential privacy for org-level statistics. Individual-level centrality of named employees is the core privacy risk of STAS and needs explicit policy (purpose limitation, retention, access), not just technical controls.

### Cited Findings
- Viva Insights replaces email addresses with cryptographically obscured strings when processing Microsoft 365 data — [Privacy considerations for Viva Insights](https://learn.microsoft.com/en-us/viva/insights/privacy/privacy-considerations)
- Minimum group size cannot be set below 5; older docs give default 5; a 2024 blog says Copilot Dashboard default is 10 (min 5) — sources differ by product/date — [Customize privacy settings](https://learn.microsoft.com/en-us/viva/insights/advanced/setup-maint/privacy-settings), [What's new in Viva Insights](https://techcommunity.microsoft.com/blog/viva_insights_blog/whats-new-in-viva-insights/4164282)
- Viva org insights combine minimum group sizes, differential privacy, and masked distributions — [Org trends](https://learn.microsoft.com/viva/insights/org-team-insights/org-trends)
- Edge-DP vs node-DP: edge privacy protects presence of one edge (fits "one collaboration"); node privacy protects a whole person and is much harder; degree histograms are feasible under edge-DP since one edge changes only two degrees (≤4 histogram counts) — [Private Graph Data Release survey, arXiv 2107.04245](https://arxiv.org/pdf/2107.04245), [DP in SNA survey, arXiv 2010.02973](https://arxiv.org/pdf/2010.02973), [Wikipedia: DP analysis of graphs](https://en.wikipedia.org/wiki/Differentially_private_analysis_of_graphs)
- Hay et al. edge-DP degree distribution release — cited in [arXiv 1809.02575](https://arxiv.org/pdf/1809.02575.pdf); recent local node-DP work (2026 preprint) — [arXiv 2602.15802](https://arxiv.org/html/2602.15802v1)

### Inferences
- **P1 Pseudonymisation at the edge (S–M, `pipelines/kafka/models.py`, connectors)**: HMAC-SHA256(identity, tenant key from Vault) before events hit Kafka; keep the re-identification table in a separate, access-controlled store. Rotating the key = crypto-shredding for retention.
- **P2 k-threshold on aggregates (S, `routers/analysis.py`, silo/bus-factor dashboard)**: suppress any team/cluster metric with <5 people (Viva floor). Note STAS teams are often <5 — team-level dashboards would be blank, which is a product decision to surface.
- **P3 DP for org-level stats (M)**: Laplace/Gaussian noise on degree histograms, cross-team edge counts, silo-risk counts under edge-DP using OpenDP's measurement primitives (OpenDP has no graph-specific transformations found — sensitivity must be derived manually). Do **not** apply DP to the candidate simulation itself (individual decision, utility loss).
- **P4 Data minimisation & retention (S)**: store interaction counts and timestamps only — no message text, PR titles, meeting subjects; TTL on raw events (e.g., 90 days) with aggregates kept longer; per-person opt-out flag honoured in projection. Document a DPIA (GDPR Art. 35 likely applies to systematic employee monitoring — inference, not legal advice).
- **P5 Access**: candidate-graph views should require role-scoped Clerk claims; CLAUDE.md already flags `/admin/*` as unauthenticated — fix first.

### Gaps
- OpenDP's current graph support not verified (search returned nothing OpenDP-specific).
- No source fetched on EU AI Act classification of employment/hiring AI (high-risk category) — relevant and should be covered by a legal/compliance researcher.

## 6. MLOps, experimentation and reproducibility

### Takeaway
A simulation is reproducible only if (snapshot_id, seed, engine version, parameters) are all pinned. Record those as an MLflow-style run per simulation; a full feature store is overkill — a versioned Parquet snapshot of node features per `snapshot_id` suffices.

### Cited Findings
- STAS already promises determinism per seed (CLAUDE.md) and takes nightly snapshots (`graph_rebuild.py`) — repo inspection.
- Snapshot+delta storage for historical graphs is a known technique for efficient retrieval — [Efficient Snapshot Retrieval over Historical Graph Data](https://arxiv.org/pdf/1207.5777)

### Inferences
- **M1 Run manifest (S, `simulation/models.py`, Redis/Postgres)**: persist `{snapshot_id, edge_list_hash, seed, n_iter, engine_git_sha, params, nlp_model_id, prompt_hash}` with every `SimulationResult`; expose in the shareable report. NLP agent output (claude-sonnet-4-20250514) is non-deterministic — cache the extracted profile and reference it by hash so re-runs reuse it.
- **M2 Experiment tracking (S–M)**: MLflow tracking server (Postgres already in compose for Airflow) to log calibration experiments of Poisson rates / time-to-value model; MLflow Model Registry for the time-to-value/attrition models (`attrition_service.py`). Feast or similar feature store: overkill at this scale.
- **M3 Backtesting = the real A/B test (M)**: with valid-time edges (T1), replay past hires: simulate at hire date using the snapshot before, compare predicted vs observed closeness at +3/+6 months. This is the credible validation path; online A/B testing of hiring decisions is ethically and statistically impractical (tiny n).
- **M4 Golden-seed regression tests (S, `simulation/tests/`)**: freeze small fixture graphs + seeds and assert exact outputs so refactors (e.g., SciPy vectorisation C2) can't silently change results.

### Gaps
- MLflow/Feast documentation not fetched this session; recommendations rely on general knowledge — verify current MLflow 3.x features before adoption.
- No literature found on validating hiring-network simulations against outcomes.

## 7. Frontend: large/dynamic graphs, diffing, accessibility

### Takeaway
At ≤500 nodes per team, react-force-graph-2d (canvas) is adequate (ADR-002); WebGL (sigma.js, cosmos.gl) only matters for org-wide views of thousands of nodes. The higher-value work is before/after diff rendering with stable layouts and an accessible tabular alternative.

### Cited Findings
- cosmos.gl: layout and rendering entirely on GPU shaders; claims real-time simulation of hundreds of thousands of nodes/links; v3 moved to luma.gl/WebGL2; fails on Android devices lacking `OES_texture_float`; licence statements conflict across listings — [cosmos.gl GitHub](https://github.com/cosmosgl/graph), [README](https://raw.githubusercontent.com/cosmograph-org/cosmos/main/README.md)
- sigma.js: WebGL renderer built on graphology; layouts come from graphology libraries (no GPU layout); v4 in beta — [sigmajs.org](https://sigmajs.org), [v4 site](https://v4.sigmajs.org/)
- Anecdote from cosmos.gl's author: a 7k-node/166k-edge network overwhelmed sigma.js (interested party) — [Stanford CESTA](https://cesta.stanford.edu/news/seeing-shape-knowledge-network-graphs-text-embeddings-and-cosmograph)
- Older comparison of JS graph libraries and WebGL limits (~10k nodes on 2015 hardware, dated) — [DEV: comparison of JS graph libraries](https://dev.to/timlrx/a-comparison-of-javascript-graph-network-visualisation-libraries-34a8)

### Inferences
- **F1 Before/after diff (M, `apps/web` simulator)**: compute layout once for `G_base`, pin node positions (`fx/fy`), then insert candidate and animate only the new node + changed edges; colour nodes by Δcloseness (diverging palette) and fade unchanged edges. Avoids the "whole graph reshuffles" problem that destroys comparability.
- **F2 Org-scale view (M–L)**: for >2–3k nodes, aggregate to team-level super-nodes (community detection in GDS) before switching renderer; switching to sigma.js/cosmos.gl would change ADR-002 and must be a new ADR. cosmos.gl licence must be checked before commercial use.
- **F3 Accessibility (S–M)**: canvas graphs are invisible to screen readers — provide a synchronised data table (nodes, Δcloseness, CI, silo-risk), keyboard focus traversal of nodes, text summary ("Candidate raises team closeness by X [CI]"), and non-colour encodings (shape/stroke) for risk. (No WCAG-specific graph source fetched in this session.)
- **F4 SSE progress → partial histograms (S)**: stream the running distribution (every 100 iterations) so the CI visibly converges; pairs naturally with the worker/pub-sub design in C1.

### Gaps
- No primary benchmark of react-force-graph-2d vs WebGL renderers at 500–5,000 nodes found.
- deck.gl's graph layers and WAI-ARIA guidance for complex images were not researched (budget).
