"""Pydantic v2 models for the Monte Carlo simulation layer.

These are the canonical shapes that cross the simulation ↔ API boundary.
No raw numpy arrays or NetworkX objects leave simulation/.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from apps.api.models.graph_models import CandidateInsert
from simulation.edge_model import EdgeModelKind


class MetricDistribution(BaseModel):
    """Statistical summary of a single metric across all simulation iterations."""

    mean: float
    std: float
    ci_95: tuple[float, float]  # (lower, upper) 95% confidence interval
    percentiles: dict[str, float]  # keys: "p5", "p25", "p50", "p75", "p95"
    # Number of Monte Carlo samples behind this summary (may be < n_iterations for
    # metrics computed on a subsample, e.g. betweenness).  None on legacy results.
    n_samples: int | None = None
    # Monte Carlo standard error of the mean (std / √n) and bootstrap standard errors
    # of the p5 / p95 estimates (ADR-007).  None on legacy results.
    mcse: float | None = None
    percentile_mcse: dict[str, float] | None = None


class RatePrior(BaseModel):
    """Empirical-Bayes Gamma prior for team edge rates (ADR-007)."""

    shape: float
    rate: float
    dispersion_index: float  # var / mean of observed counts (> 1 = overdispersed)
    n_edges: int


class SkillGapMatch(BaseModel):
    """How much a single skill's team coverage changes with the candidate inserted."""

    skill: str
    engineer_count_with_skill: int
    candidate_has_skill: bool
    coverage_delta: float  # fraction of team with skill after − before insertion


class FeatureContribution(BaseModel):
    """One feature's push on a predicted edge (logit units for the learned model)."""

    feature: str
    contribution: float


class PredictedEdge(BaseModel):
    """A candidate tie the edge model predicts (ADR-012), with its top-3 explanation."""

    peer_id: str
    probability: float | None  # None for the legacy skill_overlap rule (Poisson)
    top_features: list[FeatureContribution] = Field(default_factory=list)


class RunManifest(BaseModel):
    """What produced a result (ADR-014): every input, the versions, and who asked.

    ``inputs_sha256`` hashes the fields that determine the result (``INPUT_FIELDS`` in
    simulation/manifest.py); it is the cache key, so a cached result is reused only when
    every input matches.  ``run_id``, ``created_at`` and ``requested_by`` describe the
    request, not the computation, and are left out of the hash.
    """

    run_id: str
    inputs_sha256: str
    kind: Literal["run", "compare"] = "run"
    team_id: str
    snapshot_id: str
    edge_list_sha256: str  # canonical hash of the snapshot's nodes, edges and settings
    candidate_profile_sha256: str
    co_candidates_sha256: list[str] = Field(default_factory=list)  # compare only
    seed: int
    n_iterations_requested: int
    n_iterations_used: int | None = None
    mcse_tolerance: float | None = None
    engine_version: str
    code_version: str  # git SHA of the build ("unknown" outside a tagged image)
    model_versions: dict[str, Any]  # edge model, multiplex coefficients and τ, alpha
    nlp_model_id: str | None = None  # model the candidate profile extractor uses
    prompt_sha256: str | None = None  # its system prompt
    executor: Literal["inline", "queue"] = "inline"
    created_at: str  # ISO-8601 UTC
    requested_by: str | None = None  # user id from the JWT (ADR-017 decision log)


class SimulationResult(BaseModel):
    """Full output of a Monte Carlo simulation run."""

    result_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    candidate_id: str
    snapshot_id: str
    n_iterations: int  # iterations actually run (≤ requested with adaptive stopping)
    seed: int
    n_iterations_requested: int | None = None
    # Provenance (ADR-006/007): results from different engine versions are not comparable.
    engine_version: str = "1.0.0"
    distance_alpha: float | None = None
    rate_model: str | None = None  # "gamma_poisson" | "poisson" (team edges)
    rate_prior: RatePrior | None = None
    # ADR-009: affinity-layer coefficients and decay τ (days, per layer) of the graph
    # model.  decay_tau_days is None when the snapshot's edges were not decayed.
    layer_coefficients: dict[str, float] | None = None
    decay_tau_days: dict[str, float | None] | None = None

    # ── Metric distributions (one per simulated quantity) ────────────────────
    closeness_centrality: MetricDistribution
    betweenness_delta: MetricDistribution
    silo_risk_score: MetricDistribution
    time_to_value_weeks: MetricDistribution

    # ── ADR-010 (engine ≥ 2.3.0; None on older results) ───────────────────────
    # Brokerage: Burt's constraint (lower = broker) and effective size of the
    # candidate; Δmodularity of the frozen team partition (negative = bridges).
    constraint: MetricDistribution | None = None
    effective_size: MetricDistribution | None = None
    modularity_delta: MetricDistribution | None = None
    # Diffusion: current-flow closeness of the candidate (not bounded by 1: parallel
    # paths add up) and the current-flow betweenness change of the team.
    current_flow_closeness: MetricDistribution | None = None
    current_flow_betweenness_delta: MetricDistribution | None = None
    # Socio-technical congruence (diagnostic): the team's share of required
    # coordination pairs that are tied, and the share of the uncovered ones the
    # candidate would broker (tied to both).  None without commit/ticket data.
    team_congruence: float | None = None
    n_coordination_gaps: int | None = None
    congruence_coverage: MetricDistribution | None = None

    # ── Deterministic skill analysis ─────────────────────────────────────────
    knowledge_gap_coverage: list[SkillGapMatch]

    # ── Edge-level topology prediction ───────────────────────────────────────
    # key: "candidate_id->peer_id", value: mean simulated weight of the new edge
    # (0 when the edge never formed in any iteration)
    topology_change_map: dict[str, float]
    # key: "candidate_id->peer_id", value: fraction of iterations the edge existed
    edge_presence: dict[str, float] = Field(default_factory=dict)
    # ADR-012 (engine ≥ 2.4.0): which edge model predicted the candidate's ties
    # (kind learned | heuristic | skill_overlap, its config and fitted coefficients),
    # and each predicted tie with its probability and top-3 feature contributions.
    edge_model: dict[str, Any] | None = None
    candidate_edges: list[PredictedEdge] = Field(default_factory=list)
    # ADR-014: run manifest (inputs, versions, requester).  None on results from the
    # bare engine or from before the API stored one.
    manifest: RunManifest | None = None


class PairedDifference(BaseModel):
    """Per-iteration difference A − B of one metric under common random numbers."""

    metric: str
    better: Literal["higher", "lower"]
    difference: MetricDistribution
    prob_a_better: float  # share of iterations where A beats B on this metric
    prob_tie: float


class PairwiseComparison(BaseModel):
    candidate_a: str
    candidate_b: str
    metrics: list[PairedDifference]


class ComparisonResult(BaseModel):
    """Output of a paired multi-candidate simulation (POST /simulation/compare)."""

    comparison_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    snapshot_id: str
    n_iterations: int
    n_iterations_requested: int
    seed: int
    engine_version: str
    distance_alpha: float
    rate_model: str
    results: list[SimulationResult]  # marginal result per candidate, input order
    pairwise: list[PairwiseComparison]
    # metric → candidate_id → share of iterations in which that candidate is best
    prob_best: dict[str, dict[str, float]]
    manifest: RunManifest | None = None  # ADR-014


class SimulationRequest(BaseModel):
    """Payload for POST /simulation/run and /simulation/run-stream."""

    candidate: CandidateInsert
    team_id: str
    n_iterations: Annotated[int, Field(ge=1, le=10_000)] = 1_000
    seed: int = 42
    # Optional adaptive stopping on the Monte Carlo error of mean closeness (ADR-007)
    mcse_tolerance: Annotated[float, Field(gt=0, le=0.1)] | None = None
    # ADR-012: candidate edge model for this run; None = the deployment default
    # (SIMULATION_EDGE_MODEL).  The simulator's predictive view sends "auto".
    edge_model: EdgeModelKind | None = None


class ComparisonRequest(BaseModel):
    """Payload for POST /simulation/compare."""

    candidates: Annotated[list[CandidateInsert], Field(min_length=2, max_length=5)]
    team_id: str
    n_iterations: Annotated[int, Field(ge=1, le=10_000)] = 1_000
    seed: int = 42
    edge_model: EdgeModelKind | None = None  # ADR-012; None = deployment default


class JobRequest(BaseModel):
    """Payload for POST /simulation/jobs (ADR-014): one candidate = a run, 2–5 = a comparison."""

    candidates: Annotated[list[CandidateInsert], Field(min_length=1, max_length=5)]
    team_id: str
    n_iterations: Annotated[int, Field(ge=1, le=10_000)] = 1_000
    seed: int = 42
    mcse_tolerance: Annotated[float, Field(gt=0, le=0.1)] | None = None
    edge_model: EdgeModelKind | None = None


class JobStatus(BaseModel):
    """State of a queued simulation (GET /simulation/jobs/{run_id})."""

    run_id: str
    kind: Literal["run", "compare"] | None = None
    status: Literal["queued", "running", "done", "failed"]
    progress: float = 0.0
    attempts: int = 0
    error: str | None = None
    result_path: str | None = None  # set when done: where to GET the result
