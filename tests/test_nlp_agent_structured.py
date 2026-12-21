"""ADR-013 — structured outputs, refusal handling, prompt caching and batch extraction.

Everything runs against mocks: no Anthropic API key or network access is needed.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import anthropic
import httpx
import pytest
from fastapi.testclient import TestClient

from apps.api.core.config import settings
from apps.api.models.graph_models import CandidateProfile
from apps.api.services import nlp_agent
from apps.api.services.nlp_agent import (
    OUTPUT_SCHEMA,
    SKILL_VOCABULARY_BLOCK,
    BatchItem,
    ExtractionError,
    ExtractionOutput,
    ExtractionRefusedError,
    _make_cache_key,
    _parse_message,
    _request_params,
    extract_candidate_profiles_batch,
)

_VALID: dict[str, Any] = {
    "skills": [
        {"skill": "python", "proficiency": "expert", "evidence": "Primary language."},
    ],
    "collaboration_vector": {
        "async_preference": 0.8,
        "pr_review_depth": 0.6,
        "documentation_habit": 0.9,
        "pairing_affinity": 0.2,
        "mentoring_tendency": 0.7,
    },
    "domain_expertise": ["backend"],
    "graph_position_estimate": "knowledge hub",
    "extraction_summary": "Backend engineer with strong documentation habits.",
}


def _text(text: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=text)


def _message(
    content: list[Any], stop_reason: str = "end_turn", stop_details: Any = None
) -> SimpleNamespace:
    usage = SimpleNamespace(
        input_tokens=100,
        cache_read_input_tokens=900,
        cache_creation_input_tokens=0,
        output_tokens=300,
    )
    return SimpleNamespace(
        content=content, stop_reason=stop_reason, stop_details=stop_details, usage=usage
    )


# ── Response parsing ──────────────────────────────────────────────────────────


class TestParseMessage:
    def test_valid_json_is_parsed(self) -> None:
        out = _parse_message(_message([_text(json.dumps(_VALID))]))
        assert isinstance(out, ExtractionOutput)
        assert out.skills[0].skill == "python"

    def test_thinking_blocks_are_skipped(self) -> None:
        thinking = SimpleNamespace(type="thinking", thinking="")
        out = _parse_message(_message([thinking, _text(json.dumps(_VALID))]))
        assert out.graph_position_estimate == "knowledge hub"

    def test_refusal_raises_with_category(self) -> None:
        details = SimpleNamespace(category="cyber", explanation=None)
        with pytest.raises(ExtractionRefusedError) as info:
            _parse_message(_message([], stop_reason="refusal", stop_details=details))
        assert info.value.category == "cyber"

    def test_refusal_without_details(self) -> None:
        """stop_details may be null on a refusal: branch on stop_reason only."""
        with pytest.raises(ExtractionRefusedError) as info:
            _parse_message(_message([_text('{"partial":')], stop_reason="refusal"))
        assert info.value.category is None

    def test_truncated_answer_raises(self) -> None:
        with pytest.raises(ExtractionError, match="cut off"):
            _parse_message(_message([_text('{"skills": [')], stop_reason="max_tokens"))

    def test_empty_answer_raises(self) -> None:
        with pytest.raises(ExtractionError, match="no profile"):
            _parse_message(_message([]))

    def test_malformed_json_raises(self) -> None:
        with pytest.raises(ExtractionError, match="failed validation"):
            _parse_message(_message([_text("not json")]))

    @pytest.mark.parametrize(
        "patch",
        [
            {"domain_expertise": []},
            {"domain_expertise": ["a", "b", "c", "d", "e", "f"]},
            {"graph_position_estimate": "lone wolf"},
            {"collaboration_vector": {**_VALID["collaboration_vector"], "pairing_affinity": 1.5}},
            {"unexpected": True},
        ],
    )
    def test_bounds_the_schema_cannot_express_are_enforced(self, patch: dict) -> None:
        with pytest.raises(ExtractionError):
            _parse_message(_message([_text(json.dumps({**_VALID, **patch}))]))


# ── Request shape ─────────────────────────────────────────────────────────────


def _walk(node: Any) -> list[dict]:
    found: list[dict] = []
    if isinstance(node, dict):
        found.append(node)
        for value in node.values():
            found.extend(_walk(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_walk(value))
    return found


class TestRequestParams:
    def test_model_and_effort_come_from_settings(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(settings, "nlp_model_id", "claude-test-model")
        monkeypatch.setattr(settings, "nlp_effort", "low")
        params = _request_params("hello")
        assert params["model"] == "claude-test-model"
        assert params["output_config"]["effort"] == "low"

    def test_structured_output_and_no_forced_tool(self) -> None:
        params = _request_params("hello")
        assert params["output_config"]["format"] == {
            "type": "json_schema",
            "schema": OUTPUT_SCHEMA,
        }
        assert "tools" not in params
        assert "tool_choice" not in params

    def test_system_prefix_is_cached_and_stable(self) -> None:
        a, b = _request_params("first"), _request_params("second")
        assert a["system"] == b["system"]
        assert a["system"][-1]["cache_control"] == {"type": "ephemeral"}
        assert a["system"][-1]["text"] == SKILL_VOCABULARY_BLOCK
        assert "python" in SKILL_VOCABULARY_BLOCK

    def test_candidate_content_is_after_the_cached_prefix(self) -> None:
        params = _request_params("GitHub Repository: x")
        assert params["messages"] == [{"role": "user", "content": "GitHub Repository: x"}]
        assert all("GitHub Repository" not in block["text"] for block in params["system"])

    def test_schema_uses_only_supported_keywords(self) -> None:
        unsupported = {"minimum", "maximum", "minItems", "maxItems", "minLength", "maxLength"}
        for node in _walk(OUTPUT_SCHEMA):
            assert not unsupported & node.keys()
            if node.get("type") == "object":
                assert node.get("additionalProperties") is False

    def test_schema_matches_output_model_fields(self) -> None:
        assert set(OUTPUT_SCHEMA["properties"]) == set(ExtractionOutput.model_fields)


class TestCacheKey:
    def test_key_changes_with_model(self, monkeypatch: pytest.MonkeyPatch) -> None:
        before = _make_cache_key("https://github.com/a/b", "h")
        monkeypatch.setattr(settings, "nlp_model_id", "claude-other-model")
        assert _make_cache_key("https://github.com/a/b", "h") != before


# ── Interactive call ──────────────────────────────────────────────────────────


def _fake_client(response: Any) -> MagicMock:
    client = MagicMock()
    client.messages.create = AsyncMock(return_value=response)
    client.beta.messages.create = AsyncMock(return_value=response)
    return client


@pytest.mark.asyncio
class TestCallClaude:
    async def test_fallbacks_opt_in(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = _fake_client(_message([_text(json.dumps(_VALID))]))
        monkeypatch.setattr(nlp_agent, "_client", lambda: client)
        monkeypatch.setattr(settings, "nlp_fallbacks", True)

        out = await nlp_agent._call_claude("content")

        assert out.extraction_summary
        kwargs = client.beta.messages.create.call_args.kwargs
        assert kwargs["betas"] == ["server-side-fallback-2026-07-01"]
        assert kwargs["extra_body"] == {"fallbacks": "default"}
        client.messages.create.assert_not_called()

    async def test_fallbacks_off_uses_plain_endpoint(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = _fake_client(_message([_text(json.dumps(_VALID))]))
        monkeypatch.setattr(nlp_agent, "_client", lambda: client)
        monkeypatch.setattr(settings, "nlp_fallbacks", False)

        await nlp_agent._call_claude("content")

        kwargs = client.messages.create.call_args.kwargs
        assert "betas" not in kwargs and "extra_body" not in kwargs
        client.beta.messages.create.assert_not_called()

    async def test_refusal_propagates(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = _fake_client(_message([], stop_reason="refusal"))
        monkeypatch.setattr(nlp_agent, "_client", lambda: client)
        with pytest.raises(ExtractionRefusedError):
            await nlp_agent._call_claude("content")


# ── Batch extraction ──────────────────────────────────────────────────────────


class _AsyncIter:
    def __init__(self, items: list[Any]) -> None:
        self._items = iter(items)

    def __aiter__(self) -> _AsyncIter:
        return self

    async def __anext__(self) -> Any:
        try:
            return next(self._items)
        except StopIteration:
            raise StopAsyncIteration from None


def _entry(custom_id: str, result: Any) -> SimpleNamespace:
    return SimpleNamespace(custom_id=custom_id, result=result)


@pytest.fixture
def batch_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    cache: dict[str, CandidateProfile] = {}
    writes: list[str] = []

    async def _load(key: str) -> CandidateProfile | None:
        return cache.get(key)

    async def _store(key: str, profile: CandidateProfile) -> None:
        writes.append(key)

    async def _fetch(url: str) -> str:
        if url.endswith("/bad"):
            raise ValueError("Cannot parse owner/repo")
        return f"README of {url}"

    monkeypatch.setattr(nlp_agent, "_load_cached_profile", _load)
    monkeypatch.setattr(nlp_agent, "_cache_profile", _store)
    monkeypatch.setattr(nlp_agent, "_fetch_github_context", _fetch)

    client = MagicMock()
    client.messages.batches.create = AsyncMock(
        return_value=SimpleNamespace(id="msgbatch_1", processing_status="in_progress")
    )
    client.messages.batches.retrieve = AsyncMock(
        return_value=SimpleNamespace(id="msgbatch_1", processing_status="ended")
    )
    client.messages.batches.cancel = AsyncMock()
    monkeypatch.setattr(nlp_agent, "_client", lambda: client)
    return {"client": client, "cache": cache, "writes": writes}


@pytest.mark.asyncio
class TestBatchExtraction:
    async def test_mixed_results(self, batch_env: dict[str, Any]) -> None:
        client = batch_env["client"]
        ok = SimpleNamespace(type="succeeded", message=_message([_text(json.dumps(_VALID))]))
        refused = SimpleNamespace(
            type="succeeded", message=_message([], stop_reason="refusal")
        )
        errored = SimpleNamespace(
            type="errored",
            error=SimpleNamespace(error=SimpleNamespace(type="overloaded_error")),
        )
        client.messages.batches.results = AsyncMock(
            return_value=_AsyncIter(
                [_entry("c0", ok), _entry("c1", refused), _entry("c2", errored)]
            )
        )
        items = [
            BatchItem("cand_a", "https://github.com/o/a"),
            BatchItem("cand_b", "https://github.com/o/b"),
            BatchItem("cand_c", "https://github.com/o/c"),
            BatchItem("cand_d", "https://github.com/bad"),
        ]

        results = await extract_candidate_profiles_batch(items, poll_seconds=0)

        assert isinstance(results["cand_a"], CandidateProfile)
        assert results["cand_a"].candidate_id == "cand_a"
        assert isinstance(results["cand_b"], ExtractionRefusedError)
        assert isinstance(results["cand_c"], ExtractionError)
        assert "overloaded_error" in results["cand_c"].reason
        assert isinstance(results["cand_d"], ExtractionError)
        assert len(batch_env["writes"]) == 1  # only the success is cached

    async def test_batch_requests_carry_no_fallbacks(self, batch_env: dict[str, Any]) -> None:
        client = batch_env["client"]
        client.messages.batches.results = AsyncMock(return_value=_AsyncIter([]))

        results = await extract_candidate_profiles_batch(
            [BatchItem("cand_a", "https://github.com/o/a")], poll_seconds=0
        )

        requests = client.messages.batches.create.call_args.kwargs["requests"]
        assert [r["custom_id"] for r in requests] == ["c0"]
        params = requests[0]["params"]
        assert "fallbacks" not in params and "betas" not in params
        assert params["output_config"]["format"]["type"] == "json_schema"
        assert isinstance(results["cand_a"], ExtractionError)  # missing from results

    async def test_cached_profiles_skip_the_batch(self, batch_env: dict[str, Any]) -> None:
        out = ExtractionOutput.model_validate(_VALID)
        profile = nlp_agent._build_profile(
            out, candidate_id="old", github_url="https://github.com/o/a", transcript_hash=None
        )
        no_transcript = nlp_agent.hashlib.sha256(b"").hexdigest()[:16]
        batch_env["cache"][_make_cache_key("https://github.com/o/a", no_transcript)] = profile

        results = await extract_candidate_profiles_batch(
            [BatchItem("cand_a", "https://github.com/o/a")], poll_seconds=0
        )

        assert results["cand_a"].candidate_id == "cand_a"
        batch_env["client"].messages.batches.create.assert_not_called()

    async def test_timeout_cancels_the_batch(self, batch_env: dict[str, Any]) -> None:
        client = batch_env["client"]
        client.messages.batches.retrieve = AsyncMock(
            return_value=SimpleNamespace(id="msgbatch_1", processing_status="in_progress")
        )
        with pytest.raises(TimeoutError):
            await extract_candidate_profiles_batch(
                [BatchItem("cand_a", "https://github.com/o/a")],
                poll_seconds=0,
                timeout_seconds=0,
            )
        client.messages.batches.cancel.assert_awaited_once_with("msgbatch_1")


# ── Router: failures map to 4xx/5xx with a reason, never a bare 500 ───────────


def _api_error(cls: type[anthropic.APIStatusError], code: int) -> anthropic.APIStatusError:
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("err", response=httpx.Response(code, request=request), body=None)


@pytest.mark.parametrize(
    ("raised", "expected_status"),
    [
        (ExtractionRefusedError("declined", category="cyber"), 422),
        (ExtractionError("cut off"), 422),
        (ValueError("Cannot parse owner/repo"), 422),
        (_api_error(anthropic.NotFoundError, 404), 503),
        (_api_error(anthropic.RateLimitError, 429), 429),
        (_api_error(anthropic.InternalServerError, 500), 502),
    ],
)
def test_extract_endpoint_error_mapping(
    monkeypatch: pytest.MonkeyPatch, raised: Exception, expected_status: int
) -> None:
    from apps.api.core.rate_limit import limiter
    from apps.api.main import app
    from apps.api.routers import candidates

    monkeypatch.setattr(candidates, "extract_candidate_profile", AsyncMock(side_effect=raised))
    monkeypatch.setattr(limiter, "enabled", False)  # rate limits not under test; no Redis
    client = TestClient(app)

    resp = client.post("/candidates/extract", json={"github_url": "https://github.com/o/a"})

    assert resp.status_code == expected_status
    if expected_status == 422:
        detail = resp.json()["detail"]
        assert detail["reason"]
        if isinstance(raised, ExtractionRefusedError):
            assert detail["category"] == "cyber"
