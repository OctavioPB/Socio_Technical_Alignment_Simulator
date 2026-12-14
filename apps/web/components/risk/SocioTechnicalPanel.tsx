"use client"

import { useEffect, useState } from "react"
import { getCongruence } from "@/lib/api/graph"
import type {
  CongruenceReport,
  RobustnessReport,
  TruckFactorReport,
} from "@/lib/api/types"

// Validated with the dataviz palette checker (light surface): lightness band, chroma,
// CVD separation (ΔE ≥ 22) and ≥ 3:1 contrast all pass.
const SERIES = {
  lcc: { color: "#2a62a0", label: "Largest component" },
  closeness: { color: "#b07f14", label: "Mean closeness" },
} as const

const card: React.CSSProperties = {
  backgroundColor: "#ffffff",
  borderRadius: 12,
  padding: "22px 26px",
  boxShadow: "0 1px 4px rgba(0,51,102,0.08)",
  borderTop: "3px solid var(--gold)",
}

const eyebrow: React.CSSProperties = {
  fontFamily: "var(--fb)",
  fontSize: 9,
  fontWeight: 700,
  letterSpacing: "2px",
  textTransform: "uppercase",
  color: "var(--mid)",
  marginBottom: 10,
}

const note: React.CSSProperties = {
  fontFamily: "var(--fb)",
  fontSize: 11,
  color: "var(--mid)",
  lineHeight: 1.5,
}

// ── Robustness curve ─────────────────────────────────────────────────────────

function RobustnessChart({ data, names }: { data: RobustnessReport; names: Record<string, string> }) {
  const [hover, setHover] = useState<number | null>(null)
  const W = 420
  const H = 180
  const pad = { l: 34, r: 12, t: 10, b: 28 }
  const n = data.lcc.length - 1
  const x = (q: number) => pad.l + (n > 0 ? (q / n) * (W - pad.l - pad.r) : 0)
  const y = (v: number) => pad.t + (1 - v) * (H - pad.t - pad.b)
  const path = (vals: number[]) =>
    vals.map((v, q) => `${q === 0 ? "M" : "L"}${x(q).toFixed(1)},${y(v).toFixed(1)}`).join(" ")

  return (
    <div style={{ position: "relative", maxWidth: 560 }}>
      {/* Legend */}
      <div style={{ display: "flex", gap: 16, marginBottom: 6 }}>
        {(Object.keys(SERIES) as (keyof typeof SERIES)[]).map((k) => (
          <span key={k} style={{ ...note, display: "inline-flex", alignItems: "center", gap: 6 }}>
            <span style={{ width: 14, height: 2, backgroundColor: SERIES[k].color }} />
            {SERIES[k].label}
          </span>
        ))}
      </div>
      <svg
        width="100%"
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label="Share of the team still connected as engineers leave, most central first"
        onMouseLeave={() => setHover(null)}
        onMouseMove={(e) => {
          const box = (e.currentTarget as SVGSVGElement).getBoundingClientRect()
          const px = ((e.clientX - box.left) / box.width) * W
          const q = Math.round(((px - pad.l) / (W - pad.l - pad.r)) * n)
          setHover(q >= 0 && q <= n ? q : null)
        }}
      >
        {[0, 0.5, 1].map((v) => (
          <g key={v}>
            <line x1={pad.l} x2={W - pad.r} y1={y(v)} y2={y(v)} stroke="var(--primary-10)" />
            <text x={pad.l - 6} y={y(v) + 3} textAnchor="end" fontSize={9} fill="var(--mid)">
              {v * 100}%
            </text>
          </g>
        ))}
        <text x={(pad.l + W - pad.r) / 2} y={H - 6} textAnchor="middle" fontSize={9} fill="var(--mid)">
          engineers removed (most central first)
        </text>
        {hover != null && (
          <line x1={x(hover)} x2={x(hover)} y1={pad.t} y2={H - pad.b} stroke="var(--mid)" strokeDasharray="2 3" />
        )}
        {(["lcc", "closeness"] as const).map((k) => (
          <g key={k}>
            <path d={path(data[k])} fill="none" stroke={SERIES[k].color} strokeWidth={2} strokeLinejoin="round" />
            {hover != null && (
              <circle cx={x(hover)} cy={y(data[k][hover])} r={4} fill={SERIES[k].color} stroke="#fff" strokeWidth={2} />
            )}
          </g>
        ))}
      </svg>
      {hover != null && (
        <div
          role="tooltip"
          style={{
            position: "absolute",
            top: 24,
            left: `${(x(hover) / W) * 100}%`,
            transform: "translateX(8px)",
            backgroundColor: "#ffffff",
            boxShadow: "0 2px 8px rgba(0,51,102,0.15)",
            borderRadius: 6,
            padding: "6px 9px",
            pointerEvents: "none",
            ...note,
            color: "var(--dark)",
            whiteSpace: "nowrap",
          }}
        >
          <div style={{ fontWeight: 700 }}>
            {hover === 0
              ? "Full team"
              : `After ${hover} departure${hover === 1 ? "" : "s"} (last: ${
                  names[data.order[hover - 1]] ?? data.order[hover - 1]
                })`}
          </div>
          <div>Largest component {(data.lcc[hover] * 100).toFixed(0)}%</div>
          <div>Mean closeness {(data.closeness[hover] * 100).toFixed(0)}%</div>
        </div>
      )}
      <details style={{ marginTop: 6 }}>
        <summary style={{ ...note, cursor: "pointer" }}>Table view</summary>
        <table style={{ ...note, borderCollapse: "collapse", marginTop: 6 }}>
          <thead>
            <tr>
              <th style={{ textAlign: "left", paddingRight: 12 }}>Removed</th>
              <th style={{ textAlign: "right", paddingRight: 12 }}>Component</th>
              <th style={{ textAlign: "right" }}>Closeness</th>
            </tr>
          </thead>
          <tbody>
            {data.lcc.map((v, q) => (
              <tr key={q}>
                <td style={{ paddingRight: 12 }}>
                  {q === 0 ? "—" : names[data.order[q - 1]] ?? data.order[q - 1]}
                </td>
                <td style={{ textAlign: "right", paddingRight: 12 }}>{(v * 100).toFixed(0)}%</td>
                <td style={{ textAlign: "right" }}>{(data.closeness[q] * 100).toFixed(0)}%</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </div>
  )
}

// ── Panel ────────────────────────────────────────────────────────────────────

export function SocioTechnicalPanel({
  teamId,
  robustness,
  truckFactor,
  names,
}: {
  teamId: string
  robustness?: RobustnessReport | null
  truckFactor?: TruckFactorReport | null
  names: Record<string, string>
}) {
  const [congruence, setCongruence] = useState<CongruenceReport | null>(null)
  const [congruenceError, setCongruenceError] = useState(false)

  useEffect(() => {
    setCongruence(null)
    setCongruenceError(false)
    getCongruence(teamId)
      .then(setCongruence)
      .catch(() => setCongruenceError(true))
  }, [teamId])

  const name = (id: string) => names[id] ?? id

  return (
    <div
      data-testid="socio-technical-panel"
      style={{ display: "grid", gridTemplateColumns: "1.4fr 1fr", gap: 20 }}
    >
      <div style={card}>
        <div style={eyebrow}>Robustness to departures</div>
        {robustness ? (
          <>
            <RobustnessChart data={robustness} names={names} />
            <p style={{ ...note, marginTop: 8 }}>
              Area under the curve R = {robustness.auc_lcc.toFixed(2)} (max 0.5)
              {robustness.collapse_at != null &&
                ` · half the team is cut off after ${robustness.collapse_at} departure${
                  robustness.collapse_at === 1 ? "" : "s"
                }`}
              . Engineers leave most-central first, re-ranked after each departure.
            </p>
          </>
        ) : (
          <p style={note}>Not available for this result.</p>
        )}
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
        <div style={card}>
          <div style={eyebrow}>Socio-technical congruence</div>
          {congruence?.congruence != null ? (
            <>
              <div style={{ fontFamily: "var(--fd)", fontSize: 34, fontWeight: 300, color: "var(--dark)", lineHeight: 1 }}>
                {(congruence.congruence * 100).toFixed(0)}%
              </div>
              <p style={{ ...note, margin: "6px 0 10px" }}>
                of {congruence.n_required} pair{congruence.n_required === 1 ? "" : "s"} whose
                code or tickets depend on each other actually collaborate (last {congruence.window_days} days). A diagnostic, not a
                guarantee.
              </p>
              {congruence.gaps.slice(0, 5).map((g) => (
                <div key={`${g.source_id}-${g.target_id}`} style={{ ...note, color: "var(--dark)" }}>
                  {name(g.source_id)} ↔ {name(g.target_id)}
                  <span style={{ color: "var(--mid)" }}>
                    {" "}
                    · {[g.via_files && "shared code", g.via_tickets && "ticket"].filter(Boolean).join(" + ")}
                  </span>
                </div>
              ))}
            </>
          ) : (
            <p style={note}>
              {congruenceError
                ? "Could not load congruence."
                : congruence
                  ? "No commit or ticket dependencies recorded yet."
                  : "Loading…"}
            </p>
          )}
        </div>
      </div>
    </div>
  )
}
