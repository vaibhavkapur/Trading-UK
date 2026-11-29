# IBKR Official MCP Compatibility Notes

## 1. Official Server Policy & Non-Impersonation

- This repository is strictly a **client-side workflow** designed to consume Interactive Brokers' official MCP server where the user's account, jurisdiction, and broker permissions entitle them to do so.
- It **does not** re-implement, proxy, or impersonate IBKR's official MCP server.
- `FakeIBKRMCPTransport` is a synthetic, offline-only test double clearly identified in `initialize` (`serverInfo.name = "synthetic-offline-mcp-test-double"`) and used solely for deterministic offline simulation, contract verification, and CI.

## 2. Schema Version Pinning & Expected Drift Handling

Because official broker MCP tool names, JSON schemas, authentication handshakes, and entitlement tiers evolve over time:

- The tool names in `configs/default_offline.json` and `configs/official_readonly_example.json` (`ibkr_get_account_summary`, `ibkr_get_positions`, `ibkr_get_market_snapshots`, `ibkr_get_security_research`) represent **pinned client-side contract names**.
- Before connecting to an authorised official IBKR MCP endpoint, inspect the live `tools/list` output using an authorised read-only session and update the pinned `allowlisted_tools` mapping and `schema_version` in a local, non-committed config override.
- Any unpinned tool name, changed `schemaVersion`, widened input schema, removed `readOnlyHint: true`, or dropped required response field causes `MCPClient` to **fail closed** (`ToolNotAllowedError` or `SchemaValidationError`).

## 3. Authorisation, Eligibility & Data Licensing Caveats

- External IBKR MCP access is optional and subject to Interactive Brokers' current account eligibility, UK/FCA or local jurisdiction rules, market-data subscription agreements, rate quotas, and terms of service.
- Reference starting points:
  - https://www.interactivebrokers.com/support/faq/content/connecting-ibkr-account-ai-platform-1437187133
  - https://modelcontextprotocol.io/
- Even when connected to an authorised account, this client enforces **read-only scopes only** (`portfolio:read`, `marketdata:read`, `research:read`) and refuses sessions carrying order-write or transfer scopes (`orders:write`, `orders:execute`, `funds:transfer`, `account:admin`).
- Live order execution is **not supported and not exposed**. Rebalance proposals remain local paper-only artifacts (`PAPER_PROPOSAL_ONLY`, `PENDING_HUMAN_REVIEW`).

## 4. Python & Optional SDK Compatibility

- **Zero-dependency core:** Runs cleanly on Python `>=3.9` using only the standard library (`decimal`, `json`, `urllib`, `unittest`, `dataclasses`).
- **Optional extras:** `pyproject.toml` declares optional `mcp` (`mcp`, `pydantic`) and `dev` (`pytest`) extras for environments that want to run `pytest` or pair the domain workflows with the official Python MCP SDK.
