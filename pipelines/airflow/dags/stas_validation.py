"""stas_validation — monthly predictive-validation backtest (ADR-019).

Schedule: 1st of the month, 05:00 UTC (after the weekly hire-cohort refresh) | SLA: 3 hours

Pipeline:
  1. run_backtest — runs ``python -m validation.run --all-orgs --store`` from the STAS
     source mounted at /opt/airflow/stas.  For every tenant with mature hires it rebuilds
     leakage-checked folds from the interaction log (as-of snapshots, t0 = hire date),
     predicts with the current engine and scores against :HireCohortObservation.
     Reports go to /opt/airflow/snapshots/validation/<org>-YYYYMMDD.{json,md} and to a
     :ValidationReport node read by ``GET /admin/validation/latest``.
     A fold with evidence at or after t0 aborts the run: a leaky backtest is worse than none.

The reports contain aggregate metrics and per-hire predictions for employees, so they are
personal data (ADR-016) and are tenant-scoped like everything else (ADR-005).
"""

from __future__ import annotations

from datetime import timedelta

from airflow.decorators import dag
from airflow.operators.bash import BashOperator
from airflow.utils.dates import days_ago

STAS_SRC = "/opt/airflow/stas"
REPORT_DIR = "/opt/airflow/snapshots/validation"


@dag(
    dag_id="stas_validation",
    schedule="0 5 1 * *",
    start_date=days_ago(31),
    catchup=False,
    max_active_runs=1,
    default_args={
        "owner": "stas-team",
        "retries": 0,  # a failure (e.g. leakage) needs a human, not a retry
        "sla": timedelta(hours=3),
    },
    tags=["stas", "validation", "ml"],
    doc_md=__doc__,
)
def stas_validation() -> None:
    BashOperator(
        task_id="run_backtest",
        bash_command=(
            f"cd {STAS_SRC} && python -m validation.run --all-orgs --store "
            f"--out {REPORT_DIR}"
        ),
        env={"PYTHONPATH": STAS_SRC},
        append_env=True,
        execution_timeout=timedelta(hours=3),
    )


stas_validation_dag = stas_validation()
