# `apps/web/` — Next.js 14 frontend

The recruiter UI: team graphs, the candidate simulator, risk and attrition views, admin, and
shareable reports.

```bash
npm ci
npm run dev            # http://localhost:3000; the API URL comes from NEXT_PUBLIC_API_URL (default http://localhost:8000)
npm run lint && npx tsc --noEmit && npm run build
npm test               # vitest
npx playwright test    # E2E (e2e/), starts the dev server itself
```

In Docker Compose the app is served on **http://localhost:3001**. On Windows, restart the `web`
container after editing files.

## Layout

| Path | Contents |
|---|---|
| `app/` | App Router pages: `dashboard`, `teams`, `simulate`, `candidates`, `risk`, `attrition`, `admin`, `report` (public shared report), `info`, `sign-in` |
| `components/graph/` | `TeamGraph` and `ForceGraphInner` (react-force-graph-2d, **client-only**, `ssr: false`, ADR-002), tooltips, snapshot selector |
| `components/simulator/` | Candidate cards and slots, progress, results, A/B comparison, the edge-model "Two views" panel (ADR-012) |
| `components/risk/` | Robustness and congruence panel |
| `components/ui/` | Shared primitives (Nav, Footer, badges) |
| `lib/api/` | Typed API client (`types.ts` mirrors the API models) |
| `lib/store/` | Zustand stores (graph, simulation, candidate) |
| `lib/hooks/` | `useSimulationStream` (SSE), `useEscapeKey` |
| `lib/auth/`, `middleware.ts` | Clerk. Without a valid publishable key the app runs in passthrough mode (local dev and CI) |

## Conventions

- When the API models change, update `lib/api/types.ts` in the same PR.
- Charts follow the palette used in `components/risk/SocioTechnicalPanel.tsx` and offer a table
  view as an accessible alternative.
