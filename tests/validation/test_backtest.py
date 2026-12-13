"""ADR-019 backtest harness: leakage control, recovery of an injected effect, the null
world, report rendering and the release gate."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from apps.api.models.graph_models import EngineerNode, GraphEdge
from validation import gate
from validation.backtest import BacktestReport, LeakageError, check_leakage, run_backtest
from validation.baseline import BASELINE_PATH, GATE_CONFIG, synthetic_gate_report
from validation.report import to_json, to_markdown
from validation.synthetic import make_folds


def _synthetic(effect: float, seed: int = 0, n: int = 60) -> BacktestReport:
    return run_backtest(
        make_folds(n, effect=effect, seed=seed),
        n_iterations=GATE_CONFIG["n_iterations"],
        n_boot=GATE_CONFIG["n_boot"],
        data_source="synthetic",
    )


@pytest.fixture(scope="module")
def effect_report() -> BacktestReport:
    """The injected-effect world; also the configuration of the release-gate baseline."""
    return synthetic_gate_report()


@pytest.fixture(scope="module")
def null_report() -> BacktestReport:
    return _synthetic(0.0, seed=0)


# ── Leakage ───────────────────────────────────────────────────────────────────


class TestLeakage:
    def _fold(self):  # noqa: ANN202
        return make_folds(1, seed=3)[0]

    def test_clean_fold_passes(self) -> None:
        check_leakage(self._fold())

    def test_evidence_dated_after_t0_fails(self) -> None:
        fold = self._fold()
        e = fold.snapshot.edges[0].model_copy(update={"last_ts": fold.t0 + timedelta(days=3)})
        leaky = fold.__class__(**{**fold.__dict__, "snapshot": fold.snapshot.model_copy(
            update={"edges": [e, *fold.snapshot.edges[1:]]})})
        with pytest.raises(LeakageError, match="≥ t0"):
            check_leakage(leaky)
        with pytest.raises(LeakageError):
            run_backtest([leaky], n_iterations=10, n_boot=10)

    def test_snapshot_at_t0_fails(self) -> None:
        fold = self._fold()
        snap = fold.snapshot.model_copy(update={"as_of": fold.t0})
        with pytest.raises(LeakageError, match="not before t0"):
            check_leakage(fold.__class__(**{**fold.__dict__, "snapshot": snap}))

    def test_hire_in_graph_fails(self) -> None:
        fold = self._fold()
        hire = EngineerNode(id=fold.hire_id, name="h", skills=[], seniority="mid", team="t")
        snap = fold.snapshot.model_copy(update={"nodes": [*fold.snapshot.nodes, hire]})
        with pytest.raises(LeakageError, match="contains the hire"):
            check_leakage(fold.__class__(**{**fold.__dict__, "snapshot": snap}))

    def test_undated_evidence_fails(self) -> None:
        fold = self._fold()
        a, b = fold.snapshot.nodes[0].id, fold.snapshot.nodes[1].id
        undated = GraphEdge(source_id=a, target_id=b, relationship="REVIEWS_PR_OF", weight=3.0)
        snap = fold.snapshot.model_copy(update={"edges": [*fold.snapshot.edges, undated]})
        with pytest.raises(LeakageError, match="undated"):
            check_leakage(fold.__class__(**{**fold.__dict__, "snapshot": snap}))

    def test_known_after_t0_fails(self) -> None:
        fold = self._fold()
        snap = fold.snapshot.model_copy(update={"known_at": fold.t0 + timedelta(days=1)})
        with pytest.raises(LeakageError, match="known_at"):
            check_leakage(fold.__class__(**{**fold.__dict__, "snapshot": snap}))

    def test_leaky_retest_snapshot_fails(self) -> None:
        fold = self._fold()
        retest = fold.retest_snapshot.model_copy(update={"as_of": fold.t0 + timedelta(days=1)})
        with pytest.raises(LeakageError, match="retest_snapshot"):
            check_leakage(fold.__class__(**{**fold.__dict__, "retest_snapshot": retest}))


# ── Injected effect and null world ────────────────────────────────────────────


class TestRecoversInjectedEffect:
    def test_edges_beat_chance(self, effect_report: BacktestReport) -> None:
        auc = effect_report.metrics["edges"]["roc_auc"]
        assert auc["ci_95"][0] > 0.6
        ap = effect_report.metrics["edges"]["average_precision"]["value"]
        assert ap > effect_report.metrics["edges"]["base_rate"]

    def test_candidate_prediction_adds_over_team_baseline(
        self, effect_report: BacktestReport
    ) -> None:
        gain = effect_report.metrics["closeness"]["team_baseline_day_90"]
        assert gain["delta_r2_stas_over_baseline"]["ci_95"][0] > 0

    def test_reliability_reported(self, effect_report: BacktestReport) -> None:
        assert effect_report.metrics["reliability"]["icc_2_1"]["value"] > 0.8

    def test_survival_model_gated_on_sample_size(self, effect_report: BacktestReport) -> None:
        ttv = effect_report.metrics["time_to_value"]
        assert ttv["survival_model"].startswith("cox")  # 60 ≥ 50 hires: fitted
        assert ttv["cox_log_hr_per_predicted_closeness"] is not None

    def test_power_statement(self, effect_report: BacktestReport) -> None:
        p = effect_report.metrics["power"]
        assert p["n_with_outcome"] == GATE_CONFIG["n_hires"] and p["n_required_80pct"] == 194
        assert p["power_at_target_r"] < 0.8


class TestNullWorld:
    def test_edges_indistinguishable_from_chance(self, null_report: BacktestReport) -> None:
        lo, hi = null_report.metrics["edges"]["roc_auc"]["ci_95"]
        assert lo < 0.5 < hi

    def test_no_gain_over_team_baseline(self, null_report: BacktestReport) -> None:
        gain = null_report.metrics["closeness"]["team_baseline_day_90"]
        lo, hi = gain["delta_r2_stas_over_baseline"]["ci_95"]
        assert lo < 0 < hi


def test_deterministic() -> None:
    a = run_backtest(make_folds(5, seed=9), n_iterations=30, n_boot=50)
    b = run_backtest(make_folds(5, seed=9), n_iterations=30, n_boot=50)
    assert a.metrics == b.metrics
    # 5 hires < 50: the survival model is not fitted and the TTV heuristic stays
    assert "not fitted" in a.metrics["time_to_value"]["survival_model"]


# ── Report and gate ───────────────────────────────────────────────────────────


class TestReport:
    def test_markdown_flags_synthetic_and_power(self, effect_report: BacktestReport) -> None:
        md = to_markdown(effect_report)
        assert "SYNTHETIC DATA" in md.splitlines()[0]
        assert "underpowered" in md
        assert "194" in md

    def test_json_round_trip(self, effect_report: BacktestReport) -> None:
        data = json.loads(to_json(effect_report))
        assert data["n_folds"] == GATE_CONFIG["n_hires"]
        assert data["manifest"]["engine_version"]


class TestGate:
    def test_identical_reports_pass(self, effect_report: BacktestReport) -> None:
        d = json.loads(to_json(effect_report))
        assert gate.regressions(d, d) == []

    def test_regression_detected(self, effect_report: BacktestReport) -> None:
        d = json.loads(to_json(effect_report))
        worse = json.loads(to_json(effect_report))
        worse["metrics"]["edges"]["roc_auc"]["value"] -= 0.1
        worse["metrics"]["edges"]["brier"]["value"] += 0.1
        problems = gate.regressions(d, worse)
        assert any("roc_auc" in p for p in problems) and any("brier" in p for p in problems)

    def test_current_engine_no_worse_than_committed_baseline(
        self, effect_report: BacktestReport
    ) -> None:
        """The CI release gate on synthetic data (ADR-019 §7).  Regenerate the baseline
        deliberately — `python -m validation.baseline` — when a change is accepted."""
        baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
        assert gate.regressions(baseline, json.loads(to_json(effect_report))) == []
