import type { ComparedMetric, ComparisonResult, SimulationResult } from "@/lib/api/types"
import { CentralityRingChart } from "./CentralityRingChart"

interface Props {
  slotA: SimulationResult
  slotB: SimulationResult
  nameA?: string
  nameB?: string
  /** Paired (common-random-numbers) comparison of the same two candidates, if available. */
  comparison?: ComparisonResult | null
  comparisonPending?: boolean
}

interface MetricRowProps {
  label: string
  valueA: number
  valueB: number
  lowerIsBetter?: boolean
  /** P(A better than B) from the paired comparison; ties count half. */
  probA?: number | null
}

/**
 * P(A better than B) for one metric, oriented to the panel's A/B slots.
 * Ties are split evenly, matching the engine's P(best).
 */
function probABetter(
  comparison: ComparisonResult | null | undefined,
  idA: string,
  idB: string,
  metric: ComparedMetric,
): number | null {
  if (!comparison) return null
  for (const pair of comparison.pairwise) {
    const forward = pair.candidate_a === idA && pair.candidate_b === idB
    const reverse = pair.candidate_a === idB && pair.candidate_b === idA
    if (!forward && !reverse) continue
    const m = pair.metrics.find((x) => x.metric === metric)
    if (!m) return null
    const p = m.prob_a_better + m.prob_tie / 2
    return forward ? p : 1 - p
  }
  return null
}

function MetricRow({ label, valueA, valueB, lowerIsBetter = false, probA }: MetricRowProps) {
  const aWins = lowerIsBetter ? valueA < valueB : valueA > valueB
  const bWins = lowerIsBetter ? valueB < valueA : valueB > valueA

  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "1fr auto 1fr",
        alignItems: "center",
        gap: 10,
        padding: "8px 0",
        borderBottom: "1px solid var(--primary-10)",
      }}
    >
      {/* Slot A value */}
      <div
        style={{
          textAlign: "right",
          display: "flex",
          alignItems: "center",
          justifyContent: "flex-end",
          gap: 4,
        }}
      >
        <span
          style={{
            fontFamily: "'Fraunces', Georgia, serif",
            fontSize: 17,
            fontWeight: 300,
            color: aWins ? "var(--dark)" : "var(--mid)",
          }}
        >
          {valueA.toFixed(3)}
        </span>
        {aWins && (
          <span style={{ fontSize: 9, color: "#27B97C", fontWeight: 700 }}>▲</span>
        )}
      </div>

      {/* Metric label */}
      <div
        style={{
          fontFamily: "var(--fb)",
          fontSize: 8,
          fontWeight: 700,
          letterSpacing: "2px",
          textTransform: "uppercase",
          color: "var(--mid)",
          textAlign: "center",
          minWidth: 70,
        }}
      >
        {label}
        {probA != null && (
          <div
            title="Share of simulated scenarios (same team draws for both) in which A beats B"
            style={{
              marginTop: 3,
              fontSize: 9,
              letterSpacing: "0.5px",
              textTransform: "none",
              fontWeight: 500,
              color: "var(--dark)",
            }}
          >
            P(A better) {(probA * 100).toFixed(0)}%
          </div>
        )}
      </div>

      {/* Slot B value */}
      <div
        style={{
          textAlign: "left",
          display: "flex",
          alignItems: "center",
          gap: 4,
        }}
      >
        {bWins && (
          <span style={{ fontSize: 9, color: "#27B97C", fontWeight: 700 }}>▲</span>
        )}
        <span
          style={{
            fontFamily: "'Fraunces', Georgia, serif",
            fontSize: 17,
            fontWeight: 300,
            color: bWins ? "var(--dark)" : "var(--mid)",
          }}
        >
          {valueB.toFixed(3)}
        </span>
      </div>
    </div>
  )
}

export function ComparisonPanel({
  slotA,
  slotB,
  nameA,
  nameB,
  comparison,
  comparisonPending = false,
}: Props) {
  const p = (metric: ComparedMetric) =>
    probABetter(comparison, slotA.candidate_id, slotB.candidate_id, metric)

  return (
    <div
      data-testid="comparison-panel"
      style={{
        backgroundColor: "#ffffff",
        borderRadius: 12,
        boxShadow: "0 1px 6px rgba(0,51,102,0.09)",
        overflow: "hidden",
      }}
    >
      {/* Dual-color accent bar */}
      <div style={{ display: "flex", height: 3 }}>
        <div style={{ flex: 1, backgroundColor: "var(--gold)" }} />
        <div style={{ flex: 1, backgroundColor: "var(--primary-60)" }} />
      </div>

      <div style={{ padding: "18px 20px" }}>
        {/* Header */}
        <div
          style={{
            fontFamily: "var(--fb)",
            fontSize: 9,
            fontWeight: 700,
            letterSpacing: "3px",
            textTransform: "uppercase",
            color: "var(--mid)",
            marginBottom: 16,
            display: "flex",
            alignItems: "center",
            gap: 8,
          }}
        >
          <div style={{ width: 24, height: 1, backgroundColor: "var(--gold)" }} />
          Head-to-head
        </div>

        {/* Column headers */}
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "1fr auto 1fr",
            gap: 10,
            marginBottom: 4,
          }}
        >
          <div
            style={{
              textAlign: "right",
              fontFamily: "var(--fb)",
              fontSize: 9,
              fontWeight: 700,
              letterSpacing: "2px",
              textTransform: "uppercase",
              color: "var(--gold)",
            }}
          >
            {nameA ?? "Candidate A"}
          </div>
          <div style={{ minWidth: 70 }} />
          <div
            style={{
              textAlign: "left",
              fontFamily: "var(--fb)",
              fontSize: 9,
              fontWeight: 700,
              letterSpacing: "2px",
              textTransform: "uppercase",
              color: "var(--primary-60)",
            }}
          >
            {nameB ?? "Candidate B"}
          </div>
        </div>

        {/* Ring charts side by side */}
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "1fr 1fr",
            gap: 12,
            marginBottom: 16,
          }}
        >
          <div style={{ display: "flex", justifyContent: "flex-end" }}>
            <CentralityRingChart
              distribution={slotA.closeness_centrality}
              size={90}
              slot="A"
            />
          </div>
          <div style={{ display: "flex", justifyContent: "flex-start" }}>
            <CentralityRingChart
              distribution={slotB.closeness_centrality}
              size={90}
              slot="B"
            />
          </div>
        </div>

        {/* Metric comparison rows */}
        <MetricRow
          label="Closeness"
          valueA={slotA.closeness_centrality.mean}
          valueB={slotB.closeness_centrality.mean}
          probA={p("closeness_centrality")}
        />
        <MetricRow
          label="TTV (wks)"
          valueA={slotA.time_to_value_weeks.mean}
          valueB={slotB.time_to_value_weeks.mean}
          lowerIsBetter
          probA={p("time_to_value_weeks")}
        />
        <MetricRow
          label="Silo risk"
          valueA={slotA.silo_risk_score.mean}
          valueB={slotB.silo_risk_score.mean}
          lowerIsBetter
          probA={p("silo_risk_score")}
        />
        <MetricRow
          label="Betweenness Δ"
          valueA={slotA.betweenness_delta.mean}
          valueB={slotB.betweenness_delta.mean}
          lowerIsBetter
          probA={p("betweenness_delta")}
        />

        {/* ADR-010 brokerage and diffusion (engine ≥ 2.3.0) */}
        {slotA.constraint && slotB.constraint && (
          <MetricRow
            label="Constraint"
            valueA={slotA.constraint.mean}
            valueB={slotB.constraint.mean}
            lowerIsBetter
            probA={p("constraint")}
          />
        )}
        {slotA.modularity_delta && slotB.modularity_delta && (
          <MetricRow
            label="Modularity Δ"
            valueA={slotA.modularity_delta.mean}
            valueB={slotB.modularity_delta.mean}
            lowerIsBetter
            probA={p("modularity_delta")}
          />
        )}
        {slotA.current_flow_closeness && slotB.current_flow_closeness && (
          <MetricRow
            label="Flow closeness"
            valueA={slotA.current_flow_closeness.mean}
            valueB={slotB.current_flow_closeness.mean}
            probA={p("current_flow_closeness")}
          />
        )}
        {slotA.congruence_coverage && slotB.congruence_coverage && (
          <MetricRow
            label="Gaps brokered"
            valueA={slotA.congruence_coverage.mean}
            valueB={slotB.congruence_coverage.mean}
            probA={p("congruence_coverage")}
          />
        )}

        {/* Paired-comparison footnote */}
        <div
          data-testid="comparison-footnote"
          style={{
            fontFamily: "var(--fb)",
            fontSize: 10,
            color: "var(--mid)",
            marginTop: 10,
            lineHeight: 1.4,
          }}
        >
          {comparison
            ? `P(A better) from ${comparison.n_iterations} paired scenarios: both candidates ` +
              "joined the same simulated team. Betweenness Δ: lower means fewer new bottlenecks; " +
              "constraint and modularity Δ: lower means the candidate bridges groups."
            : comparisonPending
              ? "Computing paired probabilities…"
              : "Means from independent runs. Lower betweenness Δ means fewer new bottlenecks."}
        </div>
      </div>
    </div>
  )
}
