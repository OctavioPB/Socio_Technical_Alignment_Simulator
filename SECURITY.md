# Security policy

## Reporting a vulnerability

Please **do not open a public issue** for security problems.

Report them privately through GitHub. On the repository page, open
**Security → Report a vulnerability** (private vulnerability reporting). Include:

- what an attacker can do, and under which role or tenant;
- the steps to reproduce it, or a proof of concept;
- the affected commit or version.

You will get an acknowledgement within 5 working days. We disclose a fix once it is released.

## Scope

STAS processes workplace telemetry and candidate profiles, which are personal data. These
reports are in scope and especially welcome:

- **Tenant isolation:** any way to read or infer another organisation's teams, engineers,
  simulations or reports (ADR-005).
- **Authorization:** routes reachable without authentication or without the required role.
- **Webhooks:** forging or replaying GitHub, Slack or Jira webhooks past the HMAC check.
- **Injection:** Cypher, prompt injection into the candidate-extraction agent that changes
  scores, or log injection.
- **Exposure:** personal data or secrets in logs, metrics, error messages or shared reports.

Out of scope: findings that need a compromised admin account, denial of service by volume, and
the development defaults in `docker-compose.yml` and `.env.example`, which are documented as
non-production.

## Supported versions

Only the latest `master` receives security fixes.
