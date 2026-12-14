"""Run manifests and content-addressed cache keys (ADR-014).

A manifest records what produced a simulation result: the exact inputs (by hash),
the engine and code versions, the model parameters, and who asked.  Its
``inputs_sha256`` is the cache key: a cached result is reused only when every input
that determines it matches, so a result from an older engine, another edge model or
a changed graph is never served as current.

Hashes are SHA-256 over canonical JSON (sorted keys, no whitespace).  The snapshot is
hashed in the order it was given: the engine draws random numbers in node and edge
order, so the same graph listed in another order is, for reproducibility, another
input.  Only ``snapshot_id`` is left out: it is a fresh UUID on every read.  The
capture time stays in, because tenure features are measured from it;
``GraphService.get_team_graph`` takes it at minute resolution, so repeated reads of
an unchanged graph within a minute hash the same.

Pure: no I/O apart from reading the ``GIT_SHA`` environment variable.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from apps.api.models.graph_models import CandidateInsert, GraphSnapshot
from simulation.metrics import DEFAULT_ALPHA
from simulation.models import RunManifest

# Manifest fields that determine the result; their hash is the cache key.  The rest
# (run_id, created_at, requested_by, n_iterations_used, executor, snapshot_id) describe
# the request or its outcome.  nlp_model_id and prompt_sha256 are recorded but not
# keyed: the candidate profile they produced is hashed itself.
INPUT_FIELDS: tuple[str, ...] = (
    "kind",
    "team_id",
    "edge_list_sha256",
    "candidate_profile_sha256",
    "co_candidates_sha256",
    "seed",
    "n_iterations_requested",
    "mcse_tolerance",
    "engine_version",
    "code_version",
    "model_versions",
)

_SNAPSHOT_VOLATILE = {"snapshot_id"}


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def sha256_json(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def snapshot_digest(snapshot: GraphSnapshot) -> str:
    """Hash of everything in the snapshot the engine reads (all but its random id)."""
    return sha256_json(snapshot.model_dump(mode="json", exclude=_SNAPSHOT_VOLATILE))


def candidate_digest(candidate: CandidateInsert) -> str:
    return sha256_json(candidate.model_dump(mode="json"))


def code_version() -> str:
    """Git SHA of the build, from ``GIT_SHA`` (set by the image build); else "unknown"."""
    return os.environ.get("GIT_SHA", "").strip() or "unknown"


def model_versions(engine: Any) -> dict[str, Any]:
    """The engine's model parameters: edge model, multiplex layers and decay, alpha."""
    return {
        "edge_model": dict(engine.edge_model.as_dict()),
        "multiplex": dict(engine.multiplex.as_dict()),
        "distance_alpha": DEFAULT_ALPHA,
    }


def inputs_digest(fields: dict[str, Any]) -> str:
    return sha256_json({k: fields.get(k) for k in INPUT_FIELDS})


def build_manifest(
    *,
    engine: Any,
    engine_version: str,
    snapshot: GraphSnapshot,
    candidate: CandidateInsert,
    seed: int,
    n_iterations: int,
    mcse_tolerance: float | None = None,
    kind: Literal["run", "compare"] = "run",
    co_candidates: list[CandidateInsert] | None = None,
    nlp_model_id: str | None = None,
    prompt_sha256: str | None = None,
    executor: Literal["inline", "queue"] = "inline",
    requested_by: str | None = None,
    edge_list_sha256: str | None = None,
    now: datetime | None = None,
) -> RunManifest:
    """The manifest of one candidate's run; ``run_id`` is derived from the input hash.

    For a comparison, each candidate gets the manifest of a stand-alone run: under
    common random numbers its marginal equals that run (ADR-007), so they share a key.
    ``co_candidates`` is recorded only for the comparison's own manifest (kind="compare").
    """
    fields: dict[str, Any] = {
        "kind": kind,
        "team_id": snapshot.team_id,
        "edge_list_sha256": edge_list_sha256 or snapshot_digest(snapshot),
        "candidate_profile_sha256": candidate_digest(candidate),
        "co_candidates_sha256": [candidate_digest(c) for c in co_candidates or []],
        "seed": seed,
        "n_iterations_requested": n_iterations,
        "mcse_tolerance": mcse_tolerance,
        "engine_version": engine_version,
        "code_version": code_version(),
        "model_versions": model_versions(engine),
    }
    digest = inputs_digest(fields)
    return RunManifest(
        run_id=run_id_for(digest),
        inputs_sha256=digest,
        snapshot_id=snapshot.snapshot_id,
        nlp_model_id=nlp_model_id,
        prompt_sha256=prompt_sha256,
        executor=executor,
        created_at=(now or datetime.now(UTC)).isoformat(),
        requested_by=requested_by,
        **fields,
    )


def run_id_for(inputs_sha256: str) -> str:
    """A UUID-shaped id derived from the input hash: same inputs, same result id."""
    return str(uuid.UUID(inputs_sha256[:32]))


def verify(manifest: RunManifest) -> bool:
    """True when the manifest's ``inputs_sha256`` matches its recorded inputs."""
    return inputs_digest(manifest.model_dump(mode="json")) == manifest.inputs_sha256
