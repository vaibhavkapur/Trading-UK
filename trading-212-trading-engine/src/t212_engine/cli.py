"""Command-line interface for the Trading 212 Demo Trading Engine."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from t212_engine.service import Trading212EngineService


def _default_config_path() -> Path:
    return Path(__file__).resolve().parents[2] / "configs" / "default.json"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="t212-engine",
        description="Trading 212 Demo-Only Retail Equity/ETF Trading & Reconciliation Engine",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=_default_config_path(),
        help="Path to engine JSON config (defaults to configs/default.json in offline mode).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("capabilities", help="Print supported and unsupported Trading 212 API capabilities.")
    sub.add_parser("instruments", help="List cached Trading 212 instruments and exchanges.")
    sub.add_parser("portfolio", help="Display portfolio holdings, valuations, and active orders.")
    sub.add_parser("reconcile", help="Run exact Decimal cash and position reconciliation.")
    sub.add_parser("history", help="Display historical orders, dividends, and cash transactions.")
    sub.add_parser("demo", help="Run the full offline demonstration scenario (order, poll, cancel, ambiguity recovery, reconcile).")

    order_p = sub.add_parser("order", help="Submit a validated demo equity/ETF order.")
    order_p.add_argument("--ticker", required=True)
    order_p.add_argument("--side", choices=["BUY", "SELL"], required=True)
    order_p.add_argument("--type", dest="order_type", choices=["MARKET", "LIMIT", "STOP", "STOP_LIMIT"], required=True)
    order_p.add_argument("--quantity", required=True)
    order_p.add_argument("--limit-price", default=None)
    order_p.add_argument("--stop-price", default=None)
    order_p.add_argument("--time-validity", choices=["DAY", "GOOD_TILL_CANCEL"], default="DAY")
    order_p.add_argument("--correlation-id", default=None)

    cancel_p = sub.add_parser("cancel", help="Cancel an active demo order by broker ID.")
    cancel_p.add_argument("order_id", type=int)

    return parser


def run_offline_demo(
    config_path: Path,
    *,
    export_audit_path: Optional[Path] = None,
) -> dict:
    """Execute the end-to-end offline demonstration workflow with zero secrets."""
    service = Trading212EngineService.from_config_file(
        config_path,
        sleeper=lambda _: None,  # deterministic non-blocking waits for rate-limit demo
    )
    try:
        # 1. Load instrument/exchange catalogue & initial poll
        instruments = service.list_instruments()
        initial_poll = service.poll_once(force=True)
        initial_recon = service.reconcile_cash()

        # 2. Place a fractional GBX equity market order (AstraZeneca PLC — quoted in pence GBX)
        market_buy = service.submit_order(
            ticker="AZNl_EQ",
            side="BUY",
            order_type="MARKET",
            quantity="2.5",
            correlation_id="demo-market-buy-azn",
        )

        # 3. Place a GBP ETF limit order (Vanguard S&P 500 UCITS ETF)
        limit_buy = service.submit_order(
            ticker="VUAGl_EQ",
            side="BUY",
            order_type="LIMIT",
            quantity="4",
            limit_price="84.00",
            time_validity="GOOD_TILL_CANCEL",
            correlation_id="demo-limit-buy-vuag",
        )

        # 4. Simulate 429 rate-limit response on portfolio polling -> bounded retry succeeds
        assert service.offline_broker is not None
        service.offline_broker.inject_fault(
            "GET",
            "/api/v0/equity/portfolio",
            {"type": "http_429", "retry_after": 1, "reset_in": 1},
        )
        post_trade_poll = service.poll_once(force=True)

        # 5. Simulate ambiguous HTTP timeout AFTER broker accepts a limit order ->
        #    reconciliation finds the order and prevents a duplicate POST!
        service.offline_broker.inject_fault(
            "POST",
            "/api/v0/equity/orders/limit",
            {"type": "timeout_after_accept"},
        )
        ambiguous_recovery = service.submit_order(
            ticker="VWRPl_EQ",
            side="BUY",
            order_type="LIMIT",
            quantity="3",
            limit_price="101.50",
            time_validity="DAY",
            correlation_id="demo-timeout-reconcile",
        )

        # 6. Cancel the newly placed VUAG limit order and verify blocked cash is released
        assert limit_buy.broker_order is not None
        cancel_res = service.cancel_order(
            limit_buy.broker_order.order_id,
            correlation_id="demo-cancel-vuag",
        )

        # 7. Final portfolio summary, trade history, cash reconciliation, and audit export
        portfolio = service.get_portfolio_summary()
        history = service.get_trade_history()
        final_recon = service.reconcile_cash()

        audit_export_info = None
        if export_audit_path is not None:
            audit_export_info = service.export_audit_records(export_audit_path)

        return {
            "mode": service.config.mode,
            "config_version": service.config.config_version,
            "catalogue_instruments": len(instruments),
            "initial_free_cash_gbp": str(initial_poll.cash.free) if initial_poll.cash else None,
            "initial_reconciled": initial_recon.is_reconciled,
            "market_buy_azn_gbx": market_buy.to_dict(),
            "limit_buy_vuag_gbp": limit_buy.to_dict(),
            "rate_limit_waits_recorded": service.rate_limiter.total_waits,
            "post_trade_positions_count": len(post_trade_poll.positions or []),
            "ambiguous_timeout_recovery": ambiguous_recovery.to_dict(),
            "cancel_vuag_limit": cancel_res.to_dict(),
            "final_portfolio": portfolio.to_dict(),
            "final_cash_reconciliation": final_recon.to_dict(),
            "trade_history_summary": {
                "filled_order_count": history.filled_order_count,
                "cancelled_order_count": history.cancelled_order_count,
                "total_buy_notional": str(history.total_buy_notional),
                "total_taxes_and_fees": str(history.total_taxes_and_fees),
                "total_dividends": str(history.total_dividends),
            },
            "audit_event_count": len(service.journal.list_audit_events()),
            "audit_export": audit_export_info,
        }
    finally:
        service.close()


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "demo":
        result = run_offline_demo(args.config)
        print(json.dumps(result, indent=2))
        return 0

    service = Trading212EngineService.from_config_file(args.config)
    try:
        if args.command == "capabilities":
            output = service.get_capabilities()
        elif args.command == "instruments":
            output = {"instruments": service.list_instruments()}
        elif args.command == "portfolio":
            output = service.get_portfolio_summary().to_dict()
        elif args.command == "reconcile":
            output = service.reconcile_cash().to_dict()
        elif args.command == "history":
            output = service.get_trade_history().to_dict()
        elif args.command == "order":
            output = service.submit_order(
                ticker=args.ticker,
                side=args.side,
                order_type=args.order_type,
                quantity=args.quantity,
                limit_price=args.limit_price,
                stop_price=args.stop_price,
                time_validity=args.time_validity,
                correlation_id=args.correlation_id,
            ).to_dict()
        elif args.command == "cancel":
            output = service.cancel_order(args.order_id).to_dict()
        else:  # pragma: no cover
            parser.error(f"Unknown command: {args.command}")
            return 2
        print(json.dumps(output, indent=2))
        return 0
    finally:
        service.close()


if __name__ == "__main__":
    sys.exit(main())
