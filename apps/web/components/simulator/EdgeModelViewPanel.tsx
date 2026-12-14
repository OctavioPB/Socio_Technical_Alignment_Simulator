"use client"

import type { SimulationResult } from "@/lib/api/types"
import type { Slot } from "@/lib/store/simulation"

/**
 * ADR-012 — the same candidate under two candidate-edge models, side by side.
 *
 * "Current rule" is the deployment default (every engineer sharing a skill).
 * "Predictive (beta)" draws each tie with a probability from the edge model:
 * calibrated tie probabilities, not yet validated on real hires.
 */

interface Props {
  slot: Slot
  current: SimulationResult
  predictive: SimulationResult | null
  pending: boolean
  error: string | null
  peerNames: Record<string, string>
}

const SLOT_COLOR: Record<Slot, string> = { A: "var(--gold)", B: "var(--primary-60)" }

// Plain-language names for the edge model's features (simulation/edge_model.py)
const FEATURE_LABEL: Record<string, string> = {
  shared_skills: "shared skills",
  skill_jaccard: "skill similarity",
  log_degree: "their connections",
  log_strength: "their collaboration volume",
  closeness: "their centrality",
  seniority: "their seniority",
  log_tenure_years: "their tenure",
  tenure_known: "tenure on record",
}

const eyebrow: React.CSSProperties = {
  fontFamily: "var(--fb)",
  fontSize: 9,
  fontWeight: 700,
  letterSpacing: "3px",
  textTransform: "uppercase",
  color: "var(--mid)",
}

const cell: React.CSSProperties = {
  fontFamily: "var(--fb)",
  fontSize: 12,
  color: "var(--dark)",
  padding: "5px 0",
  textAlign: "right",
  fontVariantNumeric: "tabular-nums",
}

function expectedTies(r: SimulationResult): number {
  return Object.values(r.edge_presence ?? {}).reduce((sum, p) => sum + p, 0)
}

function modelLabel(r: SimulationResult): string {
  const kind = r.edge_model?.kind
  if (kind === "learned") return "learned from this team's ties"
  if (kind === "heuristic") return "heuristic (team has fewer than 50 ties)"
  return "current rule"
}

interface Row {
  label: string
  value: (r: SimulationResult) => string
}

const ROWS: Row[] = [
  { label: "Closeness", value: (r) => r.closeness_centrality.mean.toFixed(3) },
  {
    label: "Range p5–p95",
    value: (r) => {
      const lo = r.closeness_centrality.percentiles?.p5
      const hi = r.closeness_centrality.percentiles?.p95
      return lo != null && hi != null ? `${lo.toFixed(2)}–${hi.toFixed(2)}` : "—"
    },
  },
  { label: "Expected ties", value: (r) => expectedTies(r).toFixed(1) },
  { label: "Silo risk", value: (r) => r.silo_risk_score.mean.toFixed(3) },
  { label: "Weeks to value", value: (r) => r.time_to_value_weeks.mean.toFixed(1) },
]

export function EdgeModelViewPanel({ slot, current, predictive, pending, error, peerNames }: Props) {
  const accent = SLOT_COLOR[slot]
  const ties = (predictive?.candidate_edges ?? [])
    .filter((e) => e.probability != null)
    .sort((a, b) => (b.probability ?? 0) - (a.probability ?? 0))
    .slice(0, 5)

  return (
    <div
      data-testid={`edge-model-view-${slot}`}
      style={{
        backgroundColor: "#ffffff",
        borderRadius: 12,
        boxShadow: "0 1px 6px rgba(0,51,102,0.09)",
        padding: "16px 20px",
      }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 12 }}>
        <div style={{ ...eyebrow, color: accent }}>Candidate {slot} · Two views</div>
        <span
          style={{
            fontFamily: "var(--fb)",
            fontSize: 9,
            fontWeight: 700,
            letterSpacing: "1px",
            textTransform: "uppercase",
            color: "#7A3800",
            backgroundColor: "#FEF0E6",
            borderRadius: 4,
            padding: "2px 6px",
          }}
        >
          Beta
        </span>
      </div>

      <table style={{ width: "100%", borderCollapse: "collapse" }}>
        <thead>
          <tr>
            <th style={{ ...eyebrow, textAlign: "left", fontSize: 8, letterSpacing: "2px" }} />
            <th style={{ ...eyebrow, textAlign: "right", fontSize: 8, letterSpacing: "1px", whiteSpace: "nowrap", paddingLeft: 8 }}>
              Current
            </th>
            <th style={{ ...eyebrow, textAlign: "right", fontSize: 8, letterSpacing: "1px", whiteSpace: "nowrap", paddingLeft: 8 }}>
              Predictive
            </th>
          </tr>
        </thead>
        <tbody>
          {ROWS.map((row) => (
            <tr key={row.label} style={{ borderTop: "1px solid var(--primary-10)" }}>
              <td style={{ ...cell, textAlign: "left", color: "var(--mid)" }}>{row.label}</td>
              <td style={cell}>{row.value(current)}</td>
              <td style={{ ...cell, fontWeight: 600 }}>
                {predictive ? row.value(predictive) : pending ? "…" : "—"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      {error && (
        <div style={{ marginTop: 10, fontFamily: "var(--fb)", fontSize: 11, color: "#E03448" }}>
          Predictive view unavailable: {error}
        </div>
      )}

      {predictive && (
        <>
          <div style={{ ...eyebrow, marginTop: 14, marginBottom: 6 }}>
            Most likely ties · {modelLabel(predictive)}
          </div>
          {ties.length === 0 ? (
            <div style={{ fontFamily: "var(--fb)", fontSize: 11, color: "var(--mid)" }}>
              No tie above 1 % probability.
            </div>
          ) : (
            <ul style={{ listStyle: "none", margin: 0, padding: 0 }}>
              {ties.map((edge) => (
                <li
                  key={edge.peer_id}
                  data-testid="predicted-tie"
                  style={{ padding: "5px 0", borderTop: "1px solid var(--primary-10)" }}
                >
                  <div
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      fontFamily: "var(--fb)",
                      fontSize: 12,
                      color: "var(--dark)",
                    }}
                  >
                    <span>{peerNames[edge.peer_id] ?? edge.peer_id}</span>
                    <span style={{ fontWeight: 600, fontVariantNumeric: "tabular-nums" }}>
                      {Math.round((edge.probability ?? 0) * 100)}%
                    </span>
                  </div>
                  <div style={{ fontFamily: "var(--fb)", fontSize: 10, color: "var(--mid)" }}>
                    {edge.top_features
                      .map(
                        (f) =>
                          `${f.contribution >= 0 ? "↑" : "↓"} ${FEATURE_LABEL[f.feature] ?? f.feature}`,
                      )
                      .join(" · ")}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </>
      )}

      <div
        style={{
          marginTop: 12,
          fontFamily: "var(--fb)",
          fontSize: 10,
          lineHeight: 1.5,
          color: "var(--mid)",
        }}
      >
        The predictive view draws each tie with a probability instead of connecting the candidate
        to everyone who shares a skill. On synthetic backtests its probabilities are better
        calibrated, but it has not yet been validated on real hires. Decisions should not rest on either view alone.
      </div>
    </div>
  )
}
