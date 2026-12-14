"""ADR-019 statistics: hand-computed values and known simulated effects."""

from __future__ import annotations

import numpy as np
import pytest

from validation import stats as st


class TestDiscrimination:
    def test_auc_perfect_and_inverted(self) -> None:
        assert st.roc_auc([0.1, 0.2, 0.8, 0.9], [False, False, True, True]) == 1.0
        assert st.roc_auc([0.9, 0.8, 0.2, 0.1], [False, False, True, True]) == 0.0

    def test_auc_ties_count_half(self) -> None:
        assert st.roc_auc([0.5, 0.5], [False, True]) == 0.5

    def test_auc_one_class_is_undefined(self) -> None:
        assert st.roc_auc([0.1, 0.2], [True, True]) is None

    def test_average_precision_hand_computed(self) -> None:
        # ranking: pos, neg, pos → precision 1 at recall ½, 2/3 at recall 1 → (1 + 2/3)/2
        assert st.average_precision([0.9, 0.8, 0.7], [True, False, True]) == pytest.approx(5 / 6)

    def test_average_precision_ties_grouped(self) -> None:
        # all tied: precision at the single threshold = base rate
        assert st.average_precision([1, 1, 1, 1], [True, False, False, False]) == 0.25

    def test_brier(self) -> None:
        assert st.brier([1.0, 0.0, 0.5], [True, False, True]) == pytest.approx(0.25 / 3)


class TestPower:
    def test_adr_sample_size(self) -> None:
        assert st.n_required_for_r(0.20) == 194  # "about 190 hires"

    def test_power_at_required_n_is_eighty_percent(self) -> None:
        assert st.power_for_r(0.20, 194) == pytest.approx(0.80, abs=0.01)

    def test_power_grows_with_n(self) -> None:
        assert st.power_for_r(0.2, 30) < st.power_for_r(0.2, 100) < st.power_for_r(0.2, 300)


class TestCorrelation:
    def test_interval_contains_estimate(self) -> None:
        rng = np.random.default_rng(0)
        x = rng.normal(size=80)
        est = st.correlation(x, x + rng.normal(size=80), "pearson")
        assert est.ci_low < est.value < est.ci_high
        assert est.value == pytest.approx(0.7, abs=0.15)

    def test_too_few_points(self) -> None:
        assert st.correlation([1, 2, 3], [1, 2, 3]).value is None


class TestIsotonic:
    def test_pav_pools_violators(self) -> None:
        m = st.isotonic_fit([1, 2, 3, 4], [1.0, 3.0, 2.0, 4.0])
        assert [m(v) for v in (1, 2, 3, 4)] == pytest.approx([1.0, 2.5, 2.5, 4.0])

    def test_monotone_data_unchanged(self) -> None:
        m = st.isotonic_fit([0, 1, 2], [0.1, 0.2, 0.3])
        assert [m(v) for v in (0, 1, 2)] == pytest.approx([0.1, 0.2, 0.3])

    def test_calibration_line_perfect(self) -> None:
        cal = st.calibration_line([0.1, 0.2, 0.3, 0.4], [0.1, 0.2, 0.3, 0.4])
        assert cal == {"intercept_in_the_large": 0.0, "slope": 1.0}


class TestReliability:
    def test_identical_measurements(self) -> None:
        a = [0.1, 0.4, 0.2, 0.9, 0.5]
        assert st.icc_2_1(a, a).value == pytest.approx(1.0)

    def test_noise_lowers_icc(self) -> None:
        rng = np.random.default_rng(3)
        a = rng.normal(size=50)
        assert st.icc_2_1(a, a + rng.normal(0, 0.2, 50)).value > st.icc_2_1(
            a, a + rng.normal(0, 1.0, 50)
        ).value

    def test_systematic_shift_counts_against_absolute_agreement(self) -> None:
        a = np.linspace(0, 1, 20)
        assert st.icc_2_1(a, a + 0.5).value < 0.5


class TestIncrementalValidity:
    def test_loo_r2_matches_brute_force(self) -> None:
        rng = np.random.default_rng(0)
        X = rng.normal(size=(25, 2))
        y = X @ [1.0, -0.5] + rng.normal(size=25)
        press = 0.0
        for i in range(25):
            keep = np.arange(25) != i
            X1 = np.column_stack([np.ones(24), X[keep]])
            beta = np.linalg.lstsq(X1, y[keep], rcond=None)[0]
            press += (y[i] - np.r_[1.0, X[i]] @ beta) ** 2
        assert st.r2_loo(X, y) == pytest.approx(1 - press / ((y - y.mean()) ** 2).sum())

    def test_useless_predictor_interval_includes_zero(self) -> None:
        rng = np.random.default_rng(1)
        base = rng.normal(size=60)
        y = base + rng.normal(size=60)
        est = st.delta_r2(base, rng.normal(size=60), y, n_boot=300)
        assert est.ci_low < 0 < est.ci_high

    def test_useful_predictor_detected(self) -> None:
        rng = np.random.default_rng(2)
        base, extra = rng.normal(size=80), rng.normal(size=80)
        est = st.delta_r2(base, extra, base + extra + rng.normal(0, 0.5, 80), n_boot=300)
        assert est.ci_low > 0.2


class TestSurvival:
    def test_kaplan_meier_hand_computed(self) -> None:
        # times 1, 2(censored), 3, 4 → S(1) = 3/4, S(3) = 3/4 · 1/2, S(4) = 0
        curve = st.kaplan_meier([1, 2, 3, 4], [True, False, True, True])
        assert curve == [(1.0, 0.75), (3.0, 0.375), (4.0, 0.0)]
        assert st.km_median(curve) == 3.0

    def test_cox_recovers_known_log_hazard_ratio(self) -> None:
        rng = np.random.default_rng(5)
        x = rng.normal(size=500)
        t = rng.exponential(1 / np.exp(0.8 * x))
        c = rng.exponential(2.0, 500)
        est = st.cox_1d(np.minimum(t, c), t <= c, x)
        assert est.ci_low < 0.8 < est.ci_high
