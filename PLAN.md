# Trading UK implementation plan

30 independent implementation plans and one flagship integration plan in one flat repository with a folder for each project. All projects default to offline synthetic fixtures or authorised demo/SIM access. No live trading is enabled.

## Project index

| # | Project | Plan |
|---:|---|---|
| 1 | Interactive Brokers Trading Engine | [plan.md](interactive-brokers-trading-engine/plan.md) |
| 2 | Trading 212 Trading Engine | [plan.md](trading-212-trading-engine/plan.md) |
| 3 | IG Algorithmic Trading Engine | [plan.md](ig-algorithmic-trading-engine/plan.md) |
| 4 | Saxo Multi-Asset Trading Engine | [plan.md](saxo-multi-asset-trading-engine/plan.md) |
| 5 | OANDA Forex Trading Engine | [plan.md](oanda-forex-trading-engine/plan.md) |
| 6 | Unified UK Broker Gateway | [plan.md](unified-uk-broker-gateway/plan.md) |
| 7 | Interactive Brokers MCP Integration | [plan.md](interactive-brokers-mcp-integration/plan.md) |
| 8 | Trading 212 MCP Server | [plan.md](trading-212-mcp-server/plan.md) |
| 9 | IG MCP Server | [plan.md](ig-mcp-server/plan.md) |
| 10 | Saxo MCP Server | [plan.md](saxo-mcp-server/plan.md) |
| 11 | OANDA MCP Server | [plan.md](oanda-mcp-server/plan.md) |
| 12 | Multi-Broker Agentic Trading Platform | [plan.md](multi-broker-agentic-trading-platform/plan.md) |
| 13 | AI Portfolio Management Agent | [plan.md](ai-portfolio-management-agent/plan.md) |
| 14 | Multi-Agent Investment Research System | [plan.md](multi-agent-investment-research-system/plan.md) |
| 15 | AI Trading Compliance Agent | [plan.md](ai-trading-compliance-agent/plan.md) |
| 16 | FTSE 100 Quantitative Trading Engine | [plan.md](ftse-100-quantitative-trading-engine/plan.md) |
| 17 | FTSE 250 Statistical Arbitrage Engine | [plan.md](ftse-250-statistical-arbitrage-engine/plan.md) |
| 18 | UK Equity Market Scanner | [plan.md](uk-equity-market-scanner/plan.md) |
| 19 | European Cross-Exchange Arbitrage Simulator | [plan.md](european-cross-exchange-arbitrage-simulator/plan.md) |
| 20 | UK Government Bond Analytics Engine | [plan.md](uk-government-bond-analytics-engine/plan.md) |
| 21 | GBP Foreign Exchange Trading Engine | [plan.md](gbp-foreign-exchange-trading-engine/plan.md) |
| 22 | European Options Pricing Engine | [plan.md](european-options-pricing-engine/plan.md) |
| 23 | London Metals Trading Simulator | [plan.md](london-metals-trading-simulator/plan.md) |
| 24 | Global Multi-Currency Portfolio Engine | [plan.md](global-multi-currency-portfolio-engine/plan.md) |
| 25 | FIX Protocol Order Execution Gateway | [plan.md](fix-protocol-order-execution-gateway/plan.md) |
| 26 | Institutional Transaction Cost Analysis Platform | [plan.md](institutional-transaction-cost-analysis-platform/plan.md) |
| 27 | FCA-Oriented Algorithmic Trading Control Engine | [plan.md](fca-algorithmic-trading-control-engine/plan.md) |
| 28 | Hedge Fund Portfolio Risk Management System | [plan.md](hedge-fund-portfolio-risk-management-system/plan.md) |
| 29 | Multi-Asset Smart Order Router | [plan.md](multi-asset-smart-order-router/plan.md) |
| 30 | Institutional Market Surveillance Engine | [plan.md](institutional-market-surveillance-engine/plan.md) |
| 31 | UK Agentic & Institutional Trading Platform (flagship integration of projects 1–30) | [plan.md](uk-agentic-institutional-trading-platform/plan.md) |

## Recommended implementation order

1. Broker adapters (1–5), then unified gateway (6).
2. MCP integrations (7–11), then platform (12) and agents (13–15).
3. Market research and pricing (16–24), with currency accounting (24) reusable earlier.
4. Institutional systems (25–30), beginning with FIX (25) and controls (27).
5. Flagship integration (31), after the thirty standalone projects: shared contracts and the safety-critical vertical slice first, agents and terminal second, extended markets last.

Each of the 30 standalone plans is independently runnable with synthetic mocks; the flagship calls the standalone projects through adapters and does not modify them. Account eligibility, data licensing, and any regulatory applicability must be checked before external integration.
