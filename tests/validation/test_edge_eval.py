"""ADR-012 — edge models compared on backtest folds, and the ECE statistic."""

from __future__ import annotations

import pytest

from simulation.monte_carlo import SimulationEngine
from validation import stats as st
from validation.backtest import run_backtest
from validation.edge_eval import KINDS, compare_edge_models
from validation.synthetic import make_folds


@pytest.fixture(scope="module")
def comparison() -> dict:
    return compare_edge_models(make_folds(n_hires=40, effect=2.5, seed=2), SimulationEngine())


class TestCompareEdgeModels:
    def test_every_model_scored(self, comparison: dict) -> None:
        assert set(comparison["models"]) == set(KINDS)
        for scores in comparison["models"].values():
            for key in ("roc_auc", "average_precision", "brier", "ece"):
                assert scores[key] is not None and 0 <= scores[key] <= 1

    def test_small_synthetic_teams_fall_back_to_heuristic(self, comparison: dict) -> None:
        assert comparison["models"]["auto"]["models_used"] == {"heuristic": 40}

    def test_new_models_do_not_inflate_the_candidate_degree(self, comparison: dict) -> None:
        """The legacy rule predicts far more ties than hires form (ADR-012 Context)."""
        models = comparison["models"]
        observed = models["skill_overlap"]["mean_observed_ties"]
        legacy_excess = models["skill_overlap"]["mean_predicted_ties"] - observed
        heuristic_excess = models["heuristic"]["mean_predicted_ties"] - observed
        assert legacy_excess > 0.5
        assert abs(heuristic_excess) < legacy_excess

    def test_new_models_are_better_calibrated(self, comparison: dict) -> None:
        models = comparison["models"]
        assert models["heuristic"]["brier"] < models["skill_overlap"]["brier"]
        assert models["heuristic"]["ece"] < models["skill_overlap"]["ece"]

    def test_backtest_report_includes_comparison(self) -> None:
        report = run_backtest(make_folds(n_hires=6, seed=3), n_iterations=20, n_boot=20)
        assert report.metrics["edge_models"]["engine_default"] == "skill_overlap"
        assert report.manifest["edge_model"]["kind"] == "skill_overlap"


class TestExpectedCalibrationError:
    def test_perfectly_calibrated(self) -> None:
        probs = [0.25] * 4 + [0.75] * 4
        labels = [True, False, False, False, True, True, True, False]
        assert st.expected_calibration_error(probs, labels) == pytest.approx(0.0)

    def test_overconfident(self) -> None:
        assert st.expected_calibration_error([0.9] * 10, [False] * 10) == pytest.approx(0.9)

    def test_empty(self) -> None:
        assert st.expected_calibration_error([], []) is None
