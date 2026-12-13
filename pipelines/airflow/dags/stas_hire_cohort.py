"""stas_hire_cohort — weekly DAG that records the observed ramp-up of new hires (ADR-008).

Schedule: Mondays 03:00 UTC (after the nightly graph rebuild) | SLA: 1 hour

Pipeline:
  1. record_hire_cohort — HireCohortOperator: for every engineer hired in the last
     year, MERGEs weekly interaction counts and weighted closeness at
     +30/+60/+90/+180/+365 days into :HireCohort / :HireCohortObservation nodes.
     Idempotent: a rerun recomputes the same records.
  2. report_cohort      — @task: logs the run summary (hires, observations).

The records are the ground truth for time-to-value calibration and backtesting
(ADR-019). They are personal data about employees (ADR-016, ADR-017).
"""

from __future__ import annotations

from datetime import timedelta

from airflow.decorators import dag, task
from airflow.utils.dates import days_ago

# Operators are mounted as Airflow plugins (/opt/airflow/plugins).
# In tests, the conftest adds the operators directory to sys.path.
from hire_cohort import HireCohortOperator


@dag(
    dag_id="stas_hire_cohort",
    schedule="0 3 * * 1",
    start_date=days_ago(7),
    catchup=False,
    default_args={
        "owner": "stas-team",
        "retries": 1,
        "retry_delay": timedelta(minutes=10),
        "sla": timedelta(hours=1),
    },
    tags=["stas", "graph", "cohort"],
    doc_md=__doc__,
)
def stas_hire_cohort() -> None:
    record = HireCohortOperator(task_id="record_hire_cohort", tau_days=90.0)

    @task
    def report_cohort(summary: dict) -> dict:
        print(
            f"Hire cohort updated: {summary.get('hires', 0)} hires, "
            f"{summary.get('observations', 0)} milestone observations"
        )
        return summary

    report_cohort(record.output)


stas_hire_cohort_dag = stas_hire_cohort()
