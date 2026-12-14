"""Run the validation backtest and write its report (ADR-019).

    python -m validation.run --synthetic [--effect 1.5] [--hires 60] --out DIR
    python -m validation.run --org ORG_ID --out DIR          # Neo4j: NEO4J_URI etc.
    python -m validation.run --all-orgs --out DIR [--store]  # what the DAG runs

Writes ``<out>/<org>-<date>.json`` and ``.md``.  ``--store`` also records the report
as a ``(:ValidationReport)`` node of the tenant, which ``GET /admin/validation/latest``
serves.  Reports with fewer than ``--min-folds`` hires are still written (with their
power statement) — small n is declared, not hidden.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from validation import report as rep
from validation.backtest import DEFAULT_ITERATIONS, BacktestReport, run_backtest

_STORE_QUERY = """
CREATE (r:ValidationReport {
    org_id: $org_id, created_at: datetime($created_at), engine_version: $engine_version,
    n_folds: $n_folds, data_source: $data_source, report_json: $report_json
})
"""


def _write(report: BacktestReport, out: Path, name: str) -> tuple[Path, Path]:
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d")
    j, m = out / f"{name}-{stamp}.json", out / f"{name}-{stamp}.md"
    j.write_text(rep.to_json(report), encoding="utf-8")
    m.write_text(rep.to_markdown(report), encoding="utf-8")
    return j, m


async def _store(driver: Any, org_id: str, report: BacktestReport) -> None:
    async with driver.session() as session:
        await session.run(
            _STORE_QUERY,
            {
                "org_id": org_id,
                "created_at": report.manifest["created_at"],
                "engine_version": report.manifest["engine_version"],
                "n_folds": report.n_folds,
                "data_source": report.manifest["data_source"],
                "report_json": rep.to_json(report),
            },
        )


async def run_for_tenants(
    driver: Any, orgs: list[str], out: Path, n_iterations: int, seed: int, store: bool
) -> list[Path]:
    from apps.api.services.graph_service import edge_model_config, multiplex_config
    from simulation.monte_carlo import SimulationEngine
    from validation.data import load_folds

    engine = SimulationEngine(multiplex_config(), edge_model_config())
    written = []
    for org in orgs:
        folds, tau = await load_folds(driver, org)
        report = await asyncio.to_thread(
            run_backtest, folds, engine, n_iterations=n_iterations, seed=seed,
            data_source="neo4j", extra_manifest={"org_id": org},
        )
        report.metrics["tau_selection"] = tau
        written += _write(report, out, org)
        if store:
            await _store(driver, org, report)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ADR-019 validation backtest")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--synthetic", action="store_true")
    src.add_argument("--org")
    src.add_argument("--all-orgs", action="store_true")
    parser.add_argument("--out", type=Path, default=Path("validation-reports"))
    parser.add_argument("--effect", type=float, default=1.5)
    parser.add_argument("--hires", type=int, default=60)
    parser.add_argument("--n-iterations", type=int, default=DEFAULT_ITERATIONS)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--store", action="store_true")
    args = parser.parse_args(argv)

    if args.synthetic:
        from validation.synthetic import make_folds

        report = run_backtest(
            make_folds(args.hires, effect=args.effect, seed=args.seed),
            n_iterations=args.n_iterations, seed=args.seed, data_source="synthetic",
            extra_manifest={"synthetic_effect": args.effect},
        )
        for path in _write(report, args.out, f"synthetic-effect{args.effect:g}"):
            print(path)
        return 0

    from neo4j import AsyncGraphDatabase

    from apps.api.core.config import settings

    async def _go() -> list[Path]:
        driver = AsyncGraphDatabase.driver(
            settings.neo4j_uri, auth=(settings.neo4j_user, settings.neo4j_password)
        )
        try:
            if args.all_orgs:
                from validation.data import tenants_with_hires

                orgs = await tenants_with_hires(driver)
            else:
                orgs = [args.org]
            return await run_for_tenants(
                driver, orgs, args.out, args.n_iterations, args.seed, args.store
            )
        finally:
            await driver.close()

    for path in asyncio.run(_go()):
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())

