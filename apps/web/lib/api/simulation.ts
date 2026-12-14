import type { ComparisonResult, SimulationResult } from "@/lib/api/types"
import type { CandidatePayload } from "@/lib/hooks/useSimulationStream"
import { authFetch } from "@/lib/api/http"

const BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"

export async function fetchSimulationResult(resultId: string): Promise<SimulationResult | null> {
  const res = await authFetch(`${BASE}/simulation/results/${resultId}`, {
    next: { revalidate: 0 },
  })
  if (res.status === 404) return null
  if (!res.ok) throw new Error(`Failed to fetch simulation result: ${res.statusText}`)
  return res.json() as Promise<SimulationResult>
}

/**
 * Paired comparison of 2–5 candidates on one team (ADR-007).
 *
 * All candidates share the same sampled team topology in every iteration
 * (common random numbers), so the returned P(A better than B) reflects the
 * candidates' difference rather than team noise. The API rejects runs where
 * n_iterations × candidates > 2000.
 */
export async function compareCandidates(
  teamId: string,
  candidates: CandidatePayload[],
  nIterations = 1000,
  seed = 42,
  signal?: AbortSignal,
): Promise<ComparisonResult> {
  const res = await authFetch(`${BASE}/simulation/compare`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      candidates: candidates.map((c) => ({
        id: c.id,
        name: c.name,
        skills: c.skills,
        github_url: c.github_url ?? "",
        collaboration_vector: c.collaboration_vector ?? [],
        team_id: c.team_id,
      })),
      team_id: teamId,
      n_iterations: nIterations,
      seed,
    }),
    signal,
  })
  if (!res.ok) throw new Error(`Comparison failed: HTTP ${res.status}`)
  return res.json() as Promise<ComparisonResult>
}
