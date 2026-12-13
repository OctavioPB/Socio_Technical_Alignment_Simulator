/**
 * Graph API client.
 * Client-side: requests carry the Clerk session token via authFetch (ADR-005).
 * Server Components must use serverFetch from ./http-server instead.
 */

import type {
  CentralityScore,
  GraphSnapshot,
  CongruenceReport,
  MultiplexReport,
  SnapshotMeta,
  TemporalReachability,
} from "./types"
import { authFetch } from "@/lib/api/http"

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await authFetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...init?.headers,
    },
  })

  if (!res.ok) {
    throw new Error(`API ${res.status}: ${path}`)
  }

  return res.json() as Promise<T>
}

// ── Graph snapshots ───────────────────────────────────────────────────────────

/**
 * Fetch the current (latest) graph snapshot for a team.
 * Called from Server Components — `cache: "no-store"` ensures fresh data.
 */
export async function getTeamGraph(
  teamId: string,
  snapshotId?: string,
): Promise<GraphSnapshot> {
  const path = snapshotId
    ? `/graph/teams/${teamId}/snapshot/${snapshotId}`
    : `/graph/teams/${teamId}/snapshot`
  return apiFetch<GraphSnapshot>(path, { cache: "no-store" })
}

/**
 * List all available snapshots for a team (for the snapshot selector).
 */
export async function listSnapshots(teamId: string): Promise<SnapshotMeta[]> {
  return apiFetch<SnapshotMeta[]>(`/graph/teams/${teamId}/snapshots`, {
    next: { revalidate: 60 },
  })
}

/**
 * Fetch centrality scores for all engineers in a snapshot.
 */
export async function getCentralityScores(
  teamId: string,
  snapshotId: string,
): Promise<CentralityScore[]> {
  return apiFetch<CentralityScore[]>(
    `/graph/teams/${teamId}/snapshot/${snapshotId}/centrality`,
    { next: { revalidate: 300 } },
  )
}

/**
 * List all team IDs available in the system.
 */
export async function listTeams(): Promise<string[]> {
  return apiFetch<string[]>("/graph/teams", { next: { revalidate: 60 } })
}

// ── Multiplex diagnostics (ADR-009) ──────────────────────────────────────────

/** Per-layer ties and versatility (multiplex PageRank) of every engineer. */
export async function getMultiplexReport(teamId: string): Promise<MultiplexReport> {
  return apiFetch<MultiplexReport>(
    `/analysis/teams/${encodeURIComponent(teamId)}/multiplex`,
    { cache: "no-store" },
  )
}

/** Socio-technical congruence: required vs actual coordination (ADR-010). */
export async function getCongruence(teamId: string): Promise<CongruenceReport> {
  return apiFetch<CongruenceReport>(
    `/analysis/teams/${encodeURIComponent(teamId)}/congruence`,
    { cache: "no-store" },
  )
}

/** Days information from `sourceId` takes to reach each teammate (time-respecting paths). */
export async function getReachability(
  teamId: string,
  sourceId: string,
  since?: string,
  until?: string,
): Promise<TemporalReachability> {
  const params = new URLSearchParams({ source_id: sourceId })
  if (since) params.set("since", since)
  if (until) params.set("until", until)
  return apiFetch<TemporalReachability>(
    `/analysis/teams/${encodeURIComponent(teamId)}/reachability?${params}`,
    { cache: "no-store" },
  )
}
