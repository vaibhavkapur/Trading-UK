"""Portfolio reporting (JSON and Markdown) for multi-asset balances, positions, and stream trace."""

from __future__ import annotations

import json
import platform
from pathlib import Path
from typing import Any, Dict, List, Optional

from saxo_engine.application.oms import OrderManagementSystem
from saxo_engine.application.reference_data import ReferenceDataService
from saxo_engine.application.streaming import StreamingSubscriptionManager
from saxo_engine.auth import OAuthTokenManager
from saxo_engine.config import EngineConfig
from saxo_engine.domain.models import ReconciliationReport
from saxo_engine.domain.money import Clock, format_utc_timestamp, utc_now
from saxo_engine.ports.broker import SaxoRestPort


class PortfolioReporter:
    """Generates structured JSON and Markdown portfolio, reconciliation, and stream-recovery reports."""

    def __init__(
        self,
        *,
        config: EngineConfig,
        token_manager: OAuthTokenManager,
        reference_data: ReferenceDataService,
        streaming: StreamingSubscriptionManager,
        oms: OrderManagementSystem,
        rest_port: SaxoRestPort,
        clock: Clock = utc_now,
    ) -> None:
        self._config = config
        self._auth = token_manager
        self._ref = reference_data
        self._streaming = streaming
        self._oms = oms
        self._rest = rest_port
        self._clock = clock

    def build_report(
        self,
        *,
        correlation_id: str,
        reconciliations: List[ReconciliationReport],
        guardrail_events: Optional[List[Dict[str, Any]]] = None,
        elapsed_ms: Optional[float] = None,
    ) -> Dict[str, Any]:
        client = self._ref.get_client(correlation_id=correlation_id)
        accounts = self._ref.list_accounts(refresh=True, correlation_id=correlation_id)

        account_sections: List[Dict[str, Any]] = []
        for acc in accounts:
            balances = self._rest.get_account_balances(acc.account_key, correlation_id=correlation_id)
            positions = self._rest.get_net_positions(acc.account_key, correlation_id=correlation_id)
            orders = self._oms.list_orders(account_key=acc.account_key)
            account_sections.append(
                {
                    "account_key": acc.account_key,
                    "account_id": acc.account_id,
                    "display_name": acc.display_name,
                    "account_type": acc.account_type,
                    "active": acc.active,
                    "allowed_asset_types": [a.value for a in acc.allowed_asset_types],
                    "balances": balances.to_dict(),
                    "positions": [p.to_dict() for p in positions],
                    "orders": [o.to_dict() for o in orders],
                }
            )

        books = [book.to_summary_dict() for book in self._streaming.all_books().values()]
        books.sort(key=lambda b: b["instrument"])

        return {
            "metadata": {
                "config_version": self._config.config_version,
                "environment": self._config.environment,
                "transport_mode": self._config.transport_mode,
                "base_currency": self._config.base_currency,
                "timezone": self._config.timezone,
                "generated_at_utc": format_utc_timestamp(self._clock()),
                "correlation_id": correlation_id,
                "runtime": {
                    "python_version": platform.python_version(),
                    "platform": platform.platform(),
                    "measured_elapsed_ms": round(elapsed_ms, 2) if elapsed_ms is not None else None,
                },
            },
            "auth_lifecycle": self._auth.current_token_metadata,
            "client": {
                "client_key": client.client_key,
                "client_id": client.client_id,
                "name": client.name,
                "jurisdiction": client.jurisdiction,
                "default_currency": client.default_currency,
                "legal_asset_types": [a.value for a in client.legal_asset_types],
            },
            "sim_capabilities": {
                "enabled_asset_types": [a.value for a in self._config.sim_capabilities.enabled_asset_types],
                "disabled_asset_types": [a.value for a in self._config.sim_capabilities.disabled_asset_types],
                "fixture_fallback_asset_types": [
                    a.value for a in self._config.sim_capabilities.fixture_fallback_asset_types
                ],
            },
            "market_books": books,
            "streaming_summary": {
                "active_context_id": self._streaming.context_id,
                "reset_count": self._streaming.reset_count,
                "reconnect_count": self._streaming.reconnect_count,
                "backoff_schedule_seconds": list(self._streaming.backoff_schedule),
                "trace_event_count": len(self._streaming.trace),
            },
            "stream_recovery_trace": [evt.to_dict() for evt in self._streaming.trace],
            "accounts": account_sections,
            "reconciliations": [r.to_dict() for r in reconciliations],
            "guardrail_checks": list(guardrail_events or []),
        }

    def render_markdown(self, report: Dict[str, Any]) -> str:
        meta = report["metadata"]
        lines: List[str] = [
            "# Saxo Multi-Asset SIM Portfolio Report",
            "",
            f"- **Environment:** `{meta['environment']}` (`{meta['transport_mode']}`)",
            f"- **Config Version:** `{meta['config_version']}`",
            f"- **Generated (UTC):** `{meta['generated_at_utc']}`",
            f"- **Correlation ID:** `{meta['correlation_id']}`",
            f"- **Base Currency / Timezone:** `{meta['base_currency']}` / `{meta['timezone']}`",
            f"- **OAuth Token Refreshes:** `{report['auth_lifecycle']['refresh_count']}`",
        ]
        if meta["runtime"]["measured_elapsed_ms"] is not None:
            lines.append(
                f"- **Measured Workload Elapsed:** `{meta['runtime']['measured_elapsed_ms']} ms` "
                f"(Python {meta['runtime']['python_version']} on {meta['runtime']['platform']})"
            )

        lines.extend(["", "## Account Balances", ""])
        lines.append(
            "| Account | Type | Active | Allowed Assets | Total Cash (GBP) | Positions MV (GBP) | Unrealized PnL (GBP) | Total Equity (GBP) | Margin Avail (GBP) |"
        )
        lines.append("|---|---|---|---|---:|---:|---:|---:|---:|")
        for acc in report["accounts"]:
            bal = acc["balances"]
            allowed = ", ".join(acc["allowed_asset_types"])
            lines.append(
                f"| `{acc['account_key']}` | {acc['account_type']} | {acc['active']} | {allowed} | "
                f"{bal['total_cash_base_ccy']} | {bal['positions_market_value_base_ccy']} | "
                f"{bal['unrealized_pnl_base_ccy']} | {bal['total_equity_base_ccy']} | "
                f"{bal['margin_available_base_ccy']} |"
            )

        lines.extend(["", "## Net Positions", ""])
        lines.append("| Account | Instrument | Symbol | CCY | Net Qty | Avg Price | Market Price | Market Value | Unrealized PnL |")
        lines.append("|---|---|---|---|---:|---:|---:|---:|---:|")
        has_positions = False
        for acc in report["accounts"]:
            for pos in acc["positions"]:
                has_positions = True
                lines.append(
                    f"| `{pos['account_key']}` | `{pos['instrument']}` | `{pos['symbol']}` | "
                    f"{pos['currency']} | {pos['net_quantity']} | {pos['average_price']} | "
                    f"{pos['market_price']} | {pos['market_value_ccy']} | {pos['unrealized_pnl_ccy']} |"
                )
        if not has_positions:
            lines.append("| _None_ | - | - | - | - | - | - | - | - |")

        lines.extend(["", "## Market Data Books & Entitlements", ""])
        lines.append("| Instrument | Source | Synthetic | Fixture Label | Seq | Best Bid | Best Ask | Resets | Deltas |")
        lines.append("|---|---|---|---|---:|---:|---:|---:|---:|")
        for book in report["market_books"]:
            lines.append(
                f"| `{book['instrument']}` | `{book['source']}` | {book['is_synthetic']} | "
                f"`{book['fixture_label'] or '-'}` | {book['last_sequence']} | "
                f"{book['best_bid']} | {book['best_ask']} | {book['reset_count']} | {book['delta_count']} |"
            )

        lines.extend(["", "## Stream Recovery Trace", ""])
        lines.append("| Timestamp (UTC) | Event | ContextId | RefId | Instrument | Seq | Detail |")
        lines.append("|---|---|---|---|---|---:|---|")
        for evt in report["stream_recovery_trace"]:
            lines.append(
                f"| `{evt['timestamp_utc']}` | `{evt['event_type']}` | `{evt['context_id'] or '-'}` | "
                f"`{evt['reference_id']}` | `{evt['instrument'] or '-'}` | "
                f"{evt['sequence'] if evt['sequence'] is not None else '-'} | {evt['detail']} |"
            )

        lines.extend(["", "## Reconciliation Summary", ""])
        for rec in report["reconciliations"]:
            status = "CLEAN" if rec["is_clean"] else "DRIFT_DETECTED"
            lines.append(
                f"- **`{rec['account_key']}`**: `{status}` "
                f"(orders checked: {rec['orders_checked']}, positions checked: {rec['positions_checked']}, "
                f"ambiguous orders resolved: {rec['ambiguous_orders_resolved']})"
            )
            for issue in rec["issues"]:
                lines.append(
                    f"  - `[{issue['severity']}]` `{issue['category']}` ({issue['reference']}): {issue['detail']}"
                )

        if report["guardrail_checks"]:
            lines.extend(["", "## Guardrail & Failure/Recovery Demonstrations", ""])
            for chk in report["guardrail_checks"]:
                lines.append(f"- **{chk['scenario']}**: `{chk['outcome']}` — {chk['detail']}")

        return "\n".join(lines) + "\n"

    def write_artifacts(self, report: Dict[str, Any], output_dir: Path) -> Dict[str, Path]:
        output_dir.mkdir(parents=True, exist_ok=True)
        report_json = output_dir / "portfolio_report.json"
        report_md = output_dir / "portfolio_report.md"
        trace_json = output_dir / "stream_recovery_trace.json"

        report_json.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        report_md.write_text(self.render_markdown(report), encoding="utf-8")
        trace_json.write_text(
            json.dumps(report["stream_recovery_trace"], indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return {
            "report_json": report_json,
            "report_md": report_md,
            "trace_json": trace_json,
        }
