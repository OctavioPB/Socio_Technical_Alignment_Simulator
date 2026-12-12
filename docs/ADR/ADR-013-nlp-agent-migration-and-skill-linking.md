# ADR-013 — NLP Agent Migration, Model-Pinning Policy and Taxonomy-Linked Skills

**Date:** 2026-12-12  
**Status:** Proposed  
**Deciders:** Engineering Lead, Data Science Lead  
**Workstream:** WS4 — AI & Machine Learning (step 1 is blocking)  
**Supersedes:** the model decision recorded in CLAUDE.md ("NLP agent model: `claude-sonnet-4-20250514`")

---

## Context

[apps/api/services/nlp_agent.py](../../apps/api/services/nlp_agent.py) pins
`_MODEL = "claude-sonnet-4-20250514"` and forces
`tool_choice={"type": "tool", "name": "extract_candidate_profile"}`.

**Candidate extraction is down.** Per Anthropic's changelog, that model was retired on
2026-06-15 and requests to it return errors. The research also reports that current models reject
a forced `tool_choice` and favour structured outputs. Verify that behaviour against the current
API docs during implementation.

Skill matching downstream is exact-string set intersection against a flat
`apps/api/data/skill_taxonomy.json`. "postgres" and "postgresql" don't match, and neither do
"react" and "react.js". Matching therefore feeds noise into the edge predictor (ADR-012) and into
the skill-gap coverage.

The literature converges on a two-stage approach: the LLM extracts skill spans with evidence, then
retrieval plus re-ranking links them to a taxonomy (ESCO, O*NET or Lightcast). It is far from
solved: the best end-to-end pipeline in one 2026 study scored 0.56. That makes STAS's own
evaluation set mandatory.

## Decision

### Step 1 — Restore service (blocking)

1. Migrate to a current model, with the ID read from config (`NLP_MODEL_ID`) and not hardcoded.
2. Replace forced tool use with **structured outputs**: `client.messages.parse()` with the
   `CandidateProfile` Pydantic model, or `strict: true` tools with `tool_choice: auto`.
   Handle `stop_reason == "refusal"` and schema-validation failures explicitly (HTTP 422 with a
   reason, never a 500).
3. **Model-pinning policy:**
   - pin a dated model ID;
   - subscribe to Anthropic deprecation notices;
   - run a scheduled CI job (weekly, in `security.yml`) that makes one tiny call with the pinned
     model and fails loudly if it errors.

   CLAUDE.md is updated in the same PR.

### Step 2 — Cost and throughput

4. **Prompt caching** for the system prompt and taxonomy block.
5. **Message Batches API** (≈50 % cheaper) for the `candidate_profile_extraction` Airflow DAG.
   Interactive `/candidates/extract` stays synchronous.

### Step 3 — Taxonomy-linked skills

6. **Two-stage extraction:**
   - the LLM returns `{span, evidence_quote, proficiency_hint}`;
   - a linker embeds each span, retrieves the top-k entries from an **ESCO**-based taxonomy (with
     STAS's tech-specific extensions), and the LLM re-ranks them.

   Canonical `(:Skill {esco_uri})` nodes are stored with a **Neo4j vector index** on their
   embeddings.
7. **Soft overlap** (cosine similarity, or hierarchical distance in the taxonomy) replaces `set &`
   in `_compute_candidate_edges` / ADR-012 features and in `_skill_gap_coverage`.
8. **Evidence from code:** extend `_fetch_github_context` with language and API histograms
   (inspired by Skill Space / World of Code) as independent evidence against self-declared skills.

### Step 4 — Evaluation

9. A **gold set of 100–200 annotated profiles** (synthetic or consented, no real candidates'
   PII in the repo). It feeds an eval job in CI on prompt or model changes, measuring:
   - span F1;
   - linking accuracy@k;
   - the rate of skills extracted without evidence.

   It also runs **counterfactual CV tests** (names and gendered or ethnic markers swapped) that
   must produce equivalent profiles (ADR-018).

## Explainer (later)

A bounded `apps/api/services/explainer.py` uses tool use over `get_simulation_result` and
`get_skill_gaps` to draft a plain-language rationale for recruiters. Citations cannot be combined
with structured output format in one request, so it uses two calls. The output is labelled as
AI-generated and stored in the decision log.

## Alternatives Considered

| Option | Rejected because |
|---|---|
| Just swap the model ID | Doesn't remove the forced tool_choice; the next retirement breaks it again |
| O*NET only | US-centric occupational focus; ESCO has a multilingual skills pillar (useful for ES/EN) |
| Fine-tuned extractor | No labelled data; the gold set comes first |

## Consequences

- New config variables: `NLP_MODEL_ID`, `EMBEDDING_MODEL_ID`. Re-extraction of cached profiles
  after migration.
- Check data retention / zero-data-retention eligibility before sending CVs and GitHub content to
  any API (ADR-016).

## Acceptance Criteria

- [ ] `/candidates/extract` works against the live API (smoke test in CI with a real key, on
      schedule only).
- [ ] Weekly model-liveness job in place.
- [ ] Gold-set eval in CI: span F1 and accuracy@5 reported; regression threshold set after the
      first baseline.
- [ ] Counterfactual-CV test passes.
