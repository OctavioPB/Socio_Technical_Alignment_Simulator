"""Run manifests and content-addressed result ids (ADR-014)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from apps.api.models.graph_models import CandidateInsert
from simulation import manifest as mf
from simulation.edge_model import EdgeModelConfig
from simulation.monte_carlo import ENGINE_VERSION, SimulationEngine
from simulation.tests.test_monte_carlo import _make_snapshot

NOW = datetime(2026, 12, 14, tzinfo=UTC)


def _cand(cid: str = "c1", skills: tuple[str, ...] = ("python", "kafka")) -> CandidateInsert:
    return CandidateInsert(id=cid, name=cid, skills=list(skills), team_id="platform")


def _manifest(engine: SimulationEngine | None = None, **kw):  # noqa: ANN202
    engine = engine or SimulationEngine()
    args = {
        "engine": engine,
        "engine_version": ENGINE_VERSION,
        "snapshot": _make_snapshot(),
        "candidate": _cand(),
        "seed": 7,
        "n_iterations": 200,
        "now": NOW,
    }
    args.update(kw)
    return mf.build_manifest(**args)


class TestDigests:
    def test_snapshot_digest_ignores_the_random_id(self) -> None:
        a = _make_snapshot()
        b = a.model_copy(update={"snapshot_id": "x"})
        assert mf.snapshot_digest(a) == mf.snapshot_digest(b)

    def test_snapshot_digest_sees_the_capture_time(self) -> None:
        """Tenure features are measured from captured_at, so it is an input."""
        a = _make_snapshot()
        b = a.model_copy(update={"captured_at": NOW})
        assert mf.snapshot_digest(a) != mf.snapshot_digest(b)

    def test_snapshot_digest_sees_an_edge_weight(self) -> None:
        a = _make_snapshot()
        edges = list(a.edges)
        edges[0] = edges[0].model_copy(update={"weight": edges[0].weight + 1})
        assert mf.snapshot_digest(a) != mf.snapshot_digest(a.model_copy(update={"edges": edges}))

    def test_canonical_json_is_key_order_free(self) -> None:
        assert mf.sha256_json({"a": 1, "b": [1, 2]}) == mf.sha256_json({"b": [1, 2], "a": 1})


class TestCacheKey:
    def test_same_inputs_same_key_and_id(self) -> None:
        a, b = _manifest(), _manifest(requested_by="user_x", now=datetime(2030, 1, 1, tzinfo=UTC))
        assert a.inputs_sha256 == b.inputs_sha256
        assert a.run_id == b.run_id
        assert mf.verify(a) and mf.verify(b)

    @pytest.mark.parametrize(
        "change",
        [
            {"seed": 8},
            {"n_iterations": 201},
            {"mcse_tolerance": 0.01},
            {"engine_version": "9.9.9"},
            {"candidate": _cand(skills=("go",))},
            {"engine": SimulationEngine(edge_model=EdgeModelConfig(kind="auto"))},
            {"kind": "compare", "co_candidates": [_cand("c2")]},
        ],
    )
    def test_every_input_is_keyed(self, change: dict) -> None:
        assert _manifest(**change).inputs_sha256 != _manifest().inputs_sha256

    def test_code_version_is_keyed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        base = _manifest()
        monkeypatch.setenv("GIT_SHA", "abc123")
        other = _manifest()
        assert other.code_version == "abc123"
        assert other.inputs_sha256 != base.inputs_sha256

    def test_tampered_manifest_fails_verification(self) -> None:
        m = _manifest()
        assert not mf.verify(m.model_copy(update={"seed": m.seed + 1}))

    def test_records_model_versions(self) -> None:
        versions = _manifest().model_versions
        assert versions["edge_model"]["kind"] == "skill_overlap"
        assert "coefficients" in versions["multiplex"]
        assert versions["distance_alpha"] == pytest.approx(0.5)
