"""Synthetic hire cohorts with a known effect, to test the backtest harness (ADR-019).

Ground truth: a hire forms a tie with teammate j in the first 90 days with probability

    P(tie_j) = σ(β₀ + effect · (overlap_j − 1))

where overlap_j is the number of skills they share.  ``effect = 0`` is the null world
(ties are random); a positive effect is what the engine assumes (shared skills → ties,
so a hire sharing more skills also forms more ties and integrates further).
Observed closeness at +30/+60/+90 days is computed on the team graph plus the hire's
realised ties, whose strength grows with time.  A structured-interview score
correlated with the +90-day outcome is attached for the incremental-validity path.

Every number here is simulated.  Reports built from it say so in their manifest
(``data_source = "synthetic"``) and must never be presented as evidence about people.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import networkx as nx
import numpy as np

from apps.api.models.graph_models import CandidateInsert, EngineerNode, GraphEdge, GraphSnapshot
from simulation import metrics as m
from validation.backtest import MILESTONES, Fold

SKILLS = ("python", "go", "kafka", "neo4j", "react", "typescript", "docker", "rust", "sql")
EPOCH = datetime(2025, 1, 6, tzinfo=UTC)
OVERLAP_CENTRE = 1.0  # typical shared-skill count; more overlap → more ties overall


def _team(rng: np.random.Generator, prefix: str, size: int, t0: datetime) -> GraphSnapshot:
    nodes = [
        EngineerNode(
            id=f"{prefix}e{i}",
            name=f"{prefix}e{i}",
            skills=sorted(rng.choice(SKILLS, size=int(rng.integers(2, 5)), replace=False)),
            seniority="mid",
            team=prefix,
        )
        for i in range(size)
    ]
    edges = []
    for i in range(size):
        for j in range(i + 1, size):
            shared = len(set(nodes[i].skills) & set(nodes[j].skills))
            if rng.random() < 0.25 + 0.15 * shared:
                last = t0 - timedelta(days=float(rng.uniform(1, 120)))
                edges.append(
                    GraphEdge(
                        source_id=nodes[i].id,
                        target_id=nodes[j].id,
                        relationship="REVIEWS_PR_OF",
                        weight=float(rng.integers(1, 12)),
                        first_ts=last - timedelta(days=200),
                        last_ts=last,
                    )
                )
    return GraphSnapshot(
        team_id=prefix,
        snapshot_id=f"{prefix}-asof",
        nodes=nodes,
        edges=edges,
        as_of=t0 - timedelta(seconds=1),
        known_at=t0,
        window_days=365,
    )


def _week_earlier(rng: np.random.Generator, snap: GraphSnapshot) -> GraphSnapshot:
    """The same team a week earlier: a little less evidence on every tie."""
    edges = []
    for e in snap.edges:
        w = float(max(0, e.weight - rng.poisson(0.3)))
        if w > 0:
            earlier = e.last_ts - timedelta(days=7)
            edges.append(e.model_copy(update={"weight": w, "last_ts": earlier}))
    return snap.model_copy(
        update={
            "edges": edges,
            "snapshot_id": snap.snapshot_id + "-retest",
            "as_of": snap.as_of - timedelta(days=7),
            "known_at": snap.known_at - timedelta(days=7),
        }
    )


def _observed_closeness(
    snap: GraphSnapshot, hire: str, ties: dict[str, float], days: int
) -> float:
    G = nx.Graph()
    G.add_nodes_from(n.id for n in snap.nodes)
    for e in snap.edges:
        G.add_edge(e.source_id, e.target_id, weight=e.weight)
    G.add_node(hire)
    for peer, strength in ties.items():
        G.add_edge(hire, peer, weight=strength * days / MILESTONES[-1])
    w_ref = max((float(e.weight) for e in snap.edges), default=1.0)
    return m.closeness_centrality(m.with_distances(G, w_ref=w_ref), hire, m.DISTANCE_ATTR)


def make_folds(
    n_hires: int = 60,
    effect: float = 1.5,
    seed: int = 0,
    team_sizes: tuple[int, int] = (6, 12),
    base_logit: float = -0.9,
    with_retest: bool = True,
    interview_noise: float = 0.15,
) -> list[Fold]:
    """``n_hires`` independent folds (one team each) with the given true effect."""
    rng = np.random.default_rng(seed)
    folds = []
    for h in range(n_hires):
        t0 = EPOCH + timedelta(days=7 * h)
        prefix = f"t{h}"
        snap = _team(rng, prefix, int(rng.integers(*team_sizes)), t0)
        skills = sorted(rng.choice(SKILLS, size=int(rng.integers(2, 5)), replace=False))
        hire = f"{prefix}hire"
        overlaps = np.array([len(set(skills) & set(n.skills)) for n in snap.nodes], float)
        logits = base_logit + effect * (overlaps - OVERLAP_CENTRE)
        p = 1 / (1 + np.exp(-logits))
        formed = rng.random(len(snap.nodes)) < p
        ties = {
            n.id: float(1 + rng.poisson(4))
            for n, f in zip(snap.nodes, formed, strict=True)
            if f
        }
        observed = {d: round(_observed_closeness(snap, hire, ties, d), 6) for d in MILESTONES}
        folds.append(
            Fold(
                hire_id=hire,
                team_id=prefix,
                t0=t0,
                snapshot=snap,
                candidate=CandidateInsert(id=hire, name=hire, skills=skills, team_id=prefix),
                observed_peers=frozenset(ties),
                observed_closeness=observed,
                retest_snapshot=_week_earlier(rng, snap) if with_retest else None,
                interview_score=round(
                    observed[MILESTONES[-1]] + float(rng.normal(0, interview_noise)), 6
                ),
                org_id="synthetic",
            )
        )
    return folds
