"""Simulation worker (ADR-014): runs queued simulation jobs off the API process.

Usage:
    python -m apps.api.worker
    docker compose up worker

Each process runs one job at a time (the Monte Carlo is CPU-bound and holds the
GIL); scale with replicas.  Progress is published on ``sim:{run_id}:progress``; the
API relays it as SSE.  Prometheus metrics are served on ``METRICS_PORT``
(default 9100): queue depth, job duration and failures.

The worker needs only Redis: the job carries the frozen graph snapshot.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import socket
import time
import uuid

from prometheus_client import start_http_server

from apps.api.core.config import settings
from apps.api.core.metrics import SIM_JOB_DURATION, SIM_JOB_FAILURES, SIM_QUEUE_DEPTH
from apps.api.services import sim_jobs
from apps.api.services.sim_jobs import SimulationJob

logger = logging.getLogger("stas.worker")

METRICS_PORT = int(os.environ.get("METRICS_PORT", "9100"))
HEARTBEAT_S = 10.0
REAPER_EVERY_S = 30.0
POLL_TIMEOUT_S = 5.0


def worker_id() -> str:
    return f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"


async def process_one(client, wid: str, timeout: float = POLL_TIMEOUT_S) -> bool:  # type: ignore[no-untyped-def]
    """Take one job from the queue and run it; False when the queue stayed empty."""
    ref = await client.blmove(sim_jobs.PENDING, sim_jobs.PROCESSING, timeout, "RIGHT", "LEFT")
    SIM_QUEUE_DEPTH.set(await client.llen(sim_jobs.PENDING))
    if ref is None:
        return False
    org_id, run_id = sim_jobs.parse_ref(ref)
    key = sim_jobs.job_key(org_id, run_id)
    try:
        payload = await client.hget(key, "payload")
        if payload is None:  # expired or purged with its tenant
            return True
        await client.hset(
            key, mapping={"status": "running", "heartbeat": time.time(), "worker": wid}
        )
        await client.hincrby(key, "attempts", 1)
        job = SimulationJob.model_validate_json(payload)
        await _run(client, job, key)
    finally:
        await client.lrem(sim_jobs.PROCESSING, 1, ref)
    return True


async def _run(client, job: SimulationJob, key: str) -> None:  # type: ignore[no-untyped-def]
    loop = asyncio.get_running_loop()
    events: asyncio.Queue[tuple[float, int]] = asyncio.Queue()

    def on_progress(pct: float, n: int) -> None:  # called from the engine's thread
        loop.call_soon_threadsafe(events.put_nowait, (pct, n))

    async def relay() -> None:
        last_beat = 0.0
        while True:
            try:
                pct, n = await asyncio.wait_for(events.get(), timeout=HEARTBEAT_S)
                await client.hset(key, "pct", round(pct, 4))
                await sim_jobs.publish(
                    client, job.run_id, {"type": "progress", "pct": round(pct, 2), "n": n}
                )
            except TimeoutError:
                pass
            now = time.time()
            if now - last_beat >= HEARTBEAT_S / 2:
                await client.hset(key, "heartbeat", now)
                last_beat = now

    relay_task = asyncio.create_task(relay())
    started = time.perf_counter()
    try:
        result = await asyncio.to_thread(sim_jobs.execute, job, on_progress)
        await sim_jobs.store_result(client, job.org_id, result)
        await client.hset(key, mapping={"status": "done", "pct": 1})
        await client.hdel(key, "payload")  # the snapshot is no longer needed
        await sim_jobs.publish(client, job.run_id, {"type": "done"})
        logger.info("job %s (%s) done in %.2f s", job.run_id, job.kind,
                    time.perf_counter() - started)
    except Exception as exc:
        SIM_JOB_FAILURES.labels(kind=job.kind).inc()
        logger.exception("job %s failed", job.run_id)
        await client.hset(key, mapping={"status": "failed", "error": str(exc)[:500]})
        await sim_jobs.publish(client, job.run_id, {"type": "error", "detail": str(exc)[:500]})
    finally:
        SIM_JOB_DURATION.labels(kind=job.kind).observe(time.perf_counter() - started)
        relay_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await relay_task


async def main() -> None:
    import redis.asyncio as aioredis  # type: ignore[import]

    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    wid = worker_id()
    start_http_server(METRICS_PORT)
    client = aioredis.from_url(settings.redis_url, decode_responses=True)
    await client.ping()
    logger.info("worker %s ready (redis %s, metrics :%d)", wid, settings.redis_url, METRICS_PORT)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):  # Windows event loops
            loop.add_signal_handler(sig, stop.set)

    last_reap = 0.0
    try:
        while not stop.is_set():
            if time.monotonic() - last_reap >= REAPER_EVERY_S:
                moved = await sim_jobs.requeue_stale(client)
                if moved:
                    logger.warning("re-queued %d stale job(s)", moved)
                last_reap = time.monotonic()
            await process_one(client, wid)
    finally:
        await client.aclose()
        logger.info("worker %s stopped", wid)


if __name__ == "__main__":
    asyncio.run(main())
