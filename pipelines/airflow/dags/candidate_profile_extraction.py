"""stas_candidate_profile_extract — on-demand candidate profile pipeline.

Triggered via Airflow REST API with one candidate:
  conf = {"candidate_id": "cand_abc123", "github_url": "https://github.com/user/repo"}
or many (e.g. re-extraction after a model change, ADR-013):
  conf = {"candidates": [{"candidate_id": "...", "github_url": "..."}, ...]}

Pipeline:
  1. validate_input        — validate the candidate list.
  2. extract_skills_static — GitHub API: repo languages, topics, README keywords.
  3. extract_skills_nlp    — Claude via the Message Batches API (ADR-013, ≈50 % cheaper;
                             the interactive /candidates/extract stays synchronous).
  4. write_candidate_node  — MERGE :Candidate nodes into Neo4j.
"""

from __future__ import annotations

import os
import re
from datetime import timedelta
from typing import Any

from airflow.decorators import dag, task
from airflow.operators.python import get_current_context
from airflow.utils.dates import days_ago

# STAS source inside the Airflow container (read-only mount, see docker-compose.yml).
_STAS_SRC = os.environ.get("STAS_SRC", "/opt/airflow/stas")
# A batch normally ends within an hour; the API allows up to 24 h.
_BATCH_TIMEOUT = timedelta(hours=24)

_TECH_KEYWORDS: frozenset[str] = frozenset(
    {
        "python", "typescript", "javascript", "go", "rust", "java", "kotlin",
        "react", "fastapi", "django", "flask", "postgresql", "neo4j", "kafka",
        "redis", "docker", "kubernetes", "terraform", "aws", "gcp", "azure",
        "machine-learning", "deep-learning", "pytorch", "tensorflow", "sklearn",
        "spark", "airflow", "dbt",
    }
)


def _slack_alert(context: dict) -> None:
    webhook = os.environ.get("SLACK_ALERT_WEBHOOK_URL", "")
    if not webhook:
        return
    import requests

    dag_id = context["dag"].dag_id
    task_id = context["task_instance"].task_id
    run_id = context.get("run_id", "")
    requests.post(
        webhook,
        json={
            "text": (
                f":red_circle: *STAS* — `{dag_id}` / `{task_id}` failed"
                f" (run: `{run_id}`)"
            )
        },
        timeout=5,
    )


@dag(
    dag_id="stas_candidate_profile_extract",
    schedule=None,  # on-demand only — triggered via REST API
    start_date=days_ago(1),
    catchup=False,
    default_args={
        "owner": "stas-team",
        "retries": 2,
        "retry_delay": timedelta(minutes=2),
        "sla": timedelta(hours=2),
        "on_failure_callback": _slack_alert,
    },
    params={
        "candidate_id": "",
        "github_url": "",
        "candidates": [],
    },
    tags=["stas", "candidate"],
    doc_md=__doc__,
)
def stas_candidate_profile_extract() -> None:
    @task
    def validate_input() -> list[dict]:
        """Validate DAG run params; raise ValueError on bad input."""
        context = get_current_context()
        params = context["params"]
        raw: list[Any] = list(params.get("candidates") or [])
        if params.get("candidate_id") or params.get("github_url"):
            raw.append(
                {"candidate_id": params.get("candidate_id"), "github_url": params.get("github_url")}
            )
        if not raw:
            raise ValueError("Provide candidate_id + github_url, or a non-empty candidates list")

        items: list[dict] = []
        seen: set[str] = set()
        for entry in raw:
            candidate_id = str(entry.get("candidate_id", "")).strip()
            github_url = str(entry.get("github_url", "")).strip()
            if not candidate_id:
                raise ValueError("candidate_id is required and must be non-empty")
            if candidate_id in seen:
                raise ValueError("candidate_id values must be unique")
            if not github_url.startswith("https://github.com/"):
                raise ValueError(
                    f"github_url must start with 'https://github.com/', got: {github_url!r}"
                )
            seen.add(candidate_id)
            items.append({"candidate_id": candidate_id, "github_url": github_url})
        return items

    @task
    def extract_skills_static(items: list[dict]) -> list[dict]:
        """Detect skills from GitHub repo metadata for every candidate."""
        return [_static_skills(item) for item in items]

    def _static_skills(params: dict) -> dict:
        """Detect skills from GitHub repo metadata (languages, topics, README).

        Uses the unauthenticated GitHub API for public repos. Falls back
        gracefully on network failures so a transient GitHub outage does not
        block the pipeline.
        """
        import requests

        candidate_id = params["candidate_id"]
        github_url = params["github_url"]

        parts = github_url.rstrip("/").split("/")
        if len(parts) < 5:
            raise ValueError(f"Cannot parse owner/repo from {github_url!r}")
        owner, repo = parts[-2], parts[-1]

        skills: set[str] = set()
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        base = f"https://api.github.com/repos/{owner}/{repo}"

        # ── Repo languages ────────────────────────────────────────────────────
        try:
            resp = requests.get(f"{base}/languages", headers=headers, timeout=10)
            if resp.ok:
                skills.update(lang.lower() for lang in resp.json())
        except requests.RequestException:
            pass

        # ── Repo topics ───────────────────────────────────────────────────────
        try:
            resp = requests.get(f"{base}/topics", headers=headers, timeout=10)
            if resp.ok:
                skills.update(resp.json().get("names", []))
        except requests.RequestException:
            pass

        # ── README keyword scan ───────────────────────────────────────────────
        try:
            resp = requests.get(
                f"{base}/readme",
                headers={**headers, "Accept": "application/vnd.github.raw+json"},
                timeout=10,
            )
            if resp.ok:
                readme = resp.text.lower()
                skills.update(kw for kw in _TECH_KEYWORDS if re.search(rf"\b{kw}\b", readme))
        except requests.RequestException:
            pass

        return {
            "candidate_id": candidate_id,
            "github_url": github_url,
            "skills": sorted(skills),
        }

    @task(execution_timeout=_BATCH_TIMEOUT + timedelta(minutes=30))
    def extract_skills_nlp(static_results: list[dict]) -> list[dict]:
        """Claude extraction for all candidates in one Message Batches API call.

        Same prompt, schema and model as the interactive endpoint (ADR-013), without
        server-side fallbacks (the Batches API rejects them). A candidate whose
        extraction fails, or a failed batch, falls back to static skills only.
        """
        import logging
        import sys

        log = logging.getLogger(__name__)
        if _STAS_SRC not in sys.path:
            sys.path.insert(0, _STAS_SRC)

        def _static_only(result: dict) -> dict:
            return {
                **result,
                "collaboration_vector": [],
                "domain_expertise": [],
                "graph_position_estimate": "generalist",
            }

        try:
            from apps.api.services.nlp_agent import (
                BatchItem,
                extract_candidate_profiles_batch_sync,
            )

            profiles = extract_candidate_profiles_batch_sync(
                [BatchItem(r["candidate_id"], r["github_url"]) for r in static_results],
                timeout_seconds=_BATCH_TIMEOUT.total_seconds(),
            )
        except Exception as exc:
            log.warning("NLP batch failed — using static skills only: %s", type(exc).__name__)
            return [_static_only(r) for r in static_results]

        enriched: list[dict] = []
        for result in static_results:
            profile = profiles.get(result["candidate_id"])
            if profile is None or not hasattr(profile, "skills"):
                log.warning("NLP extraction failed for one candidate: %s", profile)
                enriched.append(_static_only(result))
                continue
            enriched.append(
                {
                    **result,
                    # Merge NLP-extracted skills with static ones
                    "skills": sorted({s.skill for s in profile.skills} | set(result["skills"])),
                    "collaboration_vector": profile.collaboration_vector.as_list(),
                    "domain_expertise": profile.domain_expertise,
                    "graph_position_estimate": profile.graph_position_estimate,
                }
            )
        return enriched

    @task
    def write_candidate_node(profiles: list[dict]) -> list[str]:
        """MERGE :Candidate nodes into Neo4j; return the candidate_ids."""
        from neo4j import GraphDatabase

        rows = [
            {
                "id": profile["candidate_id"],
                "github_url": profile["github_url"],
                "skills": profile["skills"],
                "collab_vector": profile.get("collaboration_vector", []),
                "domain_expertise": profile.get("domain_expertise", []),
                "graph_position_estimate": profile.get("graph_position_estimate", "generalist"),
            }
            for profile in profiles
        ]
        driver = GraphDatabase.driver(
            os.environ.get("NEO4J_URI", "bolt://localhost:7687"),
            auth=(
                os.environ.get("NEO4J_USER", "neo4j"),
                os.environ.get("NEO4J_PASSWORD", "changeme_dev"),
            ),
        )
        try:
            with driver.session() as session:
                session.run(
                    """
                    UNWIND $rows AS row
                    MERGE (c:Candidate {id: row.id})
                    SET c.github_url              = row.github_url,
                        c.skills                  = row.skills,
                        c.collaboration_vector     = row.collab_vector,
                        c.domain_expertise         = row.domain_expertise,
                        c.graph_position_estimate  = row.graph_position_estimate,
                        c.is_temporary             = false,
                        c.extracted_at             = datetime()
                    """,
                    {"rows": rows},
                )
        finally:
            driver.close()

        return [row["id"] for row in rows]

    # ── Wire up ────────────────────────────────────────────────────────────────
    raw = validate_input()
    static = extract_skills_static(raw)
    enriched = extract_skills_nlp(static)
    write_candidate_node(enriched)


stas_candidate_profile_extract_dag = stas_candidate_profile_extract()
