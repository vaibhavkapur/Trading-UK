# Trading UK

Thirty projects explore how orders, quotes, positions, risk controls, and analytics move through UK and European trading systems. The demos run offline on synthetic LSE, UK Gilt, GBP FX, LME, and European venue fixtures and model workflows across Interactive Brokers, Trading 212, IG, Saxo, and OANDA (24 projects in Python, 4 in TypeScript on Node.js, and 2 in Rust). No live trading is enabled. Each project can be run from its own directory. A thirty-first project, the [UK Agentic & Institutional Trading Platform](uk-agentic-institutional-trading-platform/), integrates all thirty into one offline, approval-gated paper-trading workflow with a web terminal.

## Getting started

Start with the UK Government Bond Analytics Engine. Its offline demo uses Python 3.9 or later with zero external dependencies to price conventional UK Gilts under DMO Act/Act ICMA and T+1 London settlement conventions, construct a GBP nominal zero curve, and evaluate curve stress scenarios.

```bash
git clone https://github.com/vaibhavkapur/Trading-UK.git
cd Trading-UK/uk-government-bond-analytics-engine
./scripts/run_demo.sh
./scripts/run_tests.sh
```

The demo values a synthetic £9,000,000 three-gilt ladder (`UKT 4.125% 22/07/2028`, `UKT 4.500% 07/09/2036`, and `UKT 4.750% 22/10/2056`) at £8,971,970.73 dirty value with £6,892.17 portfolio DV01, prices ±25 bp parallel shifts (+£174,528.77 and −£168,141.79), verifies five reference benchmarks, and explicitly rejects an index-linked gilt. Inspect the [portfolio fixture](uk-government-bond-analytics-engine/fixtures/portfolio_positions.json) and [reference benchmarks](uk-government-bond-analytics-engine/fixtures/quantlib_reference_benchmarks.json).

## Projects

### Flagship integration

- [UK Agentic & Institutional Trading Platform](uk-agentic-institutional-trading-platform/) — Offline paper-trading workflow that calls the thirty projects below through adapters (Python imports, bounded Rust subprocesses, read-only MCP stdio clients): bounded agent research, portfolio construction, a deterministic policy gate, hash-bound independent human approval, simulated routing and execution, GBP-base accounting, TCA, surveillance, and a hash-chained audit trail, with a 14-module web terminal.

```bash
cd Trading-UK/uk-agentic-institutional-trading-platform
./scripts/run_demo.sh
./scripts/run_tests.sh
```

Unlike the standalone projects, the flagship installs locked dependencies on first run (Python 3.9+, Node 20, and a Rust toolchain). Its integrations are fixture-verified only: real sibling code on synthetic fixtures, never broker or venue connectivity. The [integration inventory](uk-agentic-institutional-trading-platform/docs/integration_inventory.md) and [verification report](uk-agentic-institutional-trading-platform/reports/verification-report.json) record what was and was not verified.

### Brokerage and execution

- [Interactive Brokers Trading Engine](interactive-brokers-trading-engine/) — Event-driven execution adapter for UK LSE equities (`GBX` quoting to `GBP` settlement), order reconciliation, and paper-simulator replay.
- [Trading 212 Trading Engine](trading-212-trading-engine/) — Retail UK equity and UCITS ETF order engine with rate-limit-aware polling, portfolio and cash reconciliation, and demo-only endpoint allowlisting.
- [IG Algorithmic Trading Engine](ig-algorithmic-trading-engine/) — Demo-only execution service for IG CFDs and spread bets with instrument-specific exposure modeling, margin checks, and streaming recovery.
- [Saxo Multi-Asset Trading Engine](saxo-multi-asset-trading-engine/) — SIM-only Saxo OpenAPI multi-asset order, streaming, and portfolio reconciliation adapter with strict live-host blocking.
- [OANDA Forex Trading Engine](oanda-forex-trading-engine/) — Practice-only OANDA v20 FX order and portfolio engine with NDJSON transaction-stream reconciliation, netting and hedging account models, and financing P&L replay.
- [Unified UK Broker Gateway](unified-uk-broker-gateway/) — Normalized execution, capability negotiation, order reconciliation, and portfolio interface spanning Interactive Brokers, Trading 212, IG, Saxo, and OANDA adapters.

### MCP servers and agentic trading

- [Interactive Brokers MCP Integration](interactive-brokers-mcp-integration/) — Read-only portfolio analytics, security research, and local paper-only rebalance proposal workflow designed for Interactive Brokers MCP tools.
- [Trading 212 MCP Server](trading-212-mcp-server/) — TypeScript MCP server wrapping the Trading 212 demo API for read-only account inspection and human-approved paper order proposals.
- [IG MCP Server](ig-mcp-server/) — TypeScript MCP adapter for IG market research and approval-gated demo derivatives proposals with deterministic CFD and spread-bet sizing.
- [Saxo MCP Server](saxo-mcp-server/) — TypeScript MCP server for Saxo SIM multi-asset research, portfolio inspection, and human-approved demo order workflows.
- [OANDA MCP Server](oanda-mcp-server/) — TypeScript MCP adapter for FX analytics, exposure inspection, and a practice-only proposal workflow backed by synthetic fixtures.
- [Multi-Broker Agentic Trading Platform](multi-broker-agentic-trading-platform/) — Deterministic workflow orchestrating read-only MCP research, cross-broker allocation comparison, policy checks, human approval, and simulated execution.
- [AI Portfolio Management Agent](ai-portfolio-management-agent/) — Explainable GBP portfolio analytics and constrained rebalance proposal assistant with deterministic risk controls and scenario reporting.
- [Multi-Agent Investment Research System](multi-agent-investment-research-system/) — Point-in-time UK equity research pipeline separating source retrieval, financial analysis, adversarial prompt-injection defenses, and cited brief generation.
- [AI Trading Compliance Agent](ai-trading-compliance-agent/) — Deterministic pre-trade compliance review assistant that flags policy breaches, maps evidence to UK FCA themes, and enforces fail-closed risk-store checks.

### UK and European markets, pricing, and portfolio analytics

- [FTSE 100 Quantitative Trading Engine](ftse-100-quantitative-trading-engine/) — Point-in-time UK large-cap equity backtesting engine modeling corporate actions, UK SDRT, PTM levy, next-session fills, and walk-forward validation.
- [FTSE 250 Statistical Arbitrage Engine](ftse-250-statistical-arbitrage-engine/) — Mid-cap pairs trading simulator with point-in-time index constituency, training-only cointegration selection, short-borrow costs, and exact decimal accounting.
- [UK Equity Market Scanner](uk-equity-market-scanner/) — Searchable UK equity screening and alert platform with point-in-time fundamentals, quote-freshness guards, and auditable screen outputs.
- [European Cross-Exchange Arbitrage Simulator](european-cross-exchange-arbitrage-simulator/) — Zero-dependency Rust discrete-event simulator modeling dual-listed European equities across fragmented venues with latency sensitivity sweeps.
- [UK Government Bond Analytics Engine](uk-government-bond-analytics-engine/) — Conventional UK Gilt pricing, BoE nominal zero-curve construction, key-rate DV01 profiling, and GBP curve stress-testing engine.
- [GBP Foreign Exchange Trading Engine](gbp-foreign-exchange-trading-engine/) — Offline GBP currency-pair strategy research and execution simulator with regime signals, spread/cost sensitivity, and exposure tracking.
- [European Options Pricing Engine](european-options-pricing-engine/) — Black–Scholes–Merton and Black-76 option pricing, implied-volatility inversion, analytic Greeks, and volatility surface static-arbitrage diagnostics.
- [London Metals Trading Simulator](london-metals-trading-simulator/) — LME-inspired metals forward discrete-event simulator with prompt-date calendar validation, carry spreads, and exact decimal margin accounting.
- [Global Multi-Currency Portfolio Engine](global-multi-currency-portfolio-engine/) — GBP-base multi-currency double-entry ledger with FIFO/average-cost lot accounting, multi-hop FX triangulation, P&L attribution, and custodian tie-out.

### Institutional execution, risk, and surveillance

- [FIX Protocol Order Execution Gateway](fix-protocol-order-execution-gateway/) — Simulated FIX 4.4 order execution gateway with SOH wire framing, XML data-dictionary validation, ACID session persistence, and gap-fill recovery.
- [Institutional Transaction Cost Analysis Platform](institutional-transaction-cost-analysis-platform/) — Perold implementation-shortfall and execution-schedule TCA platform decomposing delay, market-impact, spread, and timing costs with audit reporting.
- [FCA-Oriented Algorithmic Trading Control Engine](fca-algorithmic-trading-control-engine/) — Versioned pre-trade risk control engine implementing atomic exposure reservation, price collars, fail-closed kill switches, and FCA governance mapping.
- [Hedge Fund Portfolio Risk Management System](hedge-fund-portfolio-risk-management-system/) — Multi-asset long/short daily portfolio risk engine in GBP covering VaR, stress scenarios, concentration limits, and missing-FX fail-closed controls.
- [Multi-Asset Smart Order Router](multi-asset-smart-order-router/) — Zero-dependency Rust institutional smart order router comparing venue liquidity, fees, and latency with baseline evaluation analytics.
- [Institutional Market Surveillance Engine](institutional-market-surveillance-engine/) — Deterministic order-lifecycle replay and rolling-window indicator engine generating tamper-evident case packages for human compliance review.

Each project directory includes its own README, architecture notes, and runbook. The [implementation plan](PLAN.md) records the project index and recommended build order.
