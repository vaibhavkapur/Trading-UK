"""Application service orchestrating PIT universe builds, screening, snapshots, alerts, and drills."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from uk_equity_scanner.adapters.csv_export import export_screening_csv
from uk_equity_scanner.adapters.dashboard_html import write_dashboard_html
from uk_equity_scanner.adapters.fixture_loader import LocalFixtureRepository
from uk_equity_scanner.domain.alerts import AlertEvaluationSummary, evaluate_alerts
from uk_equity_scanner.domain.dsl import FilterNode, build_filter_from_spec, filter_and_rank, parse_dsl
from uk_equity_scanner.domain.metrics import compute_equity_metrics
from uk_equity_scanner.domain.models import (
    AlertRule,
    DataLineage,
    ExcludedInstrument,
    FinancialStatement,
    Instrument,
    OHLCVBar,
    Quote,
    ScannerConfig,
    ScreenedInstrument,
    ScreeningResult,
    format_utc_timestamp,
    parse_utc_timestamp,
)
from uk_equity_scanner.domain.pit import (
    evaluate_quote_freshness,
    filter_pit_ohlcv,
    is_instrument_active,
    resolve_pit_fundamental,
)
from uk_equity_scanner.ports.interfaces import AuditLogger, MarketDataRepository, ScannerStore


def _compute_result_digest(
    as_of: datetime,
    config_version: str,
    dsl: str,
    sort_by: str,
    sort_dir: str,
    results: Sequence[ScreenedInstrument],
) -> str:
    canonical = {
        "as_of": format_utc_timestamp(as_of),
        "config_version": config_version,
        "dsl": dsl,
        "sort_by": sort_by,
        "sort_dir": sort_dir,
        "rows": [r.to_dict() for r in results],
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _build_snapshot_id(as_of: datetime, result_digest: str) -> str:
    stamp = as_of.strftime("%Y%m%dT%H%M%SZ")
    return f"SNAP-{stamp}-{result_digest[:10].upper()}"


class EquityScannerService:
    """High-level orchestration layer separating domain logic from transports."""

    def __init__(
        self,
        repository: MarketDataRepository,
        store: ScannerStore,
        config: ScannerConfig,
        audit_logger: Optional[AuditLogger] = None,
    ) -> None:
        self.repository = repository
        self.store = store
        self.config = config
        self.audit_logger = audit_logger

    def build_pit_universe(
        self,
        as_of: datetime,
    ) -> Tuple[List[ScreenedInstrument], List[ExcludedInstrument], Dict[str, int]]:
        """Build the point-in-time eligible UK equity universe as of `as_of`."""
        instruments = self.repository.load_instruments()
        quotes = self.repository.load_quotes()
        ohlcv_bars = self.repository.load_ohlcv_bars()
        statements = self.repository.load_financial_statements()

        quotes_by_isin: Dict[str, List[Quote]] = defaultdict(list)
        for q in quotes:
            quotes_by_isin[q.isin].append(q)

        bars_by_isin: Dict[str, List[OHLCVBar]] = defaultdict(list)
        for b in ohlcv_bars:
            bars_by_isin[b.isin].append(b)

        stmts_by_isin: Dict[str, List[FinancialStatement]] = defaultdict(list)
        for s in statements:
            stmts_by_isin[s.isin].append(s)

        fresh_items: List[ScreenedInstrument] = []
        excluded: List[ExcludedInstrument] = []
        counts = {
            "universe_active": 0,
            "fresh_eligible": 0,
            "excluded_stale": 0,
            "excluded_inactive": 0,
            "excluded_invalid": 0,
            "future_filings_blocked": 0,
        }

        for inst in sorted(instruments, key=lambda x: (x.ticker, x.isin)):
            if not is_instrument_active(inst, as_of):
                counts["excluded_inactive"] += 1
                excluded.append(
                    ExcludedInstrument(
                        isin=inst.isin,
                        ticker=inst.ticker,
                        reason="INACTIVE_EFFECTIVE_DATE",
                        details=(
                            f"Instrument effective [{inst.effective_from.isoformat()}, "
                            f"{inst.effective_to.isoformat() if inst.effective_to else 'open'}] "
                            f"not active on {as_of.date().isoformat()}"
                        ),
                    )
                )
                continue

            counts["universe_active"] += 1
            if inst.exchange_currency not in self.config.supported_exchange_currencies:
                counts["excluded_invalid"] += 1
                excluded.append(
                    ExcludedInstrument(
                        isin=inst.isin,
                        ticker=inst.ticker,
                        reason="UNSUPPORTED_EXCHANGE_CURRENCY",
                        details=f"Exchange currency {inst.exchange_currency!r} is not supported",
                    )
                )
                continue

            q_check = evaluate_quote_freshness(quotes_by_isin.get(inst.isin, []), as_of, self.config)
            pit_bars = filter_pit_ohlcv(bars_by_isin.get(inst.isin, []), as_of)
            fund_res = resolve_pit_fundamental(stmts_by_isin.get(inst.isin, []), as_of, self.config)
            counts["future_filings_blocked"] += fund_res.excluded_future_count

            if not q_check.is_fresh:
                reason = q_check.reason or "STALE_OR_INVALID_QUOTE"
                if reason.startswith("STALE_") or reason in ("MISSING_QUOTE", "FUTURE_QUOTE_ONLY"):
                    counts["excluded_stale"] += 1
                else:
                    counts["excluded_invalid"] += 1
                excluded.append(
                    ExcludedInstrument(
                        isin=inst.isin,
                        ticker=inst.ticker,
                        reason=reason,
                        details=(
                            f"Quote rejected at as_of={format_utc_timestamp(as_of)} "
                            f"(age={q_check.age_seconds}s, max={self.config.max_quote_age_seconds}s)"
                        ),
                        quote_timestamp=q_check.quote.quote_timestamp if q_check.quote else None,
                    )
                )
                continue

            metrics = compute_equity_metrics(
                instrument=inst,
                quote=q_check.quote,
                pit_bars=pit_bars,
                pit_statement=fund_res.statement,
                config=self.config,
            )

            stmt = fund_res.statement
            quote = q_check.quote
            lineage = DataLineage(
                isin=inst.isin,
                mic=inst.mic,
                ticker=inst.ticker,
                exchange_currency=inst.exchange_currency,
                as_of=as_of,
                quote_timestamp=quote.quote_timestamp if quote else None,
                quote_age_seconds=q_check.age_seconds,
                is_quote_fresh=q_check.is_fresh,
                quote_staleness_reason=q_check.reason,
                price_source=quote.source if quote else None,
                price_revision=quote.revision if quote else None,
                price_licence=quote.licence if quote else self.config.default_licence,
                ohlcv_last_trade_date=pit_bars[-1].trade_date if pit_bars else None,
                ohlcv_bars_used=len(pit_bars),
                adjustment_convention=self.config.adjustment_convention,
                fundamental_filing_id=stmt.filing_id if stmt else None,
                fundamental_period_end=stmt.period_end if stmt else None,
                fundamental_published_at=stmt.published_at if stmt else None,
                fundamental_revision=stmt.revision if stmt else None,
                fundamental_source=stmt.source if stmt else None,
                fundamental_licence=stmt.licence if stmt else None,
                fundamental_status=fund_res.status,
                excluded_future_filings_count=fund_res.excluded_future_count,
            )
            fresh_items.append(ScreenedInstrument(instrument=inst, metrics=metrics, lineage=lineage))
            counts["fresh_eligible"] += 1

        return fresh_items, excluded, counts

    def screen(
        self,
        *,
        as_of: datetime,
        dsl: str = "",
        filter_spec: Optional[Dict[str, Any]] = None,
        filter_node: Optional[FilterNode] = None,
        sort_by: str = "adv_value_gbp_20d",
        sort_dir: str = "desc",
        limit: Optional[int] = None,
        offset: int = 0,
        persist_snapshot: bool = True,
        correlation_id: Optional[str] = None,
    ) -> ScreeningResult:
        """Execute a deterministic point-in-time screen and optionally persist snapshot."""
        corr_id = correlation_id or f"CORR-{uuid.uuid4().hex[:12].upper()}"
        node: FilterNode
        effective_dsl = dsl.strip()
        if filter_node is not None:
            node = filter_node
        elif filter_spec is not None:
            node = build_filter_from_spec(filter_spec)
            if not effective_dsl:
                effective_dsl = json.dumps(filter_spec, sort_keys=True)
        else:
            node = parse_dsl(effective_dsl)

        fresh_items, excluded, counts = self.build_pit_universe(as_of)
        ranked, total_matched = filter_and_rank(
            fresh_items,
            filter_node=node,
            sort_by=sort_by,
            sort_dir=sort_dir,
            limit=limit,
            offset=offset,
        )

        digest = _compute_result_digest(
            as_of=as_of,
            config_version=self.config.config_version,
            dsl=effective_dsl,
            sort_by=sort_by,
            sort_dir=sort_dir,
            results=ranked,
        )
        snapshot_id = _build_snapshot_id(as_of, digest)

        result = ScreeningResult(
            snapshot_id=snapshot_id,
            correlation_id=corr_id,
            config_version=self.config.config_version,
            as_of=as_of,
            dsl=effective_dsl,
            sort_by=sort_by,
            sort_dir=sort_dir,
            data_licence=self.config.default_licence,
            universe_active_count=counts["universe_active"],
            fresh_eligible_count=counts["fresh_eligible"],
            matched_count=total_matched,
            returned_count=len(ranked),
            excluded_stale_count=counts["excluded_stale"],
            excluded_inactive_count=counts["excluded_inactive"],
            excluded_invalid_count=counts["excluded_invalid"],
            future_filings_blocked_count=counts["future_filings_blocked"],
            result_digest=digest,
            results=tuple(ranked),
            excluded=tuple(excluded),
        )

        if persist_snapshot:
            self.store.save_snapshot(result)

        if self.audit_logger is not None:
            self.audit_logger.log_event(
                event_type="SCREEN_EXECUTED",
                correlation_id=corr_id,
                config_version=self.config.config_version,
                as_of=as_of,
                payload={
                    "snapshot_id": snapshot_id,
                    "dsl": effective_dsl,
                    "sort_by": sort_by,
                    "sort_dir": sort_dir,
                    "matched_count": total_matched,
                    "excluded_stale_count": counts["excluded_stale"],
                    "future_filings_blocked_count": counts["future_filings_blocked"],
                    "result_digest": digest,
                },
            )
        return result

    def run_alert_scan(
        self,
        rules: Sequence[AlertRule],
        *,
        as_of: datetime,
        correlation_id: Optional[str] = None,
    ) -> AlertEvaluationSummary:
        """Evaluate alert rules on fresh PIT instruments with window deduplication."""
        corr_id = correlation_id or f"CORR-{uuid.uuid4().hex[:12].upper()}"
        fresh_items, _, _ = self.build_pit_universe(as_of)
        summary = evaluate_alerts(
            fresh_items,
            rules,
            as_of=as_of,
            correlation_id=corr_id,
            config=self.config,
            store=self.store,
        )
        if self.audit_logger is not None:
            self.audit_logger.log_event(
                event_type="ALERTS_EVALUATED",
                correlation_id=corr_id,
                config_version=self.config.config_version,
                as_of=as_of,
                payload={
                    "rules_evaluated": summary.rules_evaluated,
                    "total_matches": summary.total_matches,
                    "emitted_count": len(summary.emitted_alerts),
                    "suppressed_duplicates": summary.suppressed_duplicates,
                },
            )
        return summary

    def get_instrument_lineage(
        self,
        identifier: str,
        *,
        as_of: datetime,
    ) -> Optional[Dict[str, Any]]:
        """Inspect normalized metrics and full lineage for a ticker or ISIN."""
        needle = identifier.strip().upper()
        fresh_items, excluded, _ = self.build_pit_universe(as_of)
        for item in fresh_items:
            if item.instrument.isin == needle or item.instrument.ticker == needle:
                return {"status": "ELIGIBLE", "record": item.to_dict()}
        for exc in excluded:
            if exc.isin == needle or exc.ticker == needle:
                return {"status": "EXCLUDED", "excluded": exc.to_dict()}
        return None

    def export_snapshot_artifacts(
        self,
        result: ScreeningResult,
        output_dir: Path,
        *,
        stem: str = "screen_export",
    ) -> Dict[str, str]:
        """Export CSV (with metadata header), JSON snapshot, and interactive HTML dashboard."""
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        csv_path = export_screening_csv(result, output_dir / f"{stem}.csv")
        json_path = output_dir / f"{stem}.json"
        json_path.write_text(json.dumps(result.to_dict(), indent=2) + "\n", encoding="utf-8")
        alerts = self.store.list_alerts(limit=100)
        html_path = write_dashboard_html(result, alerts, output_dir / f"{stem}_dashboard.html")
        return {
            "csv": str(csv_path),
            "json": str(json_path),
            "dashboard_html": str(html_path),
        }

    def run_failure_recovery_drill(
        self,
        *,
        fixtures_dir: Path,
        rules: Sequence[AlertRule],
        as_of: datetime,
        dsl: str = "adv_value_gbp_20d >= 5000000 AND momentum_20d >= 0.04",
    ) -> Dict[str, Any]:
        """Execute a documented failure/recovery scenario: degraded feed -> safe exclusion -> recovery."""
        degraded_repo = LocalFixtureRepository(
            fixtures_dir,
            quotes_filename="failure_recovery_quotes.json",
        )
        degraded_service = EquityScannerService(
            repository=degraded_repo,
            store=self.store,
            config=self.config,
            audit_logger=self.audit_logger,
        )
        degraded_screen = degraded_service.screen(
            as_of=as_of,
            dsl=dsl,
            sort_by="momentum_20d",
            sort_dir="desc",
            persist_snapshot=True,
            correlation_id="DRILL-DEGRADED-01",
        )
        recovered_screen = self.screen(
            as_of=as_of,
            dsl=dsl,
            sort_by="momentum_20d",
            sort_dir="desc",
            persist_snapshot=True,
            correlation_id="DRILL-RECOVERED-02",
        )
        first_alerts = self.run_alert_scan(rules, as_of=as_of, correlation_id="DRILL-ALERT-01")
        replay_alerts = self.run_alert_scan(rules, as_of=as_of, correlation_id="DRILL-ALERT-REPLAY-02")

        return {
            "as_of": format_utc_timestamp(as_of),
            "degraded_phase": {
                "snapshot_id": degraded_screen.snapshot_id,
                "fresh_eligible": degraded_screen.fresh_eligible_count,
                "matched": degraded_screen.matched_count,
                "excluded_stale": degraded_screen.excluded_stale_count,
                "excluded_invalid": degraded_screen.excluded_invalid_count,
                "excluded_reasons": [
                    {"ticker": e.ticker, "reason": e.reason} for e in degraded_screen.excluded
                ],
            },
            "recovered_phase": {
                "snapshot_id": recovered_screen.snapshot_id,
                "fresh_eligible": recovered_screen.fresh_eligible_count,
                "matched": recovered_screen.matched_count,
                "excluded_stale": recovered_screen.excluded_stale_count,
                "excluded_invalid": recovered_screen.excluded_invalid_count,
                "restored_eligible_delta": (
                    recovered_screen.fresh_eligible_count - degraded_screen.fresh_eligible_count
                ),
            },
            "alert_dedupe_check": {
                "first_scan_emitted": len(first_alerts.emitted_alerts),
                "first_scan_suppressed": first_alerts.suppressed_duplicates,
                "replay_scan_emitted": len(replay_alerts.emitted_alerts),
                "replay_scan_suppressed": replay_alerts.suppressed_duplicates,
            },
        }
