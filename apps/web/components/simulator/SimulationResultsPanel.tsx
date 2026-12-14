"use client"

import { useState, useCallback } from "react"
import type { MetricDistribution, SimulationResult, SkillGapMatch } from "@/lib/api/types"
import type { Slot } from "@/lib/store/simulation"
import { CentralityRingChart } from "./CentralityRingChart"
import { authFetch } from "@/lib/api/http"

const BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"
const APP_URL = process.env.NEXT_PUBLIC_APP_URL ?? ""

interface Props {
  result: SimulationResult
  candidateName?: string
  slot: Slot
}

// BRAND.md STATUS BADGE semantic colors
function siloLabel(mean: number): { label: string; color: string; bg: string } {
  if (mean < 0.33) return { label: "Low risk",  color: "#0D5C3A", bg: "#E0F7EF" }
  if (mean < 0.66) return { label: "Moderate",  color: "#7A3800", bg: "#FEF0E6" }
  return              { label: "High risk", color: "#7A1020", bg: "#FDEAEA" }
}

const SLOT_COLOR: Record<Slot, string> = {
  A: "var(--gold)",
  B: "var(--primary-60)",
}

function ShareButton({ resultId }: { resultId: string }) {
  const [state, setState] = useState<"idle" | "loading" | "copied" | "error">("idle")

  const handleShare = useCallback(async () => {
    setState("loading")
    try {
      const res = await authFetch(`${BASE}/simulation/share/${resultId}`, { method: "POST" })
      if (!res.ok) throw new Error("Share failed")
      const { token } = (await res.json()) as { token: string }
      const url = `${APP_URL}/report/${token}`
      await navigator.clipboard.writeText(url)
      setState("copied")
      setTimeout(() => setState("idle"), 3000)
    } catch {
      setState("error")
      setTimeout(() => setState("idle"), 3000)
    }
  }, [resultId])

  const label =
    state === "loading" ? "Sharing…"
    : state === "copied" ? "Link copied ✓"
    : state === "error"  ? "Error — retry"
    : "Share report"

  return (
    <button
      onClick={handleShare}
      disabled={state === "loading"}
      style={{
        fontFamily: "var(--fb)",
        fontSize: 9,
        fontWeight: 700,
        letterSpacing: "2px",
        textTransform: "uppercase",
        color: state === "copied" ? "#0D5C3A" : "var(--primary)",
        backgroundColor: state === "copied" ? "#E0F7EF" : "var(--primary-10)",
        border: "none",
        borderRadius: 8,
        padding: "8px 14px",
        cursor: state === "loading" ? "not-allowed" : "pointer",
        width: "100%",
        transition: "background-color 0.15s, color 0.15s",
      }}
    >
      {label}
    </button>
  )
}

/**
 * "p5–p95 [lo, hi]": the range of simulated outcomes (90% of scenarios).
 * Falls back to the mean's 95% CI for results that predate percentiles.
 */
function decayTauLabel(taus: Record<string, number | null>): string {
  const values = Array.from(new Set(Object.values(taus).filter((t): t is number => t != null)))
  return values.length ? values.sort((a, b) => a - b).join("/") : "∞"
}

function outcomeRange(d: MetricDistribution, digits: number): string {
  const lo = d.percentiles?.p5
  const hi = d.percentiles?.p95
  if (lo == null || hi == null) {
    return `95% CI [${d.ci_95[0].toFixed(digits)}, ${d.ci_95[1].toFixed(digits)}]`
  }
  return `p5–p95 [${lo.toFixed(digits)}, ${hi.toFixed(digits)}]`
}

export function SimulationResultsPanel({ result, candidateName, slot }: Props) {
  const silo = siloLabel(result.silo_risk_score.mean)
  const accentColor = SLOT_COLOR[slot]
  const gaps: SkillGapMatch[] = result.knowledge_gap_coverage
    .filter((g) => g.candidate_has_skill && g.coverage_delta > 0)
    .slice(0, 8)

  return (
    <div
      data-testid={`simulation-results-${slot}`}
      style={{
        backgroundColor: "#ffffff",
        borderRadius: 12,
        boxShadow: "0 1px 6px rgba(0,51,102,0.09)",
        overflow: "hidden",
      }}
    >
      {/* Top accent bar */}
      <div style={{ height: 3, backgroundColor: accentColor }} />

      <div style={{ padding: "18px 20px" }}>
        {/* Header */}
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 8,
            marginBottom: 16,
          }}
        >
          <div
            style={{
              width: 8,
              height: 8,
              borderRadius: "50%",
              backgroundColor: accentColor,
              flexShrink: 0,
            }}
          />
          <div
            style={{
              fontFamily: "var(--fb)",
              fontSize: 9,
              fontWeight: 700,
              letterSpacing: "3px",
              textTransform: "uppercase",
              color: accentColor,
            }}
          >
            Candidate {slot}
            {candidateName ? ` · ${candidateName}` : ""}
          </div>
        </div>

        {/* Ring chart + key KPIs */}
        <div
          style={{
            display: "flex",
            gap: 18,
            alignItems: "center",
            marginBottom: 14,
          }}
        >
          <CentralityRingChart
            distribution={result.closeness_centrality}
            size={108}
            slot={slot}
          />

          <div style={{ flex: 1, minWidth: 0 }}>
            {/* Time-to-Value */}
            <div style={{ marginBottom: 12 }}>
              <div
                style={{
                  fontFamily: "var(--fb)",
                  fontSize: 9,
                  fontWeight: 700,
                  letterSpacing: "3px",
                  textTransform: "uppercase",
                  color: "var(--mid)",
                  marginBottom: 2,
                }}
              >
                Time to Value
              </div>
              <div style={{ display: "flex", alignItems: "baseline", gap: 4 }}>
                <span
                  style={{
                    fontFamily: "'Fraunces', Georgia, serif",
                    fontSize: 26,
                    fontWeight: 300,
                    color: "var(--dark)",
                    lineHeight: 1,
                  }}
                >
                  {result.time_to_value_weeks.mean.toFixed(1)}
                </span>
                <span
                  style={{
                    fontFamily: "var(--fb)",
                    fontSize: 11,
                    color: "var(--mid)",
                  }}
                >
                  wks
                </span>
              </div>
              <div
                style={{
                  fontFamily: "var(--fb)",
                  fontSize: 10,
                  color: "var(--mid)",
                  marginTop: 2,
                }}
              >
                {outcomeRange(result.time_to_value_weeks, 1)}
              </div>
            </div>

            {/* Silo risk badge */}
            <div
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 6,
                backgroundColor: silo.bg,
                borderRadius: 20,
                padding: "4px 12px",
              }}
            >
              <div
                style={{
                  width: 6,
                  height: 6,
                  borderRadius: "50%",
                  backgroundColor: silo.color,
                  flexShrink: 0,
                }}
              />
              <span
                style={{
                  fontFamily: "var(--fb)",
                  fontSize: 10,
                  fontWeight: 500,
                  color: silo.color,
                  textTransform: "uppercase",
                  letterSpacing: "1px",
                }}
              >
                {silo.label}
              </span>
            </div>
          </div>
        </div>

        {/* CI footnote */}
        <div
          style={{
            fontFamily: "var(--fb)",
            fontSize: 10,
            color: "var(--mid)",
            marginBottom: 14,
          }}
        >
          <div>
            Closeness {outcomeRange(result.closeness_centrality, 3)} · σ{" "}
            {result.closeness_centrality.std.toFixed(4)}
          </div>
          <div title="95% CI of the mean and its Monte Carlo standard error: how precisely the simulation pinned down the average, not the spread of outcomes">
            Mean 95% CI [{result.closeness_centrality.ci_95[0].toFixed(3)},{" "}
            {result.closeness_centrality.ci_95[1].toFixed(3)}]
            {result.closeness_centrality.mcse != null &&
              ` · MCSE ${result.closeness_centrality.mcse.toFixed(4)}`}
            {" · "}
            {result.n_iterations}
            {result.n_iterations_requested != null &&
            result.n_iterations_requested > result.n_iterations
              ? `/${result.n_iterations_requested} runs (converged early)`
              : " runs"}
            {result.rate_model === "gamma_poisson" && " · overdispersed rates"}
          </div>
          {result.constraint && result.modularity_delta && (
            <div title="ADR-010 brokerage. Burt's constraint: 1 = all contacts know each other (no brokerage), lower = spans structural holes. Modularity Δ < 0: the candidate's ties cross the team's existing groups; > 0: they reinforce one group.">
              Brokerage: constraint {result.constraint.mean.toFixed(2)} · effective size{" "}
              {result.effective_size?.mean.toFixed(1)} · modularity Δ{" "}
              {result.modularity_delta.mean >= 0 ? "+" : ""}
              {result.modularity_delta.mean.toFixed(3)}
              {result.modularity_delta.mean < 0 ? " (bridges groups)" : " (joins one group)"}
            </div>
          )}
          {result.current_flow_closeness && (
            <div title="Current-flow (random-walk) closeness counts every path, not only the shortest one: redundant routes raise it, so it can exceed 1.">
              Flow closeness {result.current_flow_closeness.mean.toFixed(3)}
              {result.current_flow_betweenness_delta &&
                ` · flow betweenness Δ ${result.current_flow_betweenness_delta.mean.toFixed(4)}`}
            </div>
          )}
          {result.congruence_coverage && result.team_congruence != null && (
            <div title="Socio-technical congruence (diagnostic, not a guarantee): the share of engineer pairs whose code or tickets depend on each other who actually collaborate, and the share of the missing pairs this candidate would connect (tied to both).">
              Congruence {(result.team_congruence * 100).toFixed(0)}% · brokers{" "}
              {(result.congruence_coverage.mean * 100).toFixed(0)}% of{" "}
              {result.n_coordination_gaps} coordination gaps
            </div>
          )}
          {result.decay_tau_days && (
            <div title="ADR-009: each interaction counts exp(−age/τ), so ties that have gone quiet weigh less than current ones. Ticket blocks are a dependency, not a tie, and do not count.">
              Recent collaboration weighs more (τ ≈ {decayTauLabel(result.decay_tau_days)} days) ·
              blocks excluded
            </div>
          )}
        </div>

        {/* Knowledge gap coverage */}
        {gaps.length > 0 && (
          <>
            <div
              style={{
                display: "flex",
                alignItems: "center",
                gap: 8,
                marginBottom: 8,
              }}
            >
              <div
                style={{ width: 24, height: 1, backgroundColor: "var(--gold)", flexShrink: 0 }}
              />
              <div
                style={{
                  fontFamily: "var(--fb)",
                  fontSize: 9,
                  fontWeight: 700,
                  letterSpacing: "3px",
                  textTransform: "uppercase",
                  color: "var(--gold)",
                }}
              >
                Skill gaps covered
              </div>
            </div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
              {gaps.map((g) => (
                <span
                  key={g.skill}
                  style={{
                    fontFamily: "var(--fb)",
                    fontSize: 10,
                    fontWeight: 500,
                    color: "#0D5C3A",
                    backgroundColor: "#E0F7EF",
                    borderRadius: 20,
                    padding: "3px 10px",
                  }}
                >
                  {g.skill} +{(g.coverage_delta * 100).toFixed(0)}%
                </span>
              ))}
            </div>
          </>
        )}

        {/* Share report */}
        <div style={{ marginTop: 16 }}>
          <ShareButton resultId={result.result_id} />
        </div>
      </div>
    </div>
  )
}
