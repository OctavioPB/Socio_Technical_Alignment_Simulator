"""Validation report rendering (ADR-019): JSON for machines, Markdown for the model card.

Every estimate is printed with its 95 % interval and n; the power statement is always
included, and a synthetic data source is stated in the title, not in a footnote.
"""

from __future__ import annotations

import json
from typing import Any

from validation.backtest import MILESTONES, BacktestReport


def _est(e: dict | None, digits: int = 3) -> str:
    if not e or e.get("value") is None:
        return "n/a"
    lo, hi = e.get("ci_95") or [None, None]
    ci = f" [{lo:.{digits}f}, {hi:.{digits}f}]" if lo is not None and hi is not None else ""
    return f"{e['value']:.{digits}f}{ci} (n={e['n']})"


def _num(x: Any, digits: int = 3) -> str:
    return "n/a" if x is None else f"{x:.{digits}f}"


def to_json(report: BacktestReport) -> str:
    return json.dumps(report.as_dict(), indent=2, sort_keys=True, default=str)


def to_markdown(report: BacktestReport, title: str | None = None) -> str:
    m, man = report.metrics, report.manifest
    synthetic = man.get("data_source") == "synthetic"
    heading = title or "STAS predictive validation report"
    if synthetic:
        heading += " — SYNTHETIC DATA (harness check, not evidence about people)"
    e, c, t = m["edges"], m["closeness"], m["time_to_value"]
    base = c["team_baseline_day_90"]
    p = m["power"]
    lines = [
        f"# {heading}",
        "",
        f"- Engine **{man['engine_version']}**, validation {man['validation_version']}, "
        f"{man['n_iterations']} Monte Carlo iterations, seed {man['seed']}",
        f"- Data source: `{man['data_source']}` · hires (folds): **{report.n_folds}** · "
        f"created {man['created_at']}",
        f"- Graph model: `{json.dumps(man['engine'], sort_keys=True)}`",
        "",
        "## Power statement",
        "",
        f"{p['n_with_outcome']} hires have an observed +{MILESTONES[-1]}-day outcome. Power to "
        f"detect a correlation of r = {p['target_r']:.2f} (two-sided, α = 0.05) is "
        f"**{p['power_at_target_r']:.0%}**; 80 % power needs about {p['n_required_80pct']} hires. "
        + (
            "Results below are therefore **underpowered**: intervals are wide and a null "
            "finding is not evidence of no effect."
            if p["power_at_target_r"] < 0.8
            else "The sample meets the planned power."
        ),
        "",
        "## Candidate edges (who the hire actually worked with in the first 90 days)",
        "",
        "| Metric | Estimate [95 % CI] | Reference |",
        "|---|---|---|",
        f"| ROC AUC | {_est(e['roc_auc'])} | 0.5 = random |",
        f"| Average precision (AUC-PR) | {_est(e['average_precision'])} | base rate "
        f"{_num(e['base_rate'])} |",
        f"| Brier score | {_est(e['brier'])} | lower is better |",
        "",
        f"{e['n_pairs']} hire–teammate pairs; intervals bootstrap hires, not pairs.",
        "",
        "## Closeness after joining",
        "",
        "| Day | Spearman ρ [95 % CI] | Observed inside predicted p5–p95 | Calibration slope |",
        "|---|---|---|---|",
    ]
    for d in MILESTONES:
        row = c[f"day_{d}"]
        lines.append(
            f"| +{d} | {_est(row['spearman'])} | {_num(row['interval_coverage_p5_p95'], 2)} "
            f"(nominal 0.90) | {_num(row['calibration']['slope'])} |"
        )
    lines += [
        "",
        f"**Gain over a team-only baseline** ({base['baseline']}): baseline ρ = "
        f"{_est(base['spearman_baseline'])}; out-of-sample ΔR² of the STAS prediction = "
        f"{_est(base['delta_r2_stas_over_baseline'])}. Team structure drives both predicted "
        "and observed closeness, so this — not the raw correlation — is the evidence that "
        "the *candidate* prediction adds information.",
        "",
        "## Time to value",
        "",
        f"Ramp-up: {t['definition']}. {t['n_events']} of {t['n']} hires ramped up; "
        f"Kaplan-Meier median {_num(t['km_median_days'], 0)} days. Spearman of predicted "
        f"TTV with observed ramp-up days (ramped hires only): "
        f"{_est(t['spearman_ttv_vs_ramp_days_events_only'])}. Survival model: "
        f"{t['survival_model']}"
        + (
            f"; log hazard ratio per unit predicted closeness "
            f"{_est(t['cox_log_hr_per_predicted_closeness'])}."
            if t["cox_log_hr_per_predicted_closeness"]
            else "."
        ),
        "",
        "## Reliability (test-retest)",
        "",
        f"Predicted closeness on snapshots one week apart: ICC(2,1) "
        f"{_est(m['reliability']['icc_2_1'])}; Spearman "
        f"{_est(m['reliability']['spearman'])}.",
        "",
        "## Incremental validity over structured interviews",
        "",
    ]
    inc = m["incremental_validity"]
    if inc["available"]:
        lines.append(
            f"Out-of-sample ΔR² of STAS over the interview score for {inc['outcome']}: "
            f"{_est(inc['delta_r2_over_interview'])}. If the interval includes 0, STAS has "
            "not been shown to add to the interview."
        )
    else:
        lines.append(f"Not available ({inc['note']}; n = {inc['n']}).")
    lines += [
        "",
        "## Caveats",
        "",
        f"- Profiles taken from the current record instead of the hiring-time record: "
        f"{m['profiles_current_not_at_hire']} (a leakage risk; excluded from claims).",
        "- Folds passed the automated leakage check (no evidence dated at or after t0, "
        "no undated evidence, hire absent from the as-of graph).",
        "- The observed outcomes are network positions, not job performance.",
        "",
    ]
    return "\n".join(lines)
