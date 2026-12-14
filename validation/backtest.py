"""Temporal backtest of the simulation engine on past hires (ADR-019).

For every past hire h with start date t₀ a **fold** holds:

* the team graph as it was strictly **before** t₀ (ADR-008 as-of snapshot), without h;
* h's profile as known at hiring time (``profile_source`` says if only the current
  profile was available — a leakage risk, reported);
* what happened afterwards: the teammates h interacted with in (t₀, t₀ + horizon], and
  h's observed closeness at the cohort milestones (ADR-008 ``HireCohortObservation``);
* optionally a snapshot a week earlier (test-retest) and a structured-interview score
  (incremental validity).

``run_backtest`` runs the engine under test on every fold and compares predicted with
observed: candidate edges (ROC AUC, AUC-PR against the base rate, Brier), closeness
(correlation, interval coverage, calibration), time-to-value against observed ramp-up,
reliability, incremental validity, and an explicit power statement.

**Leakage control** (``check_leakage``): a fold is rejected — the whole run fails — if
its snapshot is not strictly before t₀, carries evidence dated at or after t₀ (or
undated evidence, which cannot be verified), contains the hire, or was known to STAS
only after t₀.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import numpy as np

from apps.api.models.graph_models import CandidateInsert, GraphSnapshot
from simulation.metrics import DISTANCE_ATTR, closeness_centrality, with_distances
from simulation.monte_carlo import ENGINE_VERSION, SimulationEngine
from simulation.multiplex import affinity_graph
from validation import stats as st

MILESTONES = (30, 60, 90)
DEFAULT_HORIZON_DAYS = 90
# Ramp-up: the hire reaches this fraction of the median closeness of their teammates
# at t₀ (provisional operational definition; ADR-019 calibrates it).
DEFAULT_RAMP_FRACTION = 1.0
DEFAULT_ITERATIONS = 400
TARGET_R = 0.20
MIN_HIRES_FOR_SURVIVAL = 50
MIN_HIRES_FOR_INCREMENTAL = 10
VALIDATION_VERSION = "1.0.0"


class LeakageError(ValueError):
    """A fold uses information from on or after the hire's start date."""


@dataclass(frozen=True)
class Fold:
    hire_id: str
    team_id: str
    t0: datetime
    snapshot: GraphSnapshot
    candidate: CandidateInsert
    observed_peers: frozenset[str]
    observed_closeness: dict[int, float]  # milestone days → observed closeness
    profile_source: Literal["at_hire", "current"] = "at_hire"
    retest_snapshot: GraphSnapshot | None = None
    interview_score: float | None = None
    org_id: str = ""


@dataclass
class FoldPrediction:
    hire_id: str
    edge_scores: list[float]
    edge_labels: list[bool]
    closeness_mean: float
    closeness_p5: float
    closeness_p95: float
    ttv_weeks: float
    observed_closeness: dict[int, float]
    retest_closeness: float | None
    interview_score: float | None
    profile_source: str
    team_mean_closeness: float  # no-candidate-information baseline
    team_median_closeness: float
    ramp_days: float | None = None
    ramped: bool = False


@dataclass
class BacktestReport:
    manifest: dict[str, Any]
    n_folds: int
    metrics: dict[str, Any]
    folds: list[FoldPrediction] = field(repr=False, default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"manifest": self.manifest, "n_folds": self.n_folds, "metrics": self.metrics}


# ── Leakage control ───────────────────────────────────────────────────────────


def _aware(ts: datetime | None) -> datetime | None:
    return ts if ts is None or ts.tzinfo else ts.replace(tzinfo=UTC)


def leakage_problems(fold: Fold) -> list[str]:
    """Every reason the fold could see the future (empty = clean)."""
    t0 = _aware(fold.t0)
    problems: list[str] = []
    snapshots = [("snapshot", fold.snapshot)]
    if fold.retest_snapshot is not None:
        snapshots.append(("retest_snapshot", fold.retest_snapshot))
    for label, snap in snapshots:
        as_of = _aware(snap.as_of)
        if as_of is None:
            problems.append(f"{label}: no as_of — not a reconstruction of the past")
        elif as_of >= t0:
            problems.append(f"{label}: as_of {as_of.isoformat()} is not before t0")
        known = _aware(snap.known_at)
        if known is not None and known > t0:
            problems.append(f"{label}: known_at {known.isoformat()} is after t0")
        if any(n.id == fold.hire_id for n in snap.nodes):
            problems.append(f"{label}: contains the hire {fold.hire_id}")
        for e in snap.edges:
            last = _aware(e.last_ts)
            if last is None:
                problems.append(
                    f"{label}: undated evidence {e.source_id}-{e.target_id} ({e.relationship})"
                )
            elif last >= t0:
                problems.append(
                    f"{label}: evidence {e.source_id}-{e.target_id} dated "
                    f"{last.isoformat()} ≥ t0"
                )
    if fold.candidate.id in {n.id for n in fold.snapshot.nodes}:
        problems.append("candidate id collides with a team member")
    return problems


def check_leakage(fold: Fold) -> None:
    problems = leakage_problems(fold)
    if problems:
        raise LeakageError(f"fold {fold.hire_id}: " + "; ".join(problems[:5]))


# ── Running ───────────────────────────────────────────────────────────────────


def _predict(
    fold: Fold, engine: SimulationEngine, n_iterations: int, seed: int
) -> FoldPrediction:
    result = engine.run(fold.snapshot, fold.candidate, n_iterations=n_iterations, seed=seed)
    cid = fold.candidate.id
    peers = sorted(n.id for n in fold.snapshot.nodes)
    retest = None
    if fold.retest_snapshot is not None and fold.retest_snapshot.nodes:
        retest = engine.run(
            fold.retest_snapshot, fold.candidate, n_iterations=n_iterations, seed=seed
        ).closeness_centrality.mean
    cc = result.closeness_centrality
    G = with_distances(affinity_graph(fold.snapshot, engine.multiplex))
    team_cc = [closeness_centrality(G, v, DISTANCE_ATTR) for v in G.nodes] or [0.0]
    return FoldPrediction(
        hire_id=fold.hire_id,
        edge_scores=[result.edge_presence.get(f"{cid}->{p}", 0.0) for p in peers],
        edge_labels=[p in fold.observed_peers for p in peers],
        closeness_mean=cc.mean,
        closeness_p5=cc.percentiles["p5"],
        closeness_p95=cc.percentiles["p95"],
        ttv_weeks=result.time_to_value_weeks.mean,
        observed_closeness=dict(fold.observed_closeness),
        retest_closeness=retest,
        interview_score=fold.interview_score,
        profile_source=fold.profile_source,
        team_mean_closeness=float(np.mean(team_cc)),
        team_median_closeness=float(np.median(team_cc)),
    )


def run_backtest(
    folds: Sequence[Fold],
    engine: SimulationEngine | None = None,
    *,
    n_iterations: int = DEFAULT_ITERATIONS,
    seed: int = 0,
    ramp_fraction: float = DEFAULT_RAMP_FRACTION,
    n_boot: int = st.DEFAULT_BOOTSTRAP,
    data_source: str = "unspecified",
    extra_manifest: dict[str, Any] | None = None,
    compare_edge_models_too: bool = True,
) -> BacktestReport:
    """Run ``engine`` on every fold and score its predictions.

    Raises LeakageError if any fold could see information from on or after its t₀.
    """
    engine = engine or SimulationEngine()
    for fold in folds:
        check_leakage(fold)
    preds = [_predict(f, engine, n_iterations, seed) for f in folds]
    for p in preds:
        p.ramp_days, p.ramped = _ramp_up(
            p.observed_closeness, ramp_fraction * p.team_median_closeness
        )

    manifest = {
        "validation_version": VALIDATION_VERSION,
        "engine_version": ENGINE_VERSION,
        "engine": engine.multiplex.as_dict(),
        "edge_model": engine.edge_model.as_dict(),
        "n_iterations": n_iterations,
        "seed": seed,
        "bootstrap": {"n": n_boot, "seed": st.BOOTSTRAP_SEED},
        "ramp_fraction_of_team_median": ramp_fraction,
        "milestones_days": list(MILESTONES),
        "data_source": data_source,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        **(extra_manifest or {}),
    }
    metrics = summarise(preds, n_boot=n_boot)
    if compare_edge_models_too:
        from validation.edge_eval import compare_edge_models

        metrics["edge_models"] = compare_edge_models(folds, engine)
    return BacktestReport(manifest=manifest, n_folds=len(preds), metrics=metrics, folds=preds)


def _ramp_up(observed: dict[int, float], threshold: float) -> tuple[float | None, bool]:
    """First milestone with closeness ≥ threshold (event), else censored at the last one."""
    if not observed:
        return None, False
    for days in sorted(observed):
        if observed[days] >= threshold:
            return float(days), True
    return float(max(observed)), False


# ── Scoring ───────────────────────────────────────────────────────────────────


def _edge_metrics(preds: list[FoldPrediction], n_boot: int) -> dict[str, Any]:
    def pooled(idx: np.ndarray, fn: Any) -> float | None:
        s = [x for i in idx for x in preds[i].edge_scores]
        y = [x for i in idx for x in preds[i].edge_labels]
        return fn(s, y)

    n = len(preds)
    labels = [x for p in preds for x in p.edge_labels]
    return {
        "n_pairs": len(labels),
        "base_rate": round(float(np.mean(labels)), 6) if labels else None,
        "roc_auc": st.bootstrap(n, lambda i: pooled(i, st.roc_auc), n_boot).as_dict(),
        "average_precision": st.bootstrap(
            n, lambda i: pooled(i, st.average_precision), n_boot
        ).as_dict(),
        "brier": st.bootstrap(n, lambda i: pooled(i, st.brier), n_boot).as_dict(),
    }


def _closeness_metrics(preds: list[FoldPrediction], n_boot: int) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for m in MILESTONES:
        have = [p for p in preds if m in p.observed_closeness]
        pred = [p.closeness_mean for p in have]
        obs = [p.observed_closeness[m] for p in have]
        inside = [p.closeness_p5 <= p.observed_closeness[m] <= p.closeness_p95 for p in have]
        out[f"day_{m}"] = {
            "spearman": st.correlation(pred, obs, "spearman").as_dict(),
            "pearson": st.correlation(pred, obs, "pearson").as_dict(),
            "interval_coverage_p5_p95": round(float(np.mean(inside)), 6) if have else None,
            "calibration": st.calibration_line(pred, obs),
        }
    final = [p for p in preds if MILESTONES[-1] in p.observed_closeness]
    obs90 = [p.observed_closeness[MILESTONES[-1]] for p in final]
    # Team structure drives both predicted and observed closeness, so a raw correlation
    # overstates what the *candidate* prediction adds.  The honest test is the gain over
    # a baseline that knows only the team (its mean closeness).
    out["team_baseline_day_90"] = {
        "baseline": "mean closeness of the team at t0 (no candidate information)",
        "spearman_baseline": st.correlation(
            [p.team_mean_closeness for p in final], obs90, "spearman"
        ).as_dict(),
        "delta_r2_stas_over_baseline": st.delta_r2(
            [p.team_mean_closeness for p in final],
            [p.closeness_mean for p in final],
            obs90,
            n_boot=n_boot,
        ).as_dict(),
    }
    iso = st.isotonic_fit(
        [p.closeness_mean for p in final], [p.observed_closeness[MILESTONES[-1]] for p in final]
    )
    out["isotonic_map_day_90"] = {"x": iso.x, "y": iso.y}
    return out


def _ttv_metrics(preds: list[FoldPrediction]) -> dict[str, Any]:
    have = [p for p in preds if p.ramp_days is not None]
    events = [p for p in have if p.ramped]
    curve = st.kaplan_meier([p.ramp_days for p in have], [p.ramped for p in have])
    out: dict[str, Any] = {
        "definition": (
            "first milestone (30/60/90 d) at which the hire's observed closeness reaches "
            "ramp_fraction × the median closeness of the team at t0; censored otherwise"
        ),
        "n": len(have),
        "n_events": len(events),
        "km_median_days": st.km_median(curve),
        "km_curve": curve,
        "spearman_ttv_vs_ramp_days_events_only": st.correlation(
            [p.ttv_weeks for p in events], [p.ramp_days for p in events], "spearman"
        ).as_dict(),
    }
    if len(have) >= MIN_HIRES_FOR_SURVIVAL:
        out["cox_log_hr_per_predicted_closeness"] = st.cox_1d(
            [p.ramp_days for p in have], [p.ramped for p in have],
            [p.closeness_mean for p in have],
        ).as_dict()
        out["survival_model"] = "cox (one covariate: predicted closeness)"
    else:
        out["cox_log_hr_per_predicted_closeness"] = None
        out["survival_model"] = (
            f"not fitted: {len(have)} hires < {MIN_HIRES_FOR_SURVIVAL}; "
            "the 2/C_C heuristic stays (ADR-019)"
        )
    return out


def _reliability(preds: list[FoldPrediction]) -> dict[str, Any]:
    pairs = [
        (p.closeness_mean, p.retest_closeness) for p in preds if p.retest_closeness is not None
    ]
    a = [x for x, _ in pairs]
    b = [y for _, y in pairs]
    return {
        "metric": "predicted closeness, snapshots one week apart",
        "icc_2_1": st.icc_2_1(a, b).as_dict(),
        "spearman": st.correlation(a, b, "spearman").as_dict(),
    }


def _incremental(preds: list[FoldPrediction], n_boot: int) -> dict[str, Any]:
    have = [
        p for p in preds
        if p.interview_score is not None and MILESTONES[-1] in p.observed_closeness
    ]
    if len(have) < MIN_HIRES_FOR_INCREMENTAL:
        return {
            "available": False,
            "n": len(have),
            "note": f"needs ≥ {MIN_HIRES_FOR_INCREMENTAL} hires with structured-interview scores",
        }
    est = st.delta_r2(
        [p.interview_score for p in have],
        [p.closeness_mean for p in have],
        [p.observed_closeness[MILESTONES[-1]] for p in have],
        n_boot=n_boot,
    )
    return {
        "available": True,
        "outcome": f"observed closeness at +{MILESTONES[-1]} d",
        "delta_r2_over_interview": est.as_dict(),
    }


def summarise(preds: list[FoldPrediction], n_boot: int = st.DEFAULT_BOOTSTRAP) -> dict[str, Any]:
    n_outcome = sum(1 for p in preds if MILESTONES[-1] in p.observed_closeness)
    return {
        "edges": _edge_metrics(preds, n_boot),
        "closeness": _closeness_metrics(preds, n_boot),
        "time_to_value": _ttv_metrics(preds),
        "reliability": _reliability(preds),
        "incremental_validity": _incremental(preds, n_boot),
        "profiles_current_not_at_hire": sum(1 for p in preds if p.profile_source != "at_hire"),
        "power": {
            "n_with_outcome": n_outcome,
            "target_r": TARGET_R,
            "power_at_target_r": round(st.power_for_r(TARGET_R, n_outcome), 4),
            "n_required_80pct": st.n_required_for_r(TARGET_R),
        },
    }
