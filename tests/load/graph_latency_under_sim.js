/**
 * k6 load test (ADR-014): /graph/* latency while simulations run.
 *
 * Two scenarios at once:
 *   - simulations: SIMS virtual users (default 10) post /simulation/run back to back,
 *     each with a fresh seed so the result cache doesn't answer them;
 *   - graph: a constant 5 requests/s on GET /graph/teams/{id} and /graph/metrics/{id}.
 *
 * The acceptance criterion is that /graph/* p95 stays as it is without simulations.
 * Run it once with SIMS=0 for the baseline, then with the default:
 *
 *   k6 run -e SIMS=0 tests/load/graph_latency_under_sim.js     # baseline
 *   k6 run tests/load/graph_latency_under_sim.js                # under load
 *
 * Thresholds (absolute, so a run fails on its own): graph p95 < GRAPH_P95_MS
 * (default 500 ms), and < 1 % failed graph requests.
 *
 * With SIMULATION_EXECUTOR=inline the simulations share the API process and the
 * graph p95 grows with them; with queue they run on the workers.
 */

import http from "k6/http"
import { check } from "k6"

const BASE_URL = __ENV.BASE_URL || "http://localhost:8000"
const TEAM_ID = __ENV.TEAM_ID || "backend-api"
const SIMS = parseInt(__ENV.SIMS || "10", 10)
const DURATION = __ENV.DURATION || "60s"
const GRAPH_P95_MS = __ENV.GRAPH_P95_MS || "500"
const ITERATIONS = parseInt(__ENV.ITERATIONS || "1000", 10)

const scenarios = {
  graph: {
    executor: "constant-arrival-rate",
    rate: 5,
    timeUnit: "1s",
    duration: DURATION,
    preAllocatedVUs: 10,
    maxVUs: 50,
    exec: "graph",
    tags: { kind: "graph" },
  },
}
if (SIMS > 0) {
  scenarios.simulations = {
    executor: "constant-vus",
    vus: SIMS,
    duration: DURATION,
    exec: "simulate",
    tags: { kind: "simulation" },
  }
}

export const options = {
  scenarios,
  thresholds: {
    "http_req_duration{kind:graph}": [`p(95)<${GRAPH_P95_MS}`],
    "http_req_failed{kind:graph}": ["rate<0.01"],
  },
  summaryTrendStats: ["avg", "med", "p(90)", "p(95)", "p(99)", "max"],
}

export function graph() {
  const path = __ITER % 2 === 0 ? `/graph/teams/${TEAM_ID}` : `/graph/metrics/${TEAM_ID}`
  const res = http.get(`${BASE_URL}${path}`, { tags: { name: path.split("/").slice(0, 3).join("/") } })
  check(res, { "graph 200": (r) => r.status === 200 })
}

export function simulate() {
  const body = JSON.stringify({
    team_id: TEAM_ID,
    candidate: {
      id: `load_${__VU}`,
      name: `Load ${__VU}`,
      skills: ["python", "fastapi", "kafka", "postgresql"],
      team_id: TEAM_ID,
    },
    n_iterations: ITERATIONS,
    seed: __VU * 100000 + __ITER,
  })
  const res = http.post(`${BASE_URL}/simulation/run`, body, {
    headers: { "Content-Type": "application/json" },
    timeout: "300s",
  })
  check(res, { "simulation 200": (r) => r.status === 200 })
}
