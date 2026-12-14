/**
 * TypeScript interfaces mirroring the backend Pydantic models.
 * These are the canonical shapes for all data crossing the API boundary.
 * Never pass raw fetch response objects into components — always cast to these types.
 */

export type Seniority = "junior" | "mid" | "senior" | "staff"

export type RelationshipType =
  | "REVIEWS_PR_OF"
  | "RESOLVES_DOUBT_FOR"
  | "BLOCKS_TICKET_OF"
  | "PAIR_PROGRAMS_WITH"
  | "SHARES_DOMAIN_WITH"

export type GraphPosition =
  | "knowledge hub"
  | "cross-team connector"
  | "domain specialist"
  | "emerging contributor"
  | "generalist"

// ── Graph entities ────────────────────────────────────────────────────────────

export interface EngineerNode {
  id: string
  name: string
  skills: string[]
  seniority: Seniority
  team: string
  hired_at?: string | null  // ISO-8601 (ADR-008)
  left_at?: string | null
}

export interface GraphEdge {
  source_id: string
  target_id: string
  relationship: RelationshipType
  weight: number
  count?: number | null     // interactions behind the weight (ADR-008)
  first_ts?: string | null  // ISO-8601 business time of the first interaction
  last_ts?: string | null
  decayed_weight?: number | null  // ADR-009: Σ exp(−age/τ); null → use weight
}

export interface GraphSnapshot {
  team_id: string
  snapshot_id: string
  captured_at: string  // ISO-8601
  nodes: EngineerNode[]
  edges: GraphEdge[]
  as_of?: string | null      // set for an as-of (historical) snapshot
  window_days?: number | null
  known_at?: string | null
  decay_tau_days?: Record<string, number | null> | null  // ADR-009, by relationship type
  decay_reference_at?: string | null
}

export interface CentralityScore {
  engineer_id: string
  closeness: number
  betweenness: number
  degree: number
}

export interface SnapshotMeta {
  snapshot_id: string
  team_id: string
  captured_at: string
  node_count: number
  edge_count: number
}

// ── Candidate ─────────────────────────────────────────────────────────────────

export interface SkillWithProficiency {
  skill: string
  proficiency: "beginner" | "intermediate" | "advanced" | "expert"
  evidence: string
}

export interface CollaborationVector {
  async_preference: number
  pr_review_depth: number
  documentation_habit: number
  pairing_affinity: number
  mentoring_tendency: number
}

export interface CandidateProfile {
  candidate_id: string
  github_url: string
  skills: SkillWithProficiency[]
  collaboration_vector: CollaborationVector
  domain_expertise: string[]
  graph_position_estimate: GraphPosition
  extraction_summary: string
  extracted_at: string
}

// ── Simulation ────────────────────────────────────────────────────────────────

export interface MetricDistribution {
  mean: number
  std: number
  ci_95: [number, number]
  percentiles: Record<string, number>  // p5, p25, p50, p75, p95
  n_samples?: number | null  // samples behind this summary (betweenness uses a subsample)
  mcse?: number | null  // Monte Carlo standard error of the mean (ADR-007)
  percentile_mcse?: Record<string, number> | null  // bootstrap MCSE of each percentile
}

export interface RatePrior {
  shape: number
  rate: number
  dispersion_index: number  // var/mean of the team's observed edge counts
  n_edges: number
}

export interface SkillGapMatch {
  skill: string
  engineer_count_with_skill: number
  candidate_has_skill: boolean
  coverage_delta: number
}

export interface SimulationResult {
  result_id: string
  candidate_id: string
  snapshot_id: string
  n_iterations: number
  n_iterations_requested?: number | null  // < n_iterations when adaptive stopping ended early
  seed: number
  engine_version?: string  // results from different engine versions are not comparable
  distance_alpha?: number | null
  rate_model?: "gamma_poisson" | "poisson" | null
  rate_prior?: RatePrior | null
  // ADR-009 graph model: affinity-layer coefficients and decay τ (days) per layer
  layer_coefficients?: Record<string, number> | null
  decay_tau_days?: Record<string, number | null> | null
  closeness_centrality: MetricDistribution
  betweenness_delta: MetricDistribution
  silo_risk_score: MetricDistribution
  time_to_value_weeks: MetricDistribution
  // ADR-010 (engine ≥ 2.3.0; absent on older results)
  constraint?: MetricDistribution | null              // Burt: lower = more brokerage
  effective_size?: MetricDistribution | null          // non-redundant contacts
  modularity_delta?: MetricDistribution | null        // < 0: ties cross team groups
  current_flow_closeness?: MetricDistribution | null  // all paths, not only shortest
  current_flow_betweenness_delta?: MetricDistribution | null
  team_congruence?: number | null                     // share of required pairs that talk
  n_coordination_gaps?: number | null
  congruence_coverage?: MetricDistribution | null     // share of gaps the candidate brokers
  knowledge_gap_coverage: SkillGapMatch[]
  topology_change_map: Record<string, number>  // "cand->peer": mean simulated edge weight
  edge_presence?: Record<string, number>  // "cand->peer": share of iterations the edge existed
  // ADR-012 (engine ≥ 2.4.0): which model predicted the candidate's ties, and each tie
  // with its probability (null for the legacy rule) and top-3 feature contributions
  edge_model?: { kind: 'learned' | 'heuristic' | 'skill_overlap'; [key: string]: unknown } | null
  candidate_edges?: {
    peer_id: string
    probability: number | null
    top_features: { feature: string; contribution: number }[]
  }[]
  manifest?: RunManifest | null  // ADR-014
}

/** What produced a result (ADR-014). inputs_sha256 is the cache key and the result id. */
export interface RunManifest {
  run_id: string
  inputs_sha256: string
  kind: "run" | "compare"
  team_id: string
  snapshot_id: string
  edge_list_sha256: string
  candidate_profile_sha256: string
  co_candidates_sha256: string[]
  seed: number
  n_iterations_requested: number
  n_iterations_used: number | null
  mcse_tolerance: number | null
  engine_version: string
  code_version: string
  model_versions: Record<string, unknown>
  nlp_model_id: string | null
  prompt_sha256: string | null
  executor: "inline" | "queue"
  created_at: string
  requested_by: string | null
}

export type ComparedMetric =
  | "closeness_centrality"
  | "betweenness_delta"
  | "silo_risk_score"
  | "time_to_value_weeks"
  | "constraint"
  | "effective_size"
  | "modularity_delta"
  | "current_flow_closeness"
  | "current_flow_betweenness_delta"
  | "congruence_coverage"

/** Paired (common-random-numbers) difference A − B for one metric. */
export interface PairedDifference {
  metric: ComparedMetric
  better: "higher" | "lower"
  difference: MetricDistribution
  prob_a_better: number  // ties split evenly
  prob_tie: number
}

export interface PairwiseComparison {
  candidate_a: string
  candidate_b: string
  metrics: PairedDifference[]
}

export interface ComparisonResult {
  comparison_id: string
  snapshot_id: string
  n_iterations: number
  n_iterations_requested: number
  seed: number
  engine_version: string
  distance_alpha: number
  rate_model: "gamma_poisson" | "poisson"
  results: SimulationResult[]
  pairwise: PairwiseComparison[]
  prob_best: Record<string, Record<string, number>>  // metric -> candidate_id -> P(best)
  manifest?: RunManifest | null  // ADR-014
}

// ── react-force-graph-2d graph data shapes ────────────────────────────────────

export interface ForceGraphNode extends EngineerNode {
  // Added by our transformation layer
  closeness: number
  betweenness: number
  // Added at runtime by d3-force (do not set manually)
  x?: number
  y?: number
  vx?: number
  vy?: number
  fx?: number
  fy?: number
}

export interface ForceGraphLink {
  source: string | ForceGraphNode
  target: string | ForceGraphNode
  weight: number
  relationship: RelationshipType
}

export interface ForceGraphData {
  nodes: ForceGraphNode[]
  links: ForceGraphLink[]
}

// ── Multiplex diagnostics (ADR-009) ──────────────────────────────────────────

export type CollaborationLayer = "review" | "help" | "pair" | "dependency"

export interface EngineerVersatility {
  engineer_id: string
  name: string
  layer_degree: Record<CollaborationLayer, number>
  layer_strength: Record<CollaborationLayer, number>
  versatility: number          // multiplex PageRank, sums to 1 over the team
  aggregate_pagerank: number   // PageRank of the merged graph
  versatility_rank: number
  aggregate_rank: number
  hidden_importance: boolean   // important in a way the merged graph hides
}

export interface MultiplexReport {
  team_id: string
  layers: CollaborationLayer[]
  coupling: number
  decay_tau_days?: Record<string, number | null> | null
  engineers: EngineerVersatility[]
}

export interface ReachedEngineer {
  engineer_id: string
  name: string
  arrived_at: string
  days: number
}

export interface TemporalReachability {
  team_id: string
  source_id: string
  since: string
  until: string
  reached: ReachedEngineer[]
  unreachable: string[]
  reached_fraction: number
  median_days: number | null
}

// ── ADR-010: robustness, truck factor, socio-technical congruence ─────────────

export interface RobustnessReport {
  order: string[]        // engineer ids in (adaptive betweenness) removal order
  lcc: number[]          // largest component / N after q removals, q = 0..N
  closeness: number[]    // relative mean closeness after q removals
  auc_lcc: number        // Schneider R ∈ [0, ½)
  auc_closeness: number
  collapse_at: number | null
}

export interface TruckFactorReport {
  value: number
  removed: string[]      // top authors whose loss orphans > 50 % of files
  n_files: number
  n_authors: number
  coverage_curve: number[]
  window_days: number | null
}

export interface CongruenceGap {
  source_id: string
  target_id: string
  strength: number
  via_files: boolean
  via_tickets: boolean
}

export interface CongruenceReport {
  team_id: string
  congruence: number | null  // null when nothing requires coordination
  n_required: number
  n_covered: number
  gaps: CongruenceGap[]
  window_days: number
  n_commits: number
}
