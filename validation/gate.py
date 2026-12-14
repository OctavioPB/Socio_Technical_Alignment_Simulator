"""Release gate (ADR-019 §7): a new engine version ships only if its backtest metrics are
no worse than the current version's, within tolerance.

    python -m validation.gate --baseline old.json --candidate new.json [--tolerance 0.02]

Exit code 1 lists every metric that regressed.  CI runs the synthetic version of this
gate (``tests/validation/test_gate.py``) against ``validation/baselines/synthetic.json``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

DEFAULT_TOLERANCE = 0.02

# metric path in the report → which direction is better
GATED: dict[tuple[str, ...], str] = {
    ("edges", "roc_auc", "value"): "higher",
    ("edges", "average_precision", "value"): "higher",
    ("edges", "brier", "value"): "lower",
    ("closeness", "day_90", "spearman", "value"): "higher",
    ("closeness", "team_baseline_day_90", "delta_r2_stas_over_baseline", "value"): "higher",
    ("reliability", "icc_2_1", "value"): "higher",
}


def _get(d: dict[str, Any], path: tuple[str, ...]) -> float | None:
    for key in path:
        if not isinstance(d, dict) or key not in d:
            return None
        d = d[key]
    return d if isinstance(d, int | float) else None


def regressions(
    baseline: dict[str, Any], candidate: dict[str, Any], tolerance: float = DEFAULT_TOLERANCE
) -> list[str]:
    """Human-readable list of gated metrics where the candidate is worse than tolerance."""
    problems = []
    for path, better in GATED.items():
        old = _get(baseline.get("metrics", {}), path)
        new = _get(candidate.get("metrics", {}), path)
        name = ".".join(path[:-1])
        if old is None:
            continue
        if new is None:
            problems.append(f"{name}: missing in candidate (baseline {old:.4f})")
            continue
        worse = new < old - tolerance if better == "higher" else new > old + tolerance
        if worse:
            problems.append(f"{name}: {old:.4f} → {new:.4f} ({better} is better)")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ADR-019 release gate")
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--tolerance", type=float, default=DEFAULT_TOLERANCE)
    args = parser.parse_args(argv)
    base = json.loads(args.baseline.read_text(encoding="utf-8"))
    cand = json.loads(args.candidate.read_text(encoding="utf-8"))
    problems = regressions(base, cand, args.tolerance)
    for p in problems:
        print(f"REGRESSION {p}")
    if not problems:
        print(
            f"ok: engine {cand['manifest']['engine_version']} is no worse than "
            f"{base['manifest']['engine_version']} (tolerance {args.tolerance})"
        )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
