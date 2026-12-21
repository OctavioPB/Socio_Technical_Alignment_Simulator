from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Neo4j ─────────────────────────────────────────────────────────────────
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = "changeme_dev"

    # ── Simulation ────────────────────────────────────────────────────────────
    simulation_gds_threshold: int = 200
    # ADR-012 candidate edge model: skill_overlap (legacy, default) | auto | learned |
    # heuristic.  auto = logistic model fitted on the team graph when it has at least
    # simulation_edge_min_train_edges ties, else the calibrated heuristic.
    simulation_edge_model: Literal["skill_overlap", "auto", "learned", "heuristic"] = (
        "skill_overlap"
    )
    simulation_edge_min_train_edges: int = 50
    # ADR-014: where simulations run.  inline = a thread of the API process (default;
    # tests, local dev).  queue = a worker process (`python -m apps.api.worker`) takes
    # jobs from Redis, so simulations don't compete with request handling.
    simulation_executor: Literal["inline", "queue"] = "inline"
    simulation_job_timeout_s: float = 300.0  # the API stops waiting for a queued job
    # ADR-009 collaboration model: decay time constant in days (≤ 0 disables decay)
    # and coefficients of the affinity layers (BLOCKS_TICKET_OF is never affinity).
    graph_decay_tau_days: float = 90.0
    graph_layer_coefficients: dict[str, float] = {"review": 1.0, "help": 1.0, "pair": 2.0}
    # ADR-010: commit-log windows in days.  Congruence uses recent co-change; the
    # truck factor uses all history STAS has when 0.
    congruence_window_days: int = 180
    truck_factor_window_days: int = 0

    # ── Kafka ─────────────────────────────────────────────────────────────────
    kafka_bootstrap_servers: str = "localhost:9092"
    # ADR-011: Confluent-compatible schema registry (Karapace). Empty = embedded schemas.
    schema_registry_url: str = ""

    # ── Redis ─────────────────────────────────────────────────────────────────
    redis_url: str = "redis://localhost:6379"

    # ── Anthropic ─────────────────────────────────────────────────────────────
    anthropic_api_key: str = ""
    # ADR-013 model-pinning policy: change together with CLAUDE.md; the weekly
    # model-liveness job (security.yml) fails when this model stops answering.
    nlp_model_id: str = "claude-opus-5-5"
    nlp_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    # Server-side refusal fallbacks on interactive calls (not available in batches).
    nlp_fallbacks: bool = True

    # ── CORS ──────────────────────────────────────────────────────────────────
    cors_origins: list[str] = ["http://localhost:3000", "http://localhost:3001"]

    # ── Auth (Clerk JWT) ──────────────────────────────────────────────────────
    # Set to your Clerk JWKS URL in prod, e.g.:
    # https://<your-clerk-domain>/.well-known/jwks.json
    # Leave empty to bypass auth validation in dev.
    clerk_jwks_url: str = ""
    # Optional hardening (ADR-005): expected `iss` (your Clerk Frontend API URL) and
    # allowed `azp` origins. Empty = not checked.
    clerk_issuer: str = ""
    clerk_authorized_parties: list[str] = []
    # Role of a user acting outside any Clerk organization (their own tenant).
    auth_personal_role: str = "viewer"

    # ── Rate limiting ─────────────────────────────────────────────────────────
    rate_limit_sim_per_hour: int = 100      # simulation runs per tenant/hour
    rate_limit_extract_per_hour: int = 20   # NLP extractions per tenant/hour

    # ── Observability ─────────────────────────────────────────────────────────
    sentry_dsn: str = ""                    # Sentry DSN; empty = Sentry disabled
    log_level: str = "INFO"
    log_format: str = "json"                # "json" or "text" (text for local dev)
    metrics_enabled: bool = True            # Prometheus /metrics endpoint
    environment: str = "development"        # development | staging | production
    release: str = "0.3.0"                  # matches FastAPI version

    # ── HashiCorp Vault (production secrets) ──────────────────────────────────
    # When vault_addr is set, secrets are loaded from Vault at startup and
    # override any env var values for: neo4j_password, anthropic_api_key,
    # and all *_secret / *_token fields.
    vault_addr: str = ""                    # e.g. https://vault.internal:8200
    vault_token: str = ""                   # Vault token; use Vault Agent in prod
    vault_path: str = "secret/data/stas"   # KV v2 path for STAS secrets


settings = Settings()
