"""The synthetic release-gate baseline (ADR-019 §7).

    python -m validation.baseline     # regenerate validation/baselines/synthetic.json

CI recomputes the same synthetic backtest with the current engine and fails if any
gated metric is worse than this file by more than the tolerance
(``tests/validation/test_backtest.py::TestGate``).  Regenerate it only when a change
to the engine has been reviewed and accepted, and say so in the PR.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from validation.backtest import BacktestReport, run_backtest
from validation.report import to_json
from validation.synthetic import make_folds

BASELINE_PATH = Path(__file__).resolve().parent / "baselines" / "synthetic.json"
GATE_CONFIG = {"n_hires": 60, "effect": 2.5, "seed": 0, "n_iterations": 100, "n_boot": 200}


def synthetic_gate_report() -> BacktestReport:
    c = GATE_CONFIG
    return run_backtest(
        make_folds(int(c["n_hires"]), effect=float(c["effect"]), seed=int(c["seed"])),
        n_iterations=int(c["n_iterations"]),
        n_boot=int(c["n_boot"]),
        data_source="synthetic",
        extra_manifest={"gate_config": dict(c)},
    )


def main() -> int:
    report = synthetic_gate_report()
    data = json.loads(to_json(report))
    data["manifest"].pop("created_at", None)  # keep the file stable across regenerations
    BASELINE_PATH.parent.mkdir(parents=True, exist_ok=True)
    BASELINE_PATH.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(BASELINE_PATH)
    return 0


if __name__ == "__main__":
    sys.exit(main())
