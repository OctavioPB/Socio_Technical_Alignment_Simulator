"""NLP Agent — candidate profile extraction via the Claude API (ADR-013).

Public entry points:
    await extract_candidate_profile(github_url, candidate_id, transcript) -> CandidateProfile
    await extract_candidate_profiles_batch(items) -> dict[candidate_id, profile | error]

Design:
  - Model: ``settings.nlp_model_id`` (``NLP_MODEL_ID``). Pinning policy in ADR-013:
    change it only together with CLAUDE.md; a weekly liveness job checks it still answers.
  - Structured outputs (``output_config.format`` with a JSON schema), validated
    client-side with Pydantic. No forced ``tool_choice``: current models reject it.
  - A refusal (``stop_reason == "refusal"``), a truncated answer or an answer that fails
    validation raises ``ExtractionError``; the router turns it into HTTP 422.
  - Interactive calls opt into server-side refusal fallbacks (``NLP_FALLBACKS``);
    the Batches API does not accept them.
  - Prompt caching: the system prompt and the skill vocabulary form a stable,
    cached prefix; the per-candidate content comes after it.
  - Concurrency: asyncio.Semaphore(5) — max 5 parallel Claude API calls
  - Cache: Redis 24 h TTL per (model, github_url, transcript_hash)
  - GitHub content: README + repo metadata + top-5 files by size (httpx async)
  - Zero PII in logs — never log candidate_id, github_url, or transcript content
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import anthropic
import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from apps.api.core.config import settings
from apps.api.models.graph_models import (
    CandidateProfile,
    CollaborationVector,
    SkillWithProficiency,
)

logger = logging.getLogger(__name__)


class _NoopHistogram:
    """Stand-in for the Prometheus histogram where FastAPI isn't installed (Airflow)."""

    def labels(self, **_: str) -> _NoopHistogram:
        return self

    def observe(self, _: float) -> None:
        return None

    def time(self) -> contextlib.nullcontext[None]:
        return contextlib.nullcontext()


try:
    from apps.api.core.metrics import NLP_LATENCY
except ImportError:  # Airflow workers run the batch path without the API's web stack
    NLP_LATENCY = _NoopHistogram()  # type: ignore[assignment]

# ── Constants ─────────────────────────────────────────────────────────────────

# Thinking counts towards max_tokens on current models, so leave room for it.
_MAX_TOKENS = 16_000
_CACHE_TTL = 86_400  # 24 hours in seconds
_README_CHAR_LIMIT = 3_000
_FILE_CHAR_LIMIT = 1_000
_TOP_FILES = 5
_TRANSCRIPT_CHAR_LIMIT = 4_000
_FALLBACK_BETA = "server-side-fallback-2026-07-01"

_SEMAPHORE = asyncio.Semaphore(5)


# ── Errors ────────────────────────────────────────────────────────────────────


class ExtractionError(Exception):
    """The model answered, but not with a usable profile (maps to HTTP 422)."""

    def __init__(self, reason: str, *, category: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.category = category


class ExtractionRefusedError(ExtractionError):
    """The model (or a safety classifier) declined the request."""


# ── Skill taxonomy ────────────────────────────────────────────────────────────

_TAXONOMY_PATH = Path(__file__).parent.parent / "data" / "skill_taxonomy.json"


def _load_flat_skill_set() -> frozenset[str]:
    """Flatten the taxonomy JSON into a set of known skill names."""
    with _TAXONOMY_PATH.open() as f:
        taxonomy: dict = json.load(f)
    skills: set[str] = set()
    for domain in taxonomy.values():
        for subdomain_skills in domain.values():
            skills.update(subdomain_skills)
    return frozenset(skills)


_KNOWN_SKILLS: frozenset[str] = _load_flat_skill_set()

# ── System prompt ─────────────────────────────────────────────────────────────

CANDIDATE_EXTRACTION_PROMPT = """\
You are an expert engineering recruiter and graph analyst for the \
Socio-Technical Alignment Simulator (STAS).

Your task: analyse a candidate's GitHub repository (and optional interview \
transcript) and return a structured engineering profile as JSON matching the \
response schema. This profile predicts how the candidate will integrate into \
an existing team knowledge graph.

EXTRACTION GUIDELINES

Skills
- List concrete technical skills only. Infer from: repo languages, file \
imports, README badges, dependency files (requirements.txt, go.mod, \
package.json, Cargo.toml).
- Proficiency levels: beginner (toy/tutorial), intermediate (working \
feature code), advanced (production code, tests, CI), expert (library \
author, significant OSS contribution, novel architecture).
- Normalise skill names to lowercase. Use the canonical name \
(e.g. "python" not "Python 3", "nextjs" not "Next.js"). When a skill is in \
the canonical vocabulary below, use exactly that spelling.
- Include only skills with clear evidence. Do not guess.

Collaboration vector (each dimension: a number from 0 to 1)
- async_preference: 1 = rich commit messages, detailed PR descriptions, \
written ADRs; 0 = terse messages, assumes verbal context.
- pr_review_depth: 1 = long multi-round review comments with suggestions; \
0 = LGTM-only patterns.
- documentation_habit: 1 = README, inline docs, wiki pages; 0 = bare repo.
- pairing_affinity: 1 = co-authored commits, mob session notes; \
0 = all commits solo.
- mentoring_tendency: 1 = detailed junior feedback, tutorial repos, \
conference talk repos; 0 = pure individual contributor.

Domain expertise
High-level engineering domains, e.g. "distributed systems", \
"frontend performance", "ML pipelines", "graph databases". \
Minimum 1, maximum 5.

Graph position estimate
Choose exactly one of: knowledge hub | cross-team connector | \
domain specialist | emerging contributor | generalist

Base the profile on engineering evidence only. Ignore names, gender, age, \
nationality and any other personal attribute of the candidate.\
"""

# Second cached system block: the canonical vocabulary (stable order → stable prefix).
SKILL_VOCABULARY_BLOCK = "Canonical skill vocabulary:\n" + ", ".join(sorted(_KNOWN_SKILLS))

# ── Output schema ─────────────────────────────────────────────────────────────

GraphPositionLiteral = Literal[
    "knowledge hub",
    "cross-team connector",
    "domain specialist",
    "emerging contributor",
    "generalist",
]


class _ExtractedSkill(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill: str
    proficiency: Literal["beginner", "intermediate", "advanced", "expert"]
    evidence: str


class _ExtractedCollaboration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    async_preference: Annotated[float, Field(ge=0.0, le=1.0)]
    pr_review_depth: Annotated[float, Field(ge=0.0, le=1.0)]
    documentation_habit: Annotated[float, Field(ge=0.0, le=1.0)]
    pairing_affinity: Annotated[float, Field(ge=0.0, le=1.0)]
    mentoring_tendency: Annotated[float, Field(ge=0.0, le=1.0)]


class ExtractionOutput(BaseModel):
    """What the model must return. Bounds the API schema can't express are checked here."""

    model_config = ConfigDict(extra="forbid")

    skills: list[_ExtractedSkill]
    collaboration_vector: _ExtractedCollaboration
    domain_expertise: Annotated[list[str], Field(min_length=1, max_length=5)]
    graph_position_estimate: GraphPositionLiteral
    extraction_summary: str


_COLLAB_DIMS = (
    "async_preference",
    "pr_review_depth",
    "documentation_habit",
    "pairing_affinity",
    "mentoring_tendency",
)

# Sent as output_config.format. Structured outputs reject numeric bounds and array
# length constraints, so those live in ExtractionOutput and in the prompt.
OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "skills": {
            "type": "array",
            "description": "Technical skills with proficiency and evidence.",
            "items": {
                "type": "object",
                "properties": {
                    "skill": {
                        "type": "string",
                        "description": "Lowercase canonical skill name, e.g. 'python'.",
                    },
                    "proficiency": {
                        "type": "string",
                        "enum": ["beginner", "intermediate", "advanced", "expert"],
                    },
                    "evidence": {
                        "type": "string",
                        "description": "One sentence of evidence from the repo or transcript.",
                    },
                },
                "required": ["skill", "proficiency", "evidence"],
                "additionalProperties": False,
            },
        },
        "collaboration_vector": {
            "type": "object",
            "description": "5-dimension collaboration style vector; each value in [0, 1].",
            "properties": {dim: {"type": "number"} for dim in _COLLAB_DIMS},
            "required": list(_COLLAB_DIMS),
            "additionalProperties": False,
        },
        "domain_expertise": {
            "type": "array",
            "description": "1 to 5 high-level engineering domains.",
            "items": {"type": "string"},
        },
        "graph_position_estimate": {
            "type": "string",
            "enum": [
                "knowledge hub",
                "cross-team connector",
                "domain specialist",
                "emerging contributor",
                "generalist",
            ],
            "description": "Predicted topology role in the team knowledge graph.",
        },
        "extraction_summary": {
            "type": "string",
            "description": "2–3 sentence engineering profile summary.",
        },
    },
    "required": [
        "skills",
        "collaboration_vector",
        "domain_expertise",
        "graph_position_estimate",
        "extraction_summary",
    ],
    "additionalProperties": False,
}


# ── GitHub content fetcher ────────────────────────────────────────────────────

_GH_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}


async def _fetch_github_context(github_url: str) -> str:
    """Fetch README, repo metadata and top-N files; return as a formatted string."""
    parts = github_url.rstrip("/").split("/")
    if len(parts) < 5:
        raise ValueError(f"Cannot parse owner/repo from URL: {github_url!r}")
    owner, repo = parts[-2], parts[-1]
    base = f"https://api.github.com/repos/{owner}/{repo}"

    sections: list[str] = []

    async with httpx.AsyncClient(timeout=15.0) as client:
        # ── Repo metadata ─────────────────────────────────────────────────────
        try:
            resp = await client.get(base, headers=_GH_HEADERS)
            if resp.is_success:
                meta = resp.json()
                sections.append(
                    f"Repository: {owner}/{repo}\n"
                    f"Description: {meta.get('description') or 'N/A'}\n"
                    f"Primary language: {meta.get('language') or 'N/A'}\n"
                    f"Stars: {meta.get('stargazers_count', 0)}\n"
                    f"Open issues: {meta.get('open_issues_count', 0)}"
                )
                if meta.get("topics"):
                    sections.append(f"Topics: {', '.join(meta['topics'])}")
        except httpx.RequestError:
            sections.append(f"Repository: {owner}/{repo} (metadata unavailable)")

        # ── Languages ─────────────────────────────────────────────────────────
        try:
            resp = await client.get(f"{base}/languages", headers=_GH_HEADERS)
            if resp.is_success:
                langs = list(resp.json().keys())
                sections.append(f"Languages: {', '.join(langs)}")
        except httpx.RequestError:
            pass

        # ── README ────────────────────────────────────────────────────────────
        try:
            resp = await client.get(
                f"{base}/readme",
                headers={**_GH_HEADERS, "Accept": "application/vnd.github.raw+json"},
            )
            if resp.is_success:
                readme = resp.text[:_README_CHAR_LIMIT]
                sections.append(f"README (first {_README_CHAR_LIMIT} chars):\n{readme}")
        except httpx.RequestError:
            pass

        # ── Top N files by size ───────────────────────────────────────────────
        try:
            resp = await client.get(
                f"{base}/git/trees/HEAD?recursive=1", headers=_GH_HEADERS
            )
            if resp.is_success:
                tree = resp.json().get("tree", [])
                blobs = [
                    entry
                    for entry in tree
                    if entry.get("type") == "blob"
                    and not entry["path"].startswith(".")
                    and not entry["path"].endswith(
                        (".png", ".jpg", ".gif", ".svg", ".ico", ".lock", ".sum")
                    )
                ]
                blobs.sort(key=lambda e: e.get("size", 0), reverse=True)

                file_sections: list[str] = []
                for entry in blobs[:_TOP_FILES]:
                    try:
                        file_resp = await client.get(
                            f"{base}/contents/{entry['path']}",
                            headers={
                                **_GH_HEADERS,
                                "Accept": "application/vnd.github.raw+json",
                            },
                        )
                        if file_resp.is_success:
                            content = file_resp.text[:_FILE_CHAR_LIMIT]
                            file_sections.append(
                                f"--- {entry['path']} ---\n{content}"
                            )
                    except httpx.RequestError:
                        pass

                if file_sections:
                    sections.append("Top source files:\n" + "\n\n".join(file_sections))
        except httpx.RequestError:
            pass

    return "\n\n".join(sections) if sections else f"Repository: {github_url} (content unavailable)"


# ── Redis cache helpers ───────────────────────────────────────────────────────

async def _get_redis():  # type: ignore[return]
    try:
        import redis.asyncio as aioredis  # type: ignore[import]

        client = aioredis.from_url(settings.redis_url, decode_responses=True)
        await client.ping()
        return client
    except Exception:
        logger.warning("Redis unavailable — NLP extraction results will not be cached.")
        return None


async def _load_cached_profile(cache_key: str) -> CandidateProfile | None:
    client = await _get_redis()
    if client is None:
        return None
    try:
        raw = await client.get(cache_key)
        if raw is None:
            return None
        return CandidateProfile.model_validate(json.loads(raw))
    except Exception as exc:
        logger.warning("NLP cache read failed: %s", exc)
        return None
    finally:
        await client.aclose()


async def _cache_profile(cache_key: str, profile: CandidateProfile) -> None:
    client = await _get_redis()
    if client is None:
        return
    try:
        await client.setex(cache_key, _CACHE_TTL, profile.model_dump_json())
    except Exception as exc:
        logger.warning("NLP cache write failed: %s", exc)
    finally:
        await client.aclose()


def _make_cache_key(github_url: str, transcript_hash: str) -> str:
    """Key per (model, URL, transcript): changing NLP_MODEL_ID re-extracts profiles."""
    url_hash = hashlib.sha256(github_url.encode()).hexdigest()[:16]
    model_hash = hashlib.sha256(settings.nlp_model_id.encode()).hexdigest()[:8]
    return f"stas:nlp:{model_hash}:{url_hash}:{transcript_hash}"


# ── Request building and response parsing ─────────────────────────────────────


def _system_blocks() -> list[dict[str, Any]]:
    """Stable system prefix; the breakpoint on the last block caches both blocks."""
    return [
        {"type": "text", "text": CANDIDATE_EXTRACTION_PROMPT},
        {
            "type": "text",
            "text": SKILL_VOCABULARY_BLOCK,
            "cache_control": {"type": "ephemeral"},
        },
    ]


def _request_params(user_content: str) -> dict[str, Any]:
    """Messages API parameters shared by the interactive call and the Batches API."""
    return {
        "model": settings.nlp_model_id,
        "max_tokens": _MAX_TOKENS,
        "system": _system_blocks(),
        "messages": [{"role": "user", "content": user_content}],
        "output_config": {
            "effort": settings.nlp_effort,
            "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA},
        },
    }


def _build_user_content(github_url: str, github_context: str, transcript: str | None) -> str:
    user_content = f"GitHub Repository: {github_url}\n\n{github_context}"
    if transcript:
        # Transcript capped — enough signal without blowing up cost
        user_content += f"\n\nInterview Transcript:\n{transcript[:_TRANSCRIPT_CHAR_LIMIT]}"
    return user_content


def _parse_message(message: Any) -> ExtractionOutput:
    """Turn a Messages API response into a validated ExtractionOutput.

    Branches on ``stop_reason`` before reading content: a refusal can arrive with
    empty or partial content, and a ``max_tokens`` stop leaves truncated JSON.
    """
    stop_reason = getattr(message, "stop_reason", None)
    if stop_reason == "refusal":
        details = getattr(message, "stop_details", None)
        category = getattr(details, "category", None)
        raise ExtractionRefusedError(
            "The model declined to extract a profile from this content.",
            category=category,
        )
    if stop_reason == "max_tokens":
        raise ExtractionError("The model's answer was cut off before the profile was complete.")

    text = "".join(
        block.text for block in getattr(message, "content", []) if block.type == "text"
    )
    if not text.strip():
        raise ExtractionError("The model returned no profile.")
    try:
        return ExtractionOutput.model_validate_json(text)
    except ValidationError as exc:
        raise ExtractionError(
            f"The model's profile failed validation ({exc.error_count()} error(s))."
        ) from exc


def _log_usage(message: Any) -> None:
    usage = getattr(message, "usage", None)
    if usage is None:
        return
    logger.info(
        "Claude usage: input=%s cache_read=%s cache_write=%s output=%s",
        getattr(usage, "input_tokens", None),
        getattr(usage, "cache_read_input_tokens", None),
        getattr(usage, "cache_creation_input_tokens", None),
        getattr(usage, "output_tokens", None),
    )


def _client() -> anthropic.AsyncAnthropic:
    return anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key or None)


def _build_profile(
    output: ExtractionOutput,
    *,
    candidate_id: str,
    github_url: str,
    transcript_hash: str | None,
) -> CandidateProfile:
    return CandidateProfile(
        candidate_id=candidate_id,
        github_url=github_url,
        skills=[SkillWithProficiency(**s.model_dump()) for s in output.skills],
        collaboration_vector=CollaborationVector(**output.collaboration_vector.model_dump()),
        domain_expertise=output.domain_expertise,
        graph_position_estimate=output.graph_position_estimate,
        extraction_summary=output.extraction_summary,
        extracted_at=datetime.utcnow(),
        transcript_hash=transcript_hash,
    )


# ── Interactive extraction ────────────────────────────────────────────────────


async def _call_claude(user_content: str) -> ExtractionOutput:
    """One synchronous Messages API call with structured output.

    With ``NLP_FALLBACKS`` on, a request declined by a safety classifier is retried
    server-side on the model Anthropic recommends for that category.
    """
    client = _client()
    params = _request_params(user_content)
    if settings.nlp_fallbacks:
        response = await client.beta.messages.create(
            **params,
            betas=[_FALLBACK_BETA],
            extra_body={"fallbacks": "default"},
        )
    else:
        response = await client.messages.create(**params)
    _log_usage(response)
    return _parse_message(response)


async def extract_candidate_profile(
    github_url: str,
    candidate_id: str,
    transcript: str | None = None,
) -> CandidateProfile:
    """Extract a CandidateProfile from a GitHub URL and optional transcript.

    Caches results in Redis for 24 h per (model, github_url, transcript_hash).
    Enforces max 5 concurrent Claude API calls via semaphore.

    Raises:
        ExtractionError: refusal, truncated or invalid answer (HTTP 422 upstream).
        ValueError: the GitHub URL can't be parsed.
        anthropic.APIError: transport or API failures.
    """
    transcript_hash = hashlib.sha256((transcript or "").encode()).hexdigest()[:16]
    cache_key = _make_cache_key(github_url, transcript_hash)

    # Fast path: cache hit before acquiring semaphore
    cached = await _load_cached_profile(cache_key)
    if cached is not None:
        logger.info("NLP cache hit")
        NLP_LATENCY.labels(cached="true").observe(0)
        return cached

    async with _SEMAPHORE:
        # Re-check after acquiring (another coroutine may have filled the cache)
        cached = await _load_cached_profile(cache_key)
        if cached is not None:
            NLP_LATENCY.labels(cached="true").observe(0)
            return cached

        github_context = await _fetch_github_context(github_url)
        user_content = _build_user_content(github_url, github_context, transcript)

        logger.info("Calling Claude NLP extraction (model=%s)", settings.nlp_model_id)
        with NLP_LATENCY.labels(cached="false").time():
            output = await _call_claude(user_content)

        profile = _build_profile(
            output,
            candidate_id=candidate_id,
            github_url=github_url,
            transcript_hash=transcript_hash if transcript else None,
        )

        await _cache_profile(cache_key, profile)
        logger.info("NLP extraction complete — %d skills extracted", len(profile.skills))
        return profile


def extract_candidate_profile_sync(
    github_url: str,
    candidate_id: str,
    transcript: str | None = None,
) -> CandidateProfile:
    """Synchronous wrapper (asyncio.run)."""
    return asyncio.run(
        extract_candidate_profile(
            github_url=github_url,
            candidate_id=candidate_id,
            transcript=transcript,
        )
    )


# ── Batch extraction (Airflow) ────────────────────────────────────────────────


@dataclass(frozen=True)
class BatchItem:
    candidate_id: str
    github_url: str
    transcript: str | None = None


BatchResult = CandidateProfile | ExtractionError


async def _fetch_context_or_error(item: BatchItem) -> str | ExtractionError:
    async with _SEMAPHORE:
        try:
            return await _fetch_github_context(item.github_url)
        except ValueError as exc:
            return ExtractionError(str(exc))


async def extract_candidate_profiles_batch(
    items: list[BatchItem],
    *,
    poll_seconds: float = 30.0,
    timeout_seconds: float = 24 * 3600,
) -> dict[str, BatchResult]:
    """Extract many profiles through the Message Batches API (≈50 % cheaper).

    Cached profiles are returned without a request. Every other item is sent in one
    batch with the same parameters as the interactive call, minus fallbacks (the
    Batches API rejects them). Returns ``{candidate_id: profile or ExtractionError}``;
    a per-item failure never fails the whole batch.

    Raises:
        TimeoutError: the batch did not end within ``timeout_seconds`` (it is cancelled).
        anthropic.APIError: the batch could not be created or polled.
    """
    results: dict[str, BatchResult] = {}
    pending: list[tuple[BatchItem, str]] = []  # (item, transcript_hash)

    for item in items:
        transcript_hash = hashlib.sha256((item.transcript or "").encode()).hexdigest()[:16]
        cached = await _load_cached_profile(_make_cache_key(item.github_url, transcript_hash))
        if cached is not None:
            results[item.candidate_id] = cached.model_copy(
                update={"candidate_id": item.candidate_id}
            )
        else:
            pending.append((item, transcript_hash))

    if not pending:
        return results

    contexts = await asyncio.gather(*(_fetch_context_or_error(item) for item, _ in pending))

    requests: list[dict[str, Any]] = []
    by_custom_id: dict[str, tuple[BatchItem, str]] = {}
    for idx, ((item, transcript_hash), context) in enumerate(zip(pending, contexts, strict=True)):
        if isinstance(context, ExtractionError):
            results[item.candidate_id] = context
            continue
        # custom_id must match ^[a-zA-Z0-9_-]{1,64}$ — use an index, not the candidate id
        custom_id = f"c{idx}"
        by_custom_id[custom_id] = (item, transcript_hash)
        requests.append(
            {
                "custom_id": custom_id,
                "params": _request_params(
                    _build_user_content(item.github_url, context, item.transcript)
                ),
            }
        )

    if not requests:
        return results

    client = _client()
    batch = await client.messages.batches.create(requests=requests)  # type: ignore[arg-type]
    logger.info("Submitted NLP batch %s with %d request(s)", batch.id, len(requests))

    deadline = time.monotonic() + timeout_seconds
    while batch.processing_status != "ended":
        if time.monotonic() > deadline:
            try:
                await client.messages.batches.cancel(batch.id)
            except anthropic.APIError:
                logger.warning("Could not cancel NLP batch %s", batch.id)
            raise TimeoutError(f"NLP batch {batch.id} did not finish in {timeout_seconds:.0f}s")
        await asyncio.sleep(poll_seconds)
        batch = await client.messages.batches.retrieve(batch.id)

    async for entry in await client.messages.batches.results(batch.id):
        pair = by_custom_id.pop(entry.custom_id, None)
        if pair is None:
            continue
        item, transcript_hash = pair
        result = entry.result
        if result.type == "succeeded":
            _log_usage(result.message)
            try:
                output = _parse_message(result.message)
            except ExtractionError as exc:
                results[item.candidate_id] = exc
                continue
            profile = _build_profile(
                output,
                candidate_id=item.candidate_id,
                github_url=item.github_url,
                transcript_hash=transcript_hash if item.transcript else None,
            )
            await _cache_profile(_make_cache_key(item.github_url, transcript_hash), profile)
            results[item.candidate_id] = profile
        elif result.type == "errored":
            error = getattr(getattr(result, "error", None), "error", None)
            results[item.candidate_id] = ExtractionError(
                f"Batch request errored: {getattr(error, 'type', 'unknown error')}."
            )
        else:  # canceled | expired
            results[item.candidate_id] = ExtractionError(f"Batch request {result.type}.")

    for item, _ in by_custom_id.values():
        results[item.candidate_id] = ExtractionError("Missing from the batch results.")

    logger.info(
        "NLP batch %s ended: %d succeeded, %d failed",
        batch.id,
        sum(isinstance(r, CandidateProfile) for r in results.values()),
        sum(isinstance(r, ExtractionError) for r in results.values()),
    )
    return results


def extract_candidate_profiles_batch_sync(
    items: list[BatchItem],
    **kwargs: Any,
) -> dict[str, BatchResult]:
    """Synchronous wrapper for Airflow tasks (asyncio.run)."""
    return asyncio.run(extract_candidate_profiles_batch(items, **kwargs))
