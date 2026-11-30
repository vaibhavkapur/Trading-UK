# ADR 0007 — Dev-Only Authentication and Server-Side RBAC

**Status:** accepted · **Date:** 2026-11-29

## Decision
- Fictional identities in `configs/dev-identities.yaml`; HMAC-signed bearer sessions issued by a dev-only
  endpoint and signed with a per-process secret (or `UKT_DEV_AUTH_SECRET`).
- Five human roles (researcher, trader/proposer, approver, risk administrator, reviewer), one `agent` role with
  read-only tool permission only, and an `execution_service` principal that exists only in-process.
- Every mutation checks role permission **and** account scope on the server. The proposer can never approve
  their own proposal; approvals by `agent` or `execution_service` roles are unrepresentable in the contract.

## Consequences
- This is not production authentication: no password, MFA, session revocation or CSRF protection is implemented.
  The API uses bearer headers (not cookies), which is why CSRF does not apply to the demo; a cookie-based
  deployment would need it.
