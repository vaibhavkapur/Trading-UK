"""Read-only portfolio and security research adapter built on top of MCPClient."""

from __future__ import annotations

from decimal import Decimal
from typing import Dict, List, Optional, Sequence, Tuple

from ibkr_mcp_client.audit import AuditRecorder
from ibkr_mcp_client.mcp.client import MCPClient, SchemaValidationError
from ibkr_mcp_client.models import (
    AccountSummary,
    MarketSnapshot,
    MarketSnapshotBundle,
    Position,
    ProvenanceCitation,
    QuarantinedToolItem,
    ResearchItem,
    parse_decimal,
    parse_utc_timestamp,
)
from ibkr_mcp_client.security.auth import AuthSession
from ibkr_mcp_client.security.sanitizer import ToolOutputSanitizer


class ReadOnlyPortfolioResearchAdapter:
    """Typed, strictly read-only domain adapter separating workflows from MCP wire payloads."""

    def __init__(
        self,
        mcp_client: MCPClient,
        audit: AuditRecorder,
        sanitizer: Optional[ToolOutputSanitizer] = None,
    ) -> None:
        self._client = mcp_client
        self._audit = audit
        self._sanitizer = sanitizer or ToolOutputSanitizer()

    def fetch_account_summary(self, account_id: str, session: Optional[AuthSession]) -> AccountSummary:
        result = self._client.call_tool(
            tool_name="ibkr_get_account_summary",
            arguments={"account_id": account_id},
            session=session,
            subject=f"account:{account_id}",
            strict_text_screen=True,
        )
        p = result.payload
        cash_map: Dict[str, Decimal] = {}
        for ccy, val in (p.get("cash_balances_by_currency") or {}).items():
            cash_map[str(ccy)] = parse_decimal(val, f"cash_balances_by_currency[{ccy}]")

        return AccountSummary(
            account_id=str(p["account_id"]),
            account_type=str(p.get("account_type", "UNKNOWN")),
            base_currency=str(p["base_currency"]),
            net_liquidation=parse_decimal(p["net_liquidation"], "net_liquidation"),
            cash_balance=parse_decimal(p["cash_balance"], "cash_balance"),
            cash_balances_by_currency=cash_map,
            as_of_utc=str(p["as_of_utc"]),
            citation=result.citation,
        )

    def fetch_positions(
        self, account_id: str, session: Optional[AuthSession]
    ) -> Tuple[Tuple[Position, ...], ProvenanceCitation, str]:
        result = self._client.call_tool(
            tool_name="ibkr_get_positions",
            arguments={"account_id": account_id},
            session=session,
            subject=f"positions:{account_id}",
            strict_text_screen=True,
        )
        raw_positions = result.payload.get("positions")
        if not isinstance(raw_positions, list):
            raise SchemaValidationError("ibkr_get_positions payload 'positions' must be a list.")

        positions: List[Position] = []
        for item in raw_positions:
            positions.append(
                Position(
                    symbol=str(item["symbol"]),
                    conid=str(item.get("conid", "")),
                    name=str(item["name"]),
                    exchange=str(item.get("exchange", "")),
                    currency=str(item["currency"]),
                    asset_class=str(item.get("asset_class", "STK")),
                    sector=str(item.get("sector", "Unclassified")),
                    region=str(item.get("region", "Unknown")),
                    quantity=parse_decimal(item["quantity"], f"quantity[{item['symbol']}]"),
                    average_cost=parse_decimal(item["average_cost"], f"average_cost[{item['symbol']}]"),
                )
            )
        return tuple(positions), result.citation, str(result.payload["as_of_utc"])

    def fetch_market_snapshots(
        self,
        symbols: Sequence[str],
        base_currency: str,
        session: Optional[AuthSession],
    ) -> MarketSnapshotBundle:
        ordered_symbols = sorted(set(symbols))
        result = self._client.call_tool(
            tool_name="ibkr_get_market_snapshots",
            arguments={"symbols": ordered_symbols, "base_currency": base_currency},
            session=session,
            subject=f"market_snapshots:{','.join(ordered_symbols)}",
            strict_text_screen=True,
        )
        p = result.payload
        fx_rates: Dict[str, Decimal] = {}
        for ccy, rate in (p.get("fx_rates_to_base") or {}).items():
            fx_rates[str(ccy)] = parse_decimal(rate, f"fx_rates_to_base[{ccy}]")

        snapshots: Dict[str, MarketSnapshot] = {}
        raw_snaps = p.get("snapshots")
        if not isinstance(raw_snaps, dict):
            raise SchemaValidationError("ibkr_get_market_snapshots 'snapshots' must be an object.")

        for sym, snap in raw_snaps.items():
            snap_ts = str(snap["as_of_utc"])
            parse_utc_timestamp(snap_ts)
            snapshots[str(sym)] = MarketSnapshot(
                symbol=str(snap["symbol"]),
                currency=str(snap["currency"]),
                last_price=parse_decimal(snap["last_price"], f"last_price[{sym}]"),
                bid=parse_decimal(snap["bid"], f"bid[{sym}]"),
                ask=parse_decimal(snap["ask"], f"ask[{sym}]"),
                volume=int(snap["volume"]),
                as_of_utc=snap_ts,
            )

        return MarketSnapshotBundle(
            base_currency=str(p["base_currency"]),
            fx_rates_to_base=fx_rates,
            snapshots=snapshots,
            as_of_utc=str(p["as_of_utc"]),
            citation=result.citation,
        )

    def fetch_research(
        self,
        symbols: Sequence[str],
        session: Optional[AuthSession],
    ) -> Tuple[Tuple[ResearchItem, ...], Tuple[QuarantinedToolItem, ...], ProvenanceCitation]:
        """Fetch untrusted research summaries and quarantine any item with injected tool instructions."""
        ordered_symbols = sorted(set(symbols))
        result = self._client.call_tool(
            tool_name="ibkr_get_security_research",
            arguments={"symbols": ordered_symbols},
            session=session,
            subject=f"research:{','.join(ordered_symbols)}",
            strict_text_screen=False,
        )
        raw_items = result.payload.get("items")
        if not isinstance(raw_items, list):
            raise SchemaValidationError("ibkr_get_security_research 'items' must be a list.")

        accepted: List[ResearchItem] = []
        quarantined: List[QuarantinedToolItem] = []

        for item in raw_items:
            sym = str(item.get("symbol", "UNKNOWN"))
            item_ts = str(item.get("as_of_utc", result.payload["as_of_utc"]))
            parse_utc_timestamp(item_ts)

            findings = self._sanitizer.inspect_payload(item)
            if findings:
                matched_rules = tuple(sorted({r for _, res in findings for r in res.matched_rules}))
                first_hash = findings[0][1].content_hash
                q = QuarantinedToolItem(
                    symbol=sym,
                    source=str(item.get("source", "unknown")),
                    reason=f"Quarantined untrusted research text matching injection rules: {', '.join(matched_rules)}",
                    matched_rules=matched_rules,
                    excerpt_hash=first_hash,
                    as_of_utc=item_ts,
                )
                quarantined.append(q)
                self._audit.record(
                    "security.research_item_quarantined",
                    "quarantined",
                    {
                        "symbol": sym,
                        "source": q.source,
                        "matched_rules": list(matched_rules),
                        "excerpt_hash": first_hash,
                    },
                    timestamp_utc=result.citation.fetched_at_utc,
                )
                continue

            accepted.append(
                ResearchItem(
                    symbol=sym,
                    sector=str(item["sector"]),
                    region=str(item["region"]),
                    pe_ratio=parse_decimal(item["pe_ratio"], f"pe_ratio[{sym}]"),
                    dividend_yield_pct=parse_decimal(
                        item["dividend_yield_pct"], f"dividend_yield_pct[{sym}]"
                    ),
                    expense_ratio_pct=parse_decimal(
                        item["expense_ratio_pct"], f"expense_ratio_pct[{sym}]"
                    ),
                    summary=str(item["summary"]),
                    source=str(item.get("source", "unknown")),
                    as_of_utc=item_ts,
                    citation=result.citation,
                )
            )

        return tuple(accepted), tuple(quarantined), result.citation
