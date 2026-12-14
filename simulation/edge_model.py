"""Candidate edge predictor (ADR-012) — replaces the "any shared skill" rule.

For each (candidate, engineer) pair the model gives P(edge): the probability that the
candidate forms a collaboration tie with that engineer.  The Monte Carlo engine draws
each candidate edge as Bernoulli(p) per iteration and its strength from the team's
rate model (ADR-007).

Only features available for a node **with no edges** are used, so the model applies to
a candidate who has not joined yet:

    shared_skills     number of skills the two share
    skill_jaccard     |A ∩ B| / |A ∪ B|
    log_degree        log(1 + engineer's degree)          preferential-attachment prior
    log_strength      log(1 + engineer's summed tie strength)
    closeness         engineer's weighted closeness (ADR-006 lengths)
    seniority         junior 0 … staff 3
    log_tenure_years  log(1 + engineer's tenure in years), 0 when unknown
    tenure_known      1 when the engineer's hire date is known

Training is self-supervised on the team's own graph, so no hiring outcomes are needed.
Every member in turn plays the cold node: its skills are the "candidate" skills, the
other members' degree and strength are recomputed without it, and the label is whether
the two are tied.  The model is an L2-regularised logistic regression fitted by Newton's
method in NumPy — deterministic, with no new dependency.  Explanations are exact for a
linear model: the contribution of feature k to the logit is β_k · z_k, with z the
standardised feature (what a linear SHAP explainer returns).

When the team has fewer than ``min_train_edges`` ties the fit is unreliable, and the
module falls back to a calibrated heuristic: P ∝ (shared skills + ½)·(degree + 1)^γ,
with one scale per team chosen so that the members, each taken as a hypothetical
candidate, average the team's median degree.  The candidate's degree is capped at
``heuristic_max_degree``.  The result records which model was used.

``skill_overlap`` is the pre-ADR-012 rule (every engineer sharing a skill, Poisson
strength = shared count).  It stays the default until the switch to ``auto`` is
decided on validation evidence: see ADR-012 implementation notes.

Not implemented here (see ADR-012 notes): LightGBM + TreeSHAP (new dependencies),
the GDS link-prediction pipeline, and group-balanced training (needs ADR-018 groups).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

import networkx as nx
import numpy as np

from simulation import kernels as k
from simulation import metrics as m

EdgeModelKind = Literal["auto", "learned", "heuristic", "skill_overlap"]

FEATURES: tuple[str, ...] = (
    "shared_skills",
    "skill_jaccard",
    "log_degree",
    "log_strength",
    "closeness",
    "seniority",
    "log_tenure_years",
    "tenure_known",
)
SENIORITY_LEVEL = {"junior": 0.0, "mid": 1.0, "senior": 2.0, "staff": 3.0}
_DAYS_PER_YEAR = 365.25
HOLDOUT_FOLDS = 5


@dataclass(frozen=True)
class EdgeModelConfig:
    """How candidate edges are predicted (engine-level, recorded in every result)."""

    # auto = learned with enough ties, else heuristic.  The default stays the legacy
    # rule until the switch is decided on validation evidence (ADR-012 notes).
    kind: EdgeModelKind = "skill_overlap"
    min_train_edges: int = 50
    l2: float = 1.0  # ridge penalty on standardised coefficients
    heuristic_max_degree: int = 8
    # Weight γ of the preferential-attachment prior.  0.5 hedges: the synthetic world
    # has no attachment effect (γ = 0 ranks best there), real networks usually do.
    heuristic_degree_exponent: float = 0.5
    min_probability: float = 0.01  # pairs below this are not simulated nor reported
    # Training pairs: above this many members, negatives are subsampled (weighted).
    max_negatives_per_positive: int = 20

    def as_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "min_train_edges": self.min_train_edges,
            "l2": self.l2,
            "heuristic_max_degree": self.heuristic_max_degree,
            "heuristic_degree_exponent": self.heuristic_degree_exponent,
            "min_probability": self.min_probability,
        }


DEFAULT_EDGE_MODEL = EdgeModelConfig()


# ── Team statistics ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class TeamFeatures:
    """Per-engineer quantities the pair features are built from (canonical order)."""

    ids: list[str]
    skills: list[frozenset[str]]
    adjacency: np.ndarray  # strength matrix (0 = no tie), symmetric
    degree: np.ndarray
    strength: np.ndarray
    closeness: np.ndarray
    seniority: np.ndarray
    tenure_years: np.ndarray  # NaN when unknown

    @property
    def n_edges(self) -> int:
        return int(np.count_nonzero(np.triu(self.adjacency, 1)))


def team_features(
    G: nx.Graph,
    reference_time: datetime | None = None,
    hired_at: Mapping[str, datetime | None] | None = None,
) -> TeamFeatures:
    """Collect the per-engineer statistics of an ADR-009 affinity graph.

    ``hired_at`` (engineer id → hire date) supplies tenure, which the affinity graph
    does not carry.
    """
    ids = sorted(G.nodes, key=str)
    index = {node: i for i, node in enumerate(ids)}
    n = len(ids)
    adjacency = np.zeros((n, n))
    for u, v, d in G.edges(data=True):
        if u == v:
            continue
        w = float(d.get("weight", 0.0))
        if w > 0:
            adjacency[index[u], index[v]] = adjacency[index[v], index[u]] = w

    ref = reference_time or datetime.now(UTC)
    ref = ref if ref.tzinfo else ref.replace(tzinfo=UTC)
    tenure = np.full(n, np.nan)
    seniority = np.zeros(n)
    skills: list[frozenset[str]] = []
    for i, node in enumerate(ids):
        attrs = G.nodes[node]
        skills.append(frozenset(attrs.get("skills") or ()))
        seniority[i] = SENIORITY_LEVEL.get(str(attrs.get("seniority", "mid")), 1.0)
        hired = (hired_at or {}).get(node, attrs.get("hired_at"))
        if isinstance(hired, datetime):
            hired = hired if hired.tzinfo else hired.replace(tzinfo=UTC)
            tenure[i] = max(0.0, (ref - hired).days / _DAYS_PER_YEAR)
    return with_adjacency(
        TeamFeatures(
            ids=ids,
            skills=skills,
            adjacency=adjacency,
            degree=np.zeros(n),
            strength=np.zeros(n),
            closeness=np.zeros(n),
            seniority=seniority,
            tenure_years=tenure,
        ),
        adjacency,
    )


def with_adjacency(team: TeamFeatures, adjacency: np.ndarray) -> TeamFeatures:
    """The same team with its structural statistics recomputed on ``adjacency``.

    Closeness uses the ADR-006 lengths d = (w_ref / min(w, w_ref)) ** alpha with the
    default alpha, w_ref the strongest tie, and Wasserman-Faust normalisation.
    """
    n = len(team.ids)
    closeness = np.zeros(n)
    if n > 1 and adjacency.max() > 0:
        w_ref = float(adjacency.max())
        with np.errstate(divide="ignore"):
            dist = np.where(
                adjacency > 0,
                (w_ref / np.minimum(adjacency, w_ref)) ** m.DEFAULT_ALPHA,
                np.inf,
            )
        np.fill_diagonal(dist, 0.0)
        for s in range(n):
            closeness[s] = k.closeness_wf(k.shortest_paths(dist, source=s), s)
    return TeamFeatures(
        ids=team.ids,
        skills=team.skills,
        adjacency=adjacency,
        degree=(adjacency > 0).sum(axis=1).astype(float),
        strength=adjacency.sum(axis=1),
        closeness=closeness,
        seniority=team.seniority,
        tenure_years=team.tenure_years,
    )


def pair_features(
    candidate_skills: frozenset[str] | set[str], team: TeamFeatures
) -> np.ndarray:
    """(n, len(FEATURES)) feature matrix of the candidate against every engineer."""
    cand = frozenset(candidate_skills)
    shared = np.array([len(cand & s) for s in team.skills], dtype=float)
    union = np.array([len(cand | s) for s in team.skills], dtype=float)
    return _assemble(shared, union, team, np.arange(len(team.ids)))


def _assemble(
    shared: np.ndarray, union: np.ndarray, team: TeamFeatures, engineer: np.ndarray
) -> np.ndarray:
    """Feature rows for (skill overlap, union) against the given engineer indices."""
    jaccard = np.divide(shared, union, out=np.zeros_like(shared), where=union > 0)
    tenure = team.tenure_years[engineer]
    known = ~np.isnan(tenure)
    return np.column_stack(
        [
            shared,
            jaccard,
            np.log1p(team.degree[engineer]),
            np.log1p(team.strength[engineer]),
            team.closeness[engineer],
            team.seniority[engineer],
            np.where(known, np.log1p(np.nan_to_num(tenure)), 0.0),
            known.astype(float),
        ]
    )


# ── Logistic regression ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class LogisticModel:
    mean: np.ndarray
    scale: np.ndarray
    coef: np.ndarray  # on standardised features
    intercept: float
    n_train_pairs: int
    n_train_edges: int
    converged: bool

    def logits(self, X: np.ndarray) -> np.ndarray:
        return self.intercept + self.standardise(X) @ self.coef

    def standardise(self, X: np.ndarray) -> np.ndarray:
        return (X - self.mean) / self.scale

    def predict(self, X: np.ndarray) -> np.ndarray:
        return _sigmoid(self.logits(X))

    def contributions(self, X: np.ndarray) -> np.ndarray:
        """Per-feature logit contributions β_k·z_k (exact linear SHAP values)."""
        return self.standardise(X) * self.coef

    def as_dict(self) -> dict[str, object]:
        return {
            "intercept": round(self.intercept, 6),
            "coefficients": {
                f: round(float(c), 6) for f, c in zip(FEATURES, self.coef, strict=True)
            },
            "n_train_pairs": self.n_train_pairs,
            "n_train_edges": self.n_train_edges,
            "converged": self.converged,
        }


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return 0.5 * (1.0 + np.tanh(0.5 * z))  # numerically stable σ


def fit_logistic(
    X: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray | None = None,
    l2: float = 1.0,
    max_iter: int = 50,
    tol: float = 1e-8,
) -> tuple[np.ndarray, float, np.ndarray, np.ndarray, bool]:
    """Weighted L2 logistic regression by Newton's method.

    Returns (coef, intercept, mean, scale, converged); coefficients are on standardised
    features and the intercept is not penalised.
    """
    w = np.ones(len(y)) if sample_weight is None else np.asarray(sample_weight, float)
    mean = np.average(X, axis=0, weights=w)
    scale = np.sqrt(np.average((X - mean) ** 2, axis=0, weights=w))
    scale = np.where(scale > 1e-12, scale, 1.0)
    Z = np.column_stack([np.ones(len(y)), (X - mean) / scale])
    penalty = np.full(Z.shape[1], l2)
    penalty[0] = 0.0
    p_bar = float(np.clip(np.average(y, weights=w), 1e-6, 1 - 1e-6))
    theta = np.zeros(Z.shape[1])
    theta[0] = math.log(p_bar / (1 - p_bar))
    converged = False
    for _ in range(max_iter):
        p = _sigmoid(Z @ theta)
        grad = Z.T @ (w * (p - y)) + penalty * theta
        hess = (Z * (w * p * (1 - p))[:, None]).T @ Z + np.diag(penalty + 1e-10)
        step = np.linalg.solve(hess, grad)
        theta -= step
        if float(np.max(np.abs(step))) < tol:
            converged = True
            break
    return theta[1:], float(theta[0]), mean, scale, converged


def training_set(
    team: TeamFeatures, config: EdgeModelConfig = DEFAULT_EDGE_MODEL, seed: int = 0
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Self-supervised pairs by edge hold-out (ADR-012).

    The team's ties are split at random into ``HOLDOUT_FOLDS`` parts.  For each part,
    the structural features are recomputed on the graph *without* that part, and every
    unordered non-adjacent pair of that residual graph is an example from both sides:
    labelled 1 if it is a held-out tie, else 0.  As for a real candidate, no
    example's features contain its own tie.  (Leaving a whole node out instead makes a
    positive pair see its partner's degree minus one, which teaches the model that
    degree lowers the odds.)  Negatives repeat across parts and get weight 1/parts;
    with many members they are subsampled to ``max_negatives_per_positive`` per
    positive and up-weighted so the fitted base rate is unchanged.
    """
    n = len(team.ids)
    iu, iv = np.triu_indices(n, 1)
    tied = team.adjacency[iu, iv] > 0
    edges = np.flatnonzero(tied)
    if edges.size == 0 or iu.size == 0:
        return np.empty((0, len(FEATURES))), np.empty(0), np.empty(0)

    sets = team.skills
    shared_m = np.array([[len(a & b) for b in sets] for a in sets], dtype=float)
    union_m = np.array([[len(a | b) for b in sets] for a in sets], dtype=float)

    rng = np.random.default_rng(seed)
    parts = np.array_split(rng.permutation(edges), min(HOLDOUT_FOLDS, edges.size))
    non_edges = np.flatnonzero(~tied)
    rows, labels, weights = [], [], []
    for part in parts:
        adjacency = team.adjacency.copy()
        adjacency[iu[part], iv[part]] = adjacency[iv[part], iu[part]] = 0.0
        residual = with_adjacency(team, adjacency)
        pairs = np.concatenate([part, non_edges])
        y = np.r_[np.ones(part.size), np.zeros(non_edges.size)]
        w = np.r_[np.ones(part.size), np.full(non_edges.size, 1.0 / len(parts))]
        for a, b in ((iu[pairs], iv[pairs]), (iv[pairs], iu[pairs])):  # both sides
            rows.append(_assemble(shared_m[a, b], union_m[a, b], residual, b))
            labels.append(y)
            weights.append(w)
    X, y, w = np.vstack(rows), np.concatenate(labels), np.concatenate(weights)
    pos, neg = np.flatnonzero(y == 1), np.flatnonzero(y == 0)
    cap = config.max_negatives_per_positive * max(pos.size, 1)
    if neg.size > cap:
        keep_neg = np.sort(rng.choice(neg, size=cap, replace=False))
        w_neg = w[keep_neg] * (w[neg].sum() / w[keep_neg].sum())
        X = np.vstack([X[pos], X[keep_neg]])
        y = np.r_[y[pos], y[keep_neg]]
        w = np.r_[w[pos], w_neg]
    return X, y, w


def fit_edge_model(
    team: TeamFeatures, config: EdgeModelConfig = DEFAULT_EDGE_MODEL
) -> LogisticModel:
    X, y, w = training_set(team, config)
    coef, intercept, mean, scale, converged = fit_logistic(X, y, w, l2=config.l2)
    return LogisticModel(
        mean=mean,
        scale=scale,
        coef=coef,
        intercept=intercept,
        n_train_pairs=len(y),
        n_train_edges=team.n_edges,
        converged=converged,
    )


# ── Heuristic fallback ────────────────────────────────────────────────────────


def heuristic_probabilities(
    candidate_skills: frozenset[str] | set[str],
    team: TeamFeatures,
    max_degree: int = 8,
    degree_exponent: float = 0.5,
) -> tuple[np.ndarray, np.ndarray]:
    """P = min(1, c·(shared + ½)·(degree + 1)^γ), candidate degree capped.

    The scale c is calibrated once per team, not per candidate: with every member in
    turn as a hypothetical candidate, the average expected degree equals the team's
    median degree.  A candidate who shares more skills than a typical member therefore
    gets more expected ties, and one who shares fewer gets fewer.  (Scaling each
    candidate to the median instead would give every candidate the same expected
    degree and erase that signal.)

    Returns (p, log-score contributions [shared, degree]) for explanations.
    """
    n = len(team.ids)
    if n == 0:
        return np.empty(0), np.empty((0, 2))
    prior = degree_exponent * np.log(team.degree + 1.0)
    shared = np.array([len(frozenset(candidate_skills) & s) for s in team.skills], float)
    log_s = np.column_stack([np.log(shared + 0.5), prior])
    p = np.minimum(1.0, _team_scale(team, prior, max_degree) * np.exp(log_s.sum(axis=1)))
    if p.sum() > max_degree:
        p = _water_fill(p, float(max_degree))
    return p, log_s - log_s.mean(axis=0)


def _team_scale(team: TeamFeatures, prior: np.ndarray, max_degree: int) -> float:
    """c such that members as candidates average the team's median degree (capped)."""
    n = len(team.ids)
    target = float(min(max(np.median(team.degree), 1.0), max_degree, n))
    shared = np.array([[len(a & b) for b in team.skills] for a in team.skills], float)
    score = (shared + 0.5) * np.exp(prior)[None, :]
    np.fill_diagonal(score, 0.0)
    if n < 2 or score.sum() <= 0:
        return 0.0
    lo, hi = 0.0, 1.0
    while np.minimum(1.0, hi * score).sum(axis=1).mean() < target and hi < 1e12:
        hi *= 2.0
    for _ in range(60):  # bisection: mean capped degree is monotone in c
        mid = 0.5 * (lo + hi)
        if np.minimum(1.0, mid * score).sum(axis=1).mean() < target:
            lo = mid
        else:
            hi = mid
    return hi


def _water_fill(score: np.ndarray, target: float) -> np.ndarray:
    """p_j = min(1, c·score_j) with Σp = target (scores > 0)."""
    p = np.zeros_like(score)
    free = np.ones(score.size, dtype=bool)
    remaining = target
    for _ in range(score.size):
        total = float(score[free].sum())
        if total <= 0 or remaining <= 0:
            break
        trial = remaining * score[free] / total
        over = trial >= 1.0
        if not over.any():
            p[free] = trial
            break
        idx = np.flatnonzero(free)[over]
        p[idx] = 1.0
        free[idx] = False
        remaining -= idx.size
    return p


# ── Prediction for a candidate ────────────────────────────────────────────────


@dataclass(frozen=True)
class EdgeExplanation:
    feature: str
    contribution: float  # logit (learned) or log-score (heuristic) units


@dataclass(frozen=True)
class EdgePrediction:
    """Predicted ties of one candidate (engineers below min_probability dropped)."""

    kind: Literal["learned", "heuristic", "skill_overlap"]
    peers: list[str]
    probability: np.ndarray  # P(edge) per peer; NaN for skill_overlap (Poisson rule)
    rate: np.ndarray | None  # skill_overlap only: Poisson λ per peer
    explanations: list[list[EdgeExplanation]] = field(default_factory=list)


@dataclass(frozen=True)
class TeamEdgeModel:
    """What a candidate is predicted against: the team stats and the fitted model."""

    config: EdgeModelConfig
    team: TeamFeatures
    model: LogisticModel | None  # None → heuristic (or skill_overlap)
    kind: Literal["learned", "heuristic", "skill_overlap"]

    def provenance(self) -> dict[str, object]:
        out: dict[str, object] = {"kind": self.kind, "config": self.config.as_dict()}
        out["n_team_edges"] = self.team.n_edges
        if self.model is not None:
            out["model"] = self.model.as_dict()
        return out

    def predict(self, candidate_skills: Sequence[str], top_k: int = 3) -> EdgePrediction:
        team = self.team
        skills = frozenset(candidate_skills)
        if self.kind == "skill_overlap":
            shared = np.array([len(skills & s) for s in team.skills], float)
            keep = np.flatnonzero(shared > 0)
            return EdgePrediction(
                kind="skill_overlap",
                peers=[team.ids[j] for j in keep],
                probability=np.full(keep.size, np.nan),
                rate=shared[keep],
                explanations=[
                    [EdgeExplanation("shared_skills", float(shared[j]))] for j in keep
                ],
            )
        if self.model is not None:
            X = pair_features(skills, team)
            p = self.model.predict(X)
            contrib = self.model.contributions(X)
            names: Sequence[str] = FEATURES
        else:
            p, contrib = heuristic_probabilities(
                skills,
                team,
                self.config.heuristic_max_degree,
                self.config.heuristic_degree_exponent,
            )
            names = ("shared_skills", "log_degree")
        keep = np.flatnonzero(p >= self.config.min_probability)
        explanations = []
        for j in keep:
            order = np.argsort(-np.abs(contrib[j]), kind="stable")[:top_k]
            explanations.append(
                [EdgeExplanation(names[k], round(float(contrib[j, k]), 6)) for k in order]
            )
        return EdgePrediction(
            kind=self.kind,
            peers=[team.ids[j] for j in keep],
            probability=p[keep],
            rate=None,
            explanations=explanations,
        )


def build_team_edge_model(
    G: nx.Graph,
    config: EdgeModelConfig = DEFAULT_EDGE_MODEL,
    reference_time: datetime | None = None,
    hired_at: Mapping[str, datetime | None] | None = None,
) -> TeamEdgeModel:
    """Fit (or choose) the candidate edge model for one team graph."""
    team = team_features(G, reference_time, hired_at)
    if config.kind == "skill_overlap":
        return TeamEdgeModel(config, team, None, "skill_overlap")
    learned = config.kind == "learned" or (
        config.kind == "auto" and team.n_edges >= config.min_train_edges
    )
    n_pairs = len(team.ids) * (len(team.ids) - 1) // 2
    if learned and 0 < team.n_edges < n_pairs:  # both classes are needed to fit
        return TeamEdgeModel(config, team, fit_edge_model(team, config), "learned")
    return TeamEdgeModel(config, team, None, "heuristic")


def reference_time_of(snapshot: object) -> datetime | None:
    """The instant tenure is measured at: as_of for reconstructions, else capture time."""
    for attr in ("as_of", "captured_at"):
        value = getattr(snapshot, attr, None)
        if isinstance(value, datetime):
            return value
    return None
