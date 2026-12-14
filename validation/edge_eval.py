"""Candidate edge models compared on backtest folds (ADR-012 acceptance check).

For every fold, each edge model predicts the hire's ties from the as-of team graph
(the same graph the engine sees, after ``check_leakage``), and the prediction is
scored against the ties the hire actually formed in the first 90 days.  No Monte Carlo
is needed: the models give probabilities directly.  The legacy ``skill_overlap`` rule
gives a Poisson rate λ, scored as P(edge) = 1 − e^(−λ), which is what the engine's
``edge_presence`` converges to.

Reported per model: pooled ROC AUC, average precision (AUC-PR), Brier score, expected
calibration error, and the mean predicted versus observed number of ties per hire.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import numpy as np

from simulation.monte_carlo import SimulationEngine
from validation import stats as st

if TYPE_CHECKING:
    from validation.backtest import Fold

KINDS = ("skill_overlap", "heuristic", "learned", "auto")


def fold_probabilities(
    fold: Fold, engine: SimulationEngine
) -> tuple[list[float], list[bool], str]:
    """(P(edge) per team member, observed tie per member, model kind actually used)."""
    tem = engine.team_edge_model(fold.snapshot)
    pred = tem.predict(fold.candidate.skills)
    probs = (1.0 - np.exp(-pred.rate)) if pred.rate is not None else pred.probability
    by_peer = dict(zip(pred.peers, probs, strict=True))
    ids = tem.team.ids
    return (
        [float(by_peer.get(i, 0.0)) for i in ids],
        [i in fold.observed_peers for i in ids],
        tem.kind,
    )


def compare_edge_models(
    folds: Sequence[Fold],
    engine: SimulationEngine,
    kinds: Sequence[str] = KINDS,
) -> dict[str, Any]:
    """Score every edge model on the folds; ``engine`` supplies the graph model."""
    out: dict[str, Any] = {}
    for kind in kinds:
        config = replace(engine.edge_model, kind=kind)  # type: ignore[arg-type]
        variant = SimulationEngine(engine.multiplex, config)
        scores: list[float] = []
        labels: list[bool] = []
        predicted, observed = [], []
        used: dict[str, int] = {}
        for fold in folds:
            s, y, used_kind = fold_probabilities(fold, variant)
            scores += s
            labels += y
            predicted.append(sum(s))
            observed.append(sum(y))
            used[used_kind] = used.get(used_kind, 0) + 1
        out[kind] = {
            "roc_auc": st.roc_auc(scores, labels),
            "average_precision": st.average_precision(scores, labels),
            "brier": st.brier(scores, labels),
            "ece": st.expected_calibration_error(scores, labels),
            "mean_predicted_ties": round(float(np.mean(predicted)), 4) if folds else None,
            "mean_observed_ties": round(float(np.mean(observed)), 4) if folds else None,
            "models_used": used,
        }
    return {
        "n_folds": len(folds),
        "n_pairs": len(labels) if folds else 0,
        "engine_default": engine.edge_model.kind,
        "models": out,
    }
