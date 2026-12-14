"""Async service layer wrapping the Monte Carlo simulation engine.

Responsibilities:
  - Fetch a frozen GraphSnapshot from Neo4j via GraphService
  - Run the CPU-bound SimulationEngine in a thread pool (asyncio.to_thread)
  - Cache results in Redis (TTL = 24 h) keyed by tenant and result_id
  - Return cached results by result_id for GET /simulation/results/{id}

A service instance is bound to one tenant (ADR-005): it reads only that tenant's
teams and only that tenant's cached results.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import replace

from neo4j import AsyncDriver

from apps.api.core.config import settings
from apps.api.core.metrics import SIM_DURATION
from apps.api.models.graph_models import CandidateInsert
from apps.api.services.graph_service import (
    GraphService,
    TeamNotFoundError,
    edge_model_config,
    multiplex_config,
)
from apps.api.services.socio_technical_service import attach_required_coordination
from simulation.edge_model import EdgeModelKind
from simulation.models import ComparisonResult, SimulationResult
from simulation.monte_carlo import SimulationEngine

logger = logging.getLogger(__name__)

_engine = SimulationEngine(multiplex_config(), edge_model_config())
_engines: dict[str, SimulationEngine] = {}


def _engine_for(edge_model: EdgeModelKind | None) -> SimulationEngine:
    """The engine for a requested edge model (ADR-012); None = deployment default."""
    if edge_model is None or edge_model == _engine.edge_model.kind:
        return _engine
    if edge_model not in _engines:
        _engines[edge_model] = SimulationEngine(
            _engine.multiplex, replace(_engine.edge_model, kind=edge_model)
        )
    return _engines[edge_model]


class SimulationService:
    """Async façade over the synchronous SimulationEngine."""

    def __init__(self, driver: AsyncDriver, org_id: str) -> None:
        self._graph = GraphService(driver, org_id)
        self._org_id = org_id

    async def run(
        self,
        team_id: str,
        candidate: CandidateInsert,
        n_iterations: int = 1_000,
        seed: int = 42,
        progress_callback: Callable[[float, int], None] | None = None,
        mcse_tolerance: float | None = None,
        edge_model: EdgeModelKind | None = None,
    ) -> SimulationResult:
        """Run simulation; cache result in Redis; return SimulationResult."""
        snapshot = await self._graph.get_team_graph(team_id)
        if not snapshot.nodes:
            raise TeamNotFoundError(team_id)
        snapshot = await attach_required_coordination(self._graph, snapshot)

        with SIM_DURATION.labels(team_id=team_id).time():
            result: SimulationResult = await asyncio.to_thread(
                _engine_for(edge_model).run,
                snapshot,
                candidate,
                n_iterations=n_iterations,
                seed=seed,
                progress_callback=progress_callback,
                mcse_tolerance=mcse_tolerance,
            )

        await _cache_result(self._org_id, result)
        return result

    async def compare(
        self,
        team_id: str,
        candidates: list[CandidateInsert],
        n_iterations: int = 1_000,
        seed: int = 42,
        edge_model: EdgeModelKind | None = None,
    ) -> ComparisonResult:
        """Paired simulation of several candidates (common random numbers, ADR-007).

        Each candidate's marginal result is cached like a single run, so it can be
        fetched or shared by result_id.
        """
        snapshot = await self._graph.get_team_graph(team_id)
        if not snapshot.nodes:
            raise TeamNotFoundError(team_id)
        snapshot = await attach_required_coordination(self._graph, snapshot)

        with SIM_DURATION.labels(team_id=team_id).time():
            comparison: ComparisonResult = await asyncio.to_thread(
                _engine_for(edge_model).compare,
                snapshot,
                candidates,
                n_iterations=n_iterations,
                seed=seed,
            )

        for result in comparison.results:
            await _cache_result(self._org_id, result)
        return comparison

    async def get_result(self, result_id: str) -> SimulationResult | None:
        """Retrieve a previously cached SimulationResult by result_id."""
        return await _load_result(self._org_id, result_id)


# ── Redis caching helpers ─────────────────────────────────────────────────────

_CACHE_TTL = 86_400  # 24 hours in seconds


async def _get_redis():  # type: ignore[return]
    """Return a redis.asyncio client, or None if Redis is unavailable."""
    try:
        import redis.asyncio as aioredis  # type: ignore[import]

        client = aioredis.from_url(settings.redis_url, decode_responses=True)
        await client.ping()
        return client
    except Exception:
        logger.warning("Redis unavailable — simulation results will not be cached.")
        return None


def result_key(org_id: str, result_id: str) -> str:
    return f"stas:sim:{org_id}:{result_id}"


async def _cache_result(org_id: str, result: SimulationResult) -> None:
    client = await _get_redis()
    if client is None:
        return
    try:
        await client.setex(
            result_key(org_id, result.result_id),
            _CACHE_TTL,
            result.model_dump_json(),
        )
    except Exception as exc:
        logger.warning("Failed to cache simulation result %s: %s", result.result_id, exc)
    finally:
        await client.aclose()


async def _load_result(org_id: str, result_id: str) -> SimulationResult | None:
    client = await _get_redis()
    if client is None:
        return None
    try:
        raw = await client.get(result_key(org_id, result_id))
        if raw is None:
            return None
        return SimulationResult.model_validate(json.loads(raw))
    except Exception as exc:
        logger.warning("Failed to load simulation result %s: %s", result_id, exc)
        return None
    finally:
        await client.aclose()
