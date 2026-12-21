"""Statistics for the validation program (ADR-019).  Pure NumPy/SciPy, no I/O.

Everything that reports an estimate also reports its uncertainty: Fisher-z intervals
for correlations, percentile bootstrap (fixed seed, resampling *hires*) for the rest.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np
from scipy import optimize, stats

BOOTSTRAP_SEED = 0
DEFAULT_BOOTSTRAP = 1000


@dataclass(frozen=True)
class Estimate:
    value: float | None
    ci_low: float | None
    ci_high: float | None
    n: int

    def as_dict(self) -> dict:
        return {"value": self.value, "ci_95": [self.ci_low, self.ci_high], "n": self.n}


_NONE = Estimate(None, None, None, 0)


def _r(x: float | None) -> float | None:
    return None if x is None or not math.isfinite(x) else round(float(x), 6)


# ── Discrimination ────────────────────────────────────────────────────────────


def roc_auc(scores: Sequence[float], labels: Sequence[bool]) -> float | None:
    """Mann-Whitney AUC (ties count ½); None with only one class."""
    s, y = np.asarray(scores, float), np.asarray(labels, bool)
    n_pos, n_neg = int(y.sum()), int((~y).sum())
    if n_pos == 0 or n_neg == 0:
        return None
    ranks = stats.rankdata(s)
    return float((ranks[y].sum() - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg))


def average_precision(scores: Sequence[float], labels: Sequence[bool]) -> float | None:
    """Area under the precision-recall curve (step-wise, ties grouped); None without positives.

    Compare with the base rate (share of positives), which a random ranking scores.
    """
    s, y = np.asarray(scores, float), np.asarray(labels, bool)
    n_pos = int(y.sum())
    if n_pos == 0:
        return None
    order = np.argsort(-s, kind="mergesort")
    s, y = s[order], y[order]
    # evaluate only at the last element of each tie group
    last = np.r_[s[1:] != s[:-1], True]
    tp = np.cumsum(y)[last]
    k = np.flatnonzero(last) + 1
    precision = tp / k
    recall = tp / n_pos
    prev = np.r_[0.0, recall[:-1]]
    return float(((recall - prev) * precision).sum())


def brier(probs: Sequence[float], labels: Sequence[bool]) -> float | None:
    p, y = np.asarray(probs, float), np.asarray(labels, float)
    return None if p.size == 0 else float(np.mean((p - y) ** 2))


def expected_calibration_error(
    probs: Sequence[float], labels: Sequence[bool], n_bins: int = 10
) -> float | None:
    """ECE: Σ_b (n_b / n) · |mean predicted − observed rate| over equal-width bins."""
    p = np.asarray(probs, dtype=float)
    y = np.asarray(labels, dtype=float)
    if p.size == 0:
        return None
    bins = np.minimum((p * n_bins).astype(int), n_bins - 1)
    ece = 0.0
    for b in range(n_bins):
        mask = bins == b
        if mask.any():
            ece += mask.mean() * abs(float(p[mask].mean()) - float(y[mask].mean()))
    return _r(ece)


# ── Association ───────────────────────────────────────────────────────────────


def correlation(x: Sequence[float], y: Sequence[float], method: str = "spearman") -> Estimate:
    """Pearson or Spearman r with a Fisher-z 95 % interval (Bonett-Wright SE for Spearman)."""
    a, b = np.asarray(x, float), np.asarray(y, float)
    n = a.size
    if n < 4 or np.std(a) == 0 or np.std(b) == 0:
        return Estimate(None, None, None, n)
    r = stats.spearmanr(a, b).statistic if method == "spearman" else stats.pearsonr(a, b).statistic
    r = float(np.clip(r, -0.999999, 0.999999))
    se = math.sqrt((1 + r * r / 2) / (n - 3)) if method == "spearman" else 1 / math.sqrt(n - 3)
    z = math.atanh(r)
    return Estimate(_r(r), _r(math.tanh(z - 1.96 * se)), _r(math.tanh(z + 1.96 * se)), n)


def n_required_for_r(r: float, alpha: float = 0.05, power: float = 0.80) -> int:
    """Sample size to detect correlation r (two-sided), Fisher-z approximation.

    r = 0.20 → 194 (the ADR's "about 190 hires").
    """
    za, zb = stats.norm.ppf(1 - alpha / 2), stats.norm.ppf(power)
    return int(math.ceil(((za + zb) / math.atanh(r)) ** 2 + 3))


def power_for_r(r: float, n: int, alpha: float = 0.05) -> float:
    """Power of a two-sided test of ρ = 0 when the true correlation is r."""
    if n <= 3:
        return 0.0
    za = stats.norm.ppf(1 - alpha / 2)
    shift = math.atanh(r) * math.sqrt(n - 3)
    return float(stats.norm.cdf(shift - za) + stats.norm.cdf(-shift - za))


# ── Bootstrap ─────────────────────────────────────────────────────────────────


def bootstrap(
    n_units: int,
    statistic: Callable[[np.ndarray], float | None],
    n_boot: int = DEFAULT_BOOTSTRAP,
    seed: int = BOOTSTRAP_SEED,
) -> Estimate:
    """Percentile bootstrap over units (hires).  ``statistic(idx)`` gets resampled indices."""
    point = statistic(np.arange(n_units)) if n_units else None
    if point is None or n_units < 2:
        return Estimate(_r(point) if point is not None else None, None, None, n_units)
    rng = np.random.default_rng(seed)
    draws = [statistic(rng.integers(0, n_units, n_units)) for _ in range(n_boot)]
    vals = np.array([d for d in draws if d is not None and math.isfinite(d)])
    if vals.size < n_boot // 2:
        return Estimate(_r(point), None, None, n_units)
    lo, hi = np.percentile(vals, [2.5, 97.5])
    return Estimate(_r(point), _r(lo), _r(hi), n_units)


# ── Calibration ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class IsotonicMap:
    """Non-decreasing step map from predicted to observed (pool-adjacent-violators)."""

    x: list[float]  # knot positions (block means of the predictor)
    y: list[float]  # fitted values at the knots

    def __call__(self, value: float) -> float:
        if not self.x:
            return float("nan")
        return float(np.interp(value, self.x, self.y))


def isotonic_fit(x: Sequence[float], y: Sequence[float]) -> IsotonicMap:
    """Least-squares isotonic regression of y on x (PAV)."""
    a, b = np.asarray(x, float), np.asarray(y, float)
    if a.size == 0:
        return IsotonicMap([], [])
    order = np.argsort(a, kind="mergesort")
    a, b = a[order], b[order]
    blocks: list[list[float]] = []  # [sum_y, count, min_x, max_x]
    for xi, yi in zip(a, b, strict=True):
        blocks.append([yi, 1.0, xi, xi])
        while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] >= blocks[-1][0] / blocks[-1][1]:
            s, c, _, hi = blocks.pop()
            blocks[-1][0] += s
            blocks[-1][1] += c
            blocks[-1][3] = hi
    xs: list[float] = []
    ys: list[float] = []
    for total, count, lo, hi in blocks:  # flat inside a block, linear between blocks
        for knot in (lo, hi) if hi > lo else (lo,):
            xs.append(round(float(knot), 6))
            ys.append(round(float(total / count), 6))
    return IsotonicMap(x=xs, y=ys)


def calibration_line(predicted: Sequence[float], observed: Sequence[float]) -> dict:
    """Calibration-in-the-large (mean observed − mean predicted) and slope of observed on
    predicted (1 = well calibrated spread; < 1 = predictions too extreme)."""
    p, o = np.asarray(predicted, float), np.asarray(observed, float)
    if p.size < 3 or np.var(p) == 0:
        return {"intercept_in_the_large": None, "slope": None}
    slope = float(np.cov(p, o, ddof=1)[0, 1] / np.var(p, ddof=1))
    return {
        "intercept_in_the_large": _r(float(o.mean() - p.mean())),
        "slope": _r(slope),
    }


# ── Reliability ───────────────────────────────────────────────────────────────


def icc_2_1(first: Sequence[float], second: Sequence[float]) -> Estimate:
    """Shrout-Fleiss ICC(2,1), absolute agreement, two measurements per subject, with the
    McGraw-Wong F-based 95 % interval."""
    y = np.column_stack([np.asarray(first, float), np.asarray(second, float)])
    n, k = y.shape
    if n < 3:
        return Estimate(None, None, None, n)
    grand = y.mean()
    ss_rows = k * ((y.mean(axis=1) - grand) ** 2).sum()
    ss_cols = n * ((y.mean(axis=0) - grand) ** 2).sum()
    ss_err = ((y - grand) ** 2).sum() - ss_rows - ss_cols
    msr, msc = ss_rows / (n - 1), ss_cols / (k - 1)
    mse = ss_err / ((n - 1) * (k - 1))
    denom = msr + (k - 1) * mse + k * (msc - mse) / n
    if denom <= 0:
        return Estimate(None, None, None, n)
    icc = (msr - mse) / denom
    # McGraw & Wong (1996) case 2A
    a = k * icc / (n * (1 - icc)) if icc < 1 else 0.0
    b = 1 + k * icc * (n - 1) / (n * (1 - icc)) if icc < 1 else 1.0
    v = (a * msc + b * mse) ** 2 / (
        (a * msc) ** 2 / (k - 1) + (b * mse) ** 2 / ((n - 1) * (k - 1))
    ) if icc < 1 and (a * msc + b * mse) > 0 else float("inf")
    f_lo = stats.f.ppf(0.975, n - 1, v) if math.isfinite(v) else None
    f_hi = stats.f.ppf(0.975, v, n - 1) if math.isfinite(v) else None
    lo = hi = None
    if f_lo is not None:
        lo = n * (msr - f_lo * mse) / (
            f_lo * (k * msc + (k * n - k - n) * mse) + n * msr
        )
        hi = n * (f_hi * msr - mse) / (k * msc + (k * n - k - n) * mse + n * f_hi * msr)
    return Estimate(_r(icc), _r(lo), _r(hi), n)


# ── Incremental validity ──────────────────────────────────────────────────────


def r2_loo(X: np.ndarray, y: np.ndarray) -> float | None:
    """Out-of-sample R² of OLS with intercept, by leave-one-out.

    Closed form: the LOO residual is e_i / (1 − h_ii) with h the hat matrix.  Unlike
    in-sample R² it is not inflated by adding predictors and can be negative.
    """
    X1 = np.column_stack([np.ones(len(y)), X])
    tss = ((y - y.mean()) ** 2).sum()
    if tss <= 0 or len(y) <= X1.shape[1] + 1:
        return None
    pinv = np.linalg.pinv(X1)
    hat = np.einsum("ij,ji->i", X1, pinv)
    if np.any(hat >= 1 - 1e-9):
        return None
    resid = y - X1 @ (pinv @ y)
    press = ((resid / (1 - hat)) ** 2).sum()
    return float(1 - press / tss)


def delta_r2(
    baseline: Sequence[float], stas: Sequence[float], outcome: Sequence[float],
    n_boot: int = DEFAULT_BOOTSTRAP,
) -> Estimate:
    """Out-of-sample (LOO) R²(baseline + STAS) − R²(baseline), bootstrapped over hires.

    In-sample ΔR² is never negative, so its interval would exclude 0 even when STAS adds
    nothing; the LOO version does not have that bias.
    """
    b, s, o = (np.asarray(v, float) for v in (baseline, stas, outcome))

    def stat(idx: np.ndarray) -> float | None:
        full = r2_loo(np.column_stack([b[idx], s[idx]]), o[idx])
        base = r2_loo(b[idx][:, None], o[idx])
        return None if full is None or base is None else full - base

    return bootstrap(o.size, stat, n_boot=n_boot)


# ── Time to ramp-up (survival) ────────────────────────────────────────────────


def kaplan_meier(times: Sequence[float], events: Sequence[bool]) -> list[tuple[float, float]]:
    """(time, S(t)) at each event time."""
    t, e = np.asarray(times, float), np.asarray(events, bool)
    surv, out = 1.0, []
    for u in np.unique(t[e]):
        at_risk = int((t >= u).sum())
        d = int(((t == u) & e).sum())
        surv *= 1 - d / at_risk
        out.append((float(u), round(surv, 6)))
    return out


def km_median(curve: list[tuple[float, float]]) -> float | None:
    return next((t for t, s in curve if s <= 0.5), None)


def cox_1d(
    times: Sequence[float], events: Sequence[bool], covariate: Sequence[float]
) -> Estimate:
    """Cox proportional hazards with one covariate (Breslow ties): log hazard ratio per
    unit of the covariate with a Wald 95 % interval."""
    t, e, x = np.asarray(times, float), np.asarray(events, bool), np.asarray(covariate, float)
    n = t.size
    if n < 5 or e.sum() == 0 or np.std(x) == 0:
        return Estimate(None, None, None, n)
    event_times = np.unique(t[e])
    risk = [t >= u for u in event_times]
    tied = [(t == u) & e for u in event_times]

    def neg_pll(beta: float) -> float:
        val = 0.0
        for r, d in zip(risk, tied, strict=True):
            val += beta * x[d].sum() - d.sum() * np.log(np.exp(beta * x[r]).sum())
        return -val

    res = optimize.minimize_scalar(neg_pll, bounds=(-50, 50), method="bounded")
    beta = float(res.x)
    info = 0.0
    for r, d in zip(risk, tied, strict=True):
        w = np.exp(beta * x[r])
        mean = (w * x[r]).sum() / w.sum()
        info += d.sum() * ((w * x[r] ** 2).sum() / w.sum() - mean**2)
    if info <= 0:
        return Estimate(_r(beta), None, None, n)
    se = 1 / math.sqrt(info)
    return Estimate(_r(beta), _r(beta - 1.96 * se), _r(beta + 1.96 * se), n)
