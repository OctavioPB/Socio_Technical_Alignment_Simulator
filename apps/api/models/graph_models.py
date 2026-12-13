"""Pydantic v2 models for graph entities.

These are the canonical data shapes that cross service boundaries.
No raw Neo4j records should leave graph_service.py — everything is
converted to one of these models first.
"""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

Seniority = Literal["junior", "mid", "senior", "staff"]
RelationshipType = Literal[
    "REVIEWS_PR_OF",
    "RESOLVES_DOUBT_FOR",
    "BLOCKS_TICKET_OF",
    "PAIR_PROGRAMS_WITH",
    "SHARES_DOMAIN_WITH",
]


class EngineerNode(BaseModel):
    id: str
    name: str
    skills: list[str]
    seniority: Seniority
    team: str
    hired_at: datetime | None = None  # ADR-008: hire cohort tracking
    left_at: datetime | None = None


class CandidateNode(BaseModel):
    id: str
    name: str
    skills: list[str]
    github_url: str = ""
    collaboration_vector: list[float] = Field(default_factory=list)


class GraphEdge(BaseModel):
    source_id: str
    target_id: str
    relationship: RelationshipType
    weight: float  # event count of this relationship type (ADR-008)
    # ADR-008: raw evidence behind the weight
    count: float | None = None
    first_ts: datetime | None = None
    last_ts: datetime | None = None
    # ADR-009: Σ exp(−age/τ) over the events, at the snapshot's decay reference time.
    # None = not computed (decay disabled); consumers then use ``weight``.
    decayed_weight: float | None = None


class RequiredCoordination(BaseModel):
    """A pair of engineers whose work requires coordination (ADR-010).

    From C_R = T_A·T_D·T_Aᵀ over the commit log (files) and/or BLOCKS_TICKET_OF.
    """

    source_id: str
    target_id: str
    strength: float
    via_files: bool
    via_tickets: bool


class GraphSnapshot(BaseModel):
    team_id: str
    snapshot_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    captured_at: datetime = Field(default_factory=datetime.utcnow)
    nodes: list[EngineerNode]
    edges: list[GraphEdge]
    # ADR-008: set when the snapshot is a reconstruction of the past
    as_of: datetime | None = None  # business time: the graph as it was at this instant
    window_days: int | None = None  # only interactions in (as_of − window, as_of]
    known_at: datetime | None = None  # system time: only what STAS had recorded by then
    # ADR-009: decay time constants (days, by relationship type; None = no decay) and
    # the instant ages are measured from.  None when edges carry no decayed_weight.
    decay_tau_days: dict[str, float | None] | None = None
    decay_reference_at: datetime | None = None
    # ADR-010: coordination requirements among the members; None = not loaded.
    required_coordination: list[RequiredCoordination] | None = None

    @property
    def node_count(self) -> int:
        return len(self.nodes)

    @property
    def edge_count(self) -> int:
        return len(self.edges)


class CentralityScore(BaseModel):
    engineer_id: str
    closeness: float
    betweenness: float
    degree: int


class PathResult(BaseModel):
    from_id: str
    to_id: str
    distance: int
    path: list[str]  # ordered sequence of node IDs


class CandidateInsert(BaseModel):
    id: str = Field(default_factory=lambda: f"cand_{uuid.uuid4().hex[:8]}")
    name: str
    skills: list[str]
    github_url: str = ""
    collaboration_vector: list[float] = Field(default_factory=list)
    team_id: str

    def model_post_init(self, __context: object) -> None:
        if not self.id:
            self.id = f"cand_{uuid.uuid4().hex[:8]}"


# ── NLP agent output models ───────────────────────────────────────────────────

Proficiency = Literal["beginner", "intermediate", "advanced", "expert"]
GraphPosition = Literal[
    "knowledge hub",
    "cross-team connector",
    "domain specialist",
    "emerging contributor",
    "generalist",
]


class SkillWithProficiency(BaseModel):
    skill: str
    proficiency: Proficiency
    evidence: str  # one sentence observed from the repo


class CollaborationVector(BaseModel):
    """5-dimension collaboration style vector; each value in [0, 1].

    Dimensions:
      async_preference    — prefers written/async communication
      pr_review_depth     — depth and thoroughness of PR reviews
      documentation_habit — proactively writes docs and READMEs
      pairing_affinity    — enjoys pair/mob programming sessions
      mentoring_tendency  — provides detailed feedback to junior engineers
    """

    async_preference: Annotated[float, Field(ge=0.0, le=1.0)]
    pr_review_depth: Annotated[float, Field(ge=0.0, le=1.0)]
    documentation_habit: Annotated[float, Field(ge=0.0, le=1.0)]
    pairing_affinity: Annotated[float, Field(ge=0.0, le=1.0)]
    mentoring_tendency: Annotated[float, Field(ge=0.0, le=1.0)]

    def as_list(self) -> list[float]:
        return [
            self.async_preference,
            self.pr_review_depth,
            self.documentation_habit,
            self.pairing_affinity,
            self.mentoring_tendency,
        ]


class CandidateProfile(BaseModel):
    """Enriched candidate profile produced by the NLP agent (Sprint 5)."""

    candidate_id: str
    github_url: str
    skills: list[SkillWithProficiency]
    collaboration_vector: CollaborationVector
    domain_expertise: list[str]
    graph_position_estimate: GraphPosition
    extraction_summary: str
    extracted_at: datetime = Field(default_factory=datetime.utcnow)
    transcript_hash: str | None = None

    def to_candidate_insert(self, name: str = "", team_id: str = "") -> CandidateInsert:
        """Convert to CandidateInsert for graph storage (strips proficiency detail)."""
        return CandidateInsert(
            id=self.candidate_id,
            name=name,
            skills=[s.skill for s in self.skills],
            github_url=self.github_url,
            collaboration_vector=self.collaboration_vector.as_list(),
            team_id=team_id,
        )


# ── Attrition analysis models ─────────────────────────────────────────────────


class AttritionRequest(BaseModel):
    team_id: str
    engineer_id: str


class EngineerImpact(BaseModel):
    engineer_id: str
    name: str
    closeness_before: float
    closeness_after: float
    closeness_delta_pct: float   # positive = connectivity got worse
    betweenness_before: float
    betweenness_after: float


class AttritionResult(BaseModel):
    team_id: str
    removed_engineer_id: str
    removed_engineer_name: str
    removed_engineer_seniority: str
    removed_engineer_skills: list[str]
    baseline_avg_closeness: float
    post_removal_avg_closeness: float
    closeness_drop_pct: float    # positive = connectivity dropped
    baseline_components: int
    post_removal_components: int
    graph_fragmented: bool
    engineer_impacts: list[EngineerImpact]  # sorted by closeness_delta_pct desc


# ── Silo / bus-factor risk models ─────────────────────────────────────────────


class EngineerRisk(BaseModel):
    engineer_id: str
    name: str
    seniority: str
    skills: list[str]
    closeness: float
    betweenness: float
    degree: int
    removal_impact_pct: float   # % drop in team avg closeness if removed
    is_critical_path: bool      # betweenness > mean + 1 std dev


class RobustnessReport(BaseModel):
    """Adaptive betweenness-targeted removal curve (ADR-010, simulation.robustness)."""

    order: list[str]  # engineer ids in removal order
    lcc: list[float]  # largest component / N after q removals, q = 0..N
    closeness: list[float]  # relative mean closeness after q removals
    auc_lcc: float  # Schneider R ∈ [0, ½)
    auc_closeness: float
    collapse_at: int | None  # first q with lcc ≤ ½


class TruckFactorReport(BaseModel):
    """Avelino et al. truck factor over the team's commits (ADR-010)."""

    value: int
    removed: list[str]  # top authors whose loss orphans > 50 % of files
    n_files: int
    n_authors: int
    coverage_curve: list[float]
    window_days: int | None  # None = all history STAS has


class CongruenceGap(BaseModel):
    source_id: str
    target_id: str
    strength: float
    via_files: bool
    via_tickets: bool


class CongruenceReport(BaseModel):
    """Socio-technical congruence (ADR-010): a diagnostic, not a guarantee."""

    team_id: str
    congruence: float | None  # None when nothing requires coordination
    n_required: int
    n_covered: int
    gaps: list[CongruenceGap]  # uncovered, strongest first (top 50)
    window_days: int
    n_commits: int


class TeamRisk(BaseModel):
    team_id: str
    resilience_score: float     # 0–1; higher = more resilient
    # Deprecated (ADR-010): engineers whose removal drops mean closeness > 15 %.
    # Kept for one release next to truck_factor and robustness, then removed.
    bus_factor: int
    graph_density: float
    engineer_count: int
    engineers: list[EngineerRisk]  # sorted by removal_impact_pct desc
    robustness: RobustnessReport | None = None
    truck_factor: TruckFactorReport | None = None  # None without commit data


class EmploymentUpdate(BaseModel):
    """PUT /admin/engineers/{id}/employment — manual or HRIS-fed hire data (ADR-008).

    Omitted fields are left unchanged; an explicit null clears the value.
    """

    hired_at: datetime | None = None
    left_at: datetime | None = None
    # SimulationResult.result_id that predicted this hire, for calibration (ADR-019)
    predicted_result_id: str | None = None


# ── Multiplex diagnostics (ADR-009) ───────────────────────────────────────────


class EngineerVersatility(BaseModel):
    engineer_id: str
    name: str
    layer_degree: dict[str, int]  # ties per layer (review, help, pair, dependency)
    layer_strength: dict[str, float]  # Σ (decayed) strength per layer
    versatility: float  # multiplex PageRank summed over layer replicas (sums to 1)
    aggregate_pagerank: float  # PageRank of the merged graph (sums to 1)
    versatility_rank: int  # 1 = most versatile
    aggregate_rank: int
    # Top quartile by versatility but not by merged PageRank: importance that a
    # single merged graph hides.
    hidden_importance: bool


class MultiplexReport(BaseModel):
    team_id: str
    layers: list[str]  # layers with at least one tie
    coupling: float  # inter-layer weight ω of the supra-adjacency matrix
    decay_tau_days: dict[str, float | None] | None = None
    engineers: list[EngineerVersatility]  # sorted by versatility, highest first


class ReachedEngineer(BaseModel):
    engineer_id: str
    name: str
    arrived_at: datetime
    days: float  # latency from the start of the window


class TemporalReachability(BaseModel):
    """Earliest arrival over time-respecting paths of affinity interactions."""

    team_id: str
    source_id: str
    since: datetime
    until: datetime
    reached: list[ReachedEngineer]  # excluding the source, fastest first
    unreachable: list[str]
    reached_fraction: float  # of the other members
    median_days: float | None  # over reached members
