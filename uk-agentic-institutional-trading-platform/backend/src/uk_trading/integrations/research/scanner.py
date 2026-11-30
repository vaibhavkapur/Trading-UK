"""Project 18 adapter: UK equity market scanner (screening and alerts).

Translates the sibling ``uk_equity_scanner`` point-in-time screen and alert
engine into flagship research contracts. The sibling owns every piece of
business logic (instrument effective dates, quote freshness, point-in-time
fundamental resolution, GBX/GBP normalisation, metrics, the screening DSL and
alert window bucketing); this adapter only validates inputs, runs the sibling
on its synthetic fixtures and reshapes the output.

Conventions stated explicitly:

* Sibling instruments are identified by LSE ticker (``AZN.L``), ISIN and MIC.
  The ticker is the form the flagship stores in ``instrument.venue_ids[<MIC>]``.
* ``price_native`` is in the instrument's quote unit (``GBX`` or ``GBP``);
  every ``*_gbp`` value is in GBP. Money values are exact Decimal strings as
  produced by the sibling; ratios/momentum/volatility are floats.
* A fundamental filing has an *effective date* (``period_end``: the period the
  numbers describe) and an *availability time* (``published_at``: the RNS
  publication timestamp). Only filings with ``availability_time <= as_of`` are
  usable.
* A quote is fresh only when ``0 <= as_of - quote_timestamp <= max_quote_age``
  (900 s in the sibling config). Anything else is excluded with a reason and
  never ranked or alerted.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Optional

from uk_equity_scanner.adapters.fixture_loader import (
    LocalFixtureRepository,
    load_alert_rules,
    load_config,
)
from uk_equity_scanner.adapters.sqlite_store import SQLiteScannerStore
from uk_equity_scanner.application.scanner_service import EquityScannerService
from uk_equity_scanner.domain.dsl import ALLOWED_FIELDS, DSLSyntaxError, parse_dsl
from uk_equity_scanner.domain.models import format_utc_timestamp, parse_utc_timestamp
from uk_equity_scanner.fixtures_generator import DEFAULT_CURRENT_AS_OF, DEFAULT_HISTORICAL_AS_OF

from uk_trading.domain.errors import IntegrationFailure, PlatformError, StaleData, ValidationFailure
from uk_trading.domain.hashing import canonical_hash, file_sha256
from uk_trading.domain.models import AdapterEvidence, ResearchEvidence
from uk_trading.integrations.base import IntegrationAdapter

DEFAULT_DSL = "adv_value_gbp_20d >= 5000000 AND momentum_20d >= 0.04"
QUOTE_FEEDS: dict[str, str] = {
    "primary": "quotes.json",
    "degraded": "failure_recovery_quotes.json",
}
_STATIC_FIXTURES = ("instruments.json", "ohlcv_daily.csv", "fundamentals.jsonl")
_CONFIG_FILES = ("configs/scanner_config_v1.json", "configs/alert_rules.json")
_CORRELATION_ID = "UKT-SCANNER-18"
_MAX_LIMIT = 500
_MAX_DSL_CHARS = 2000
_FUNDAMENTAL_MONEY_FIELDS = (
    "revenue_gbp",
    "net_income_gbp",
    "ebitda_gbp",
    "total_equity_gbp",
    "total_debt_gbp",
    "cash_and_equivalents_gbp",
    "dividends_per_share_gbp",
)
_SYNTHETIC_NOTE = (
    "synthetic sibling fixture (SYNTHETIC-OFFLINE-CC0-DEMO); a screen/alert is a research "
    "observation, not investment advice and not an executable quote"
)


def _sibling_revision(sibling_root: Path) -> str:
    """Trading-UK HEAD commit read from .git with pathlib only (no subprocess)."""
    git_dir = sibling_root / ".git"
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref:"):
            return head or "unknown"
        ref = head.split(":", 1)[1].strip()
        ref_file = git_dir / ref
        if ref_file.is_file():
            return ref_file.read_text(encoding="utf-8").strip() or "unknown"
        packed = git_dir / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                if line.endswith(" " + ref):
                    return line.split(" ", 1)[0]
    except OSError:
        pass
    return "unknown"


def _exclusion_category(reason: str) -> str:
    """Bucket a sibling exclusion reason the same way the sibling counts it."""
    if reason == "INACTIVE_EFFECTIVE_DATE":
        return "inactive"
    if reason.startswith("STALE_") or reason in ("MISSING_QUOTE", "FUTURE_QUOTE_ONLY"):
        return "stale"
    return "invalid"


class EquityScannerAdapter(IntegrationAdapter):
    project_number = 18
    project_dir = "uk-equity-market-scanner"
    capability = "EquityScannerAdapter"
    responsibility = "Screening and alerts"
    required_proof = "dated fundamentals and stale-quote handling"
    operations = ["scan", "dated_fundamentals_check", "stale_quote_check"]
    limitations = [
        "runs only on the sibling's synthetic fixture universe (19 LSE/AIM lines); flagship "
        "instruments, quotes and snapshots are not injected, so the flagship golden-scenario "
        "symbols are not in this universe",
        "the sibling fixtures carry quotes for two clocks only (2026-03-10T15:30:00Z and "
        "2026-01-10T15:30:00Z); outside the 900 s freshness window after those quotes every "
        "quote is stale or future-dated and the scan returns zero candidates with explicit "
        "exclusions (it never falls back to an older quote or a daily close)",
        "GBX and GBP lines only; other quote currencies are excluded as invalid (no FX layer)",
        "alert de-duplication state is not carried between calls (each scan uses a fresh temp "
        "store); de-duplicate downstream on the deterministic evidence_id",
        "split-adjusted closes without dividend reinvestment; no intraday bars",
    ]

    # -- public operations -------------------------------------------------

    def scan(
        self,
        as_of: Optional[datetime] = None,
        *,
        dsl: str = DEFAULT_DSL,
        sort_by: str = "momentum_20d",
        sort_dir: str = "desc",
        limit: Optional[int] = None,
        quotes_feed: str = "primary",
        require_fresh_universe: bool = False,
    ) -> dict[str, Any]:
        """Point-in-time screen plus alert scan on the sibling fixtures.

        ``as_of`` defaults to the sibling fixture clock. Raises
        ``ValidationFailure`` for bad input, ``StaleData`` when
        ``require_fresh_universe`` is set and no instrument has a fresh quote,
        and ``IntegrationFailure`` when the sibling fails.
        """
        clock = self._validate_as_of(as_of, default=DEFAULT_CURRENT_AS_OF)
        self._validate_query(dsl, sort_by, sort_dir, limit)
        if quotes_feed not in QUOTE_FEEDS:
            raise ValidationFailure(
                f"unknown quotes_feed {quotes_feed!r}", details={"allowed": sorted(QUOTE_FEEDS)}
            )
        if not isinstance(require_fresh_universe, bool):
            raise ValidationFailure("require_fresh_universe must be a bool")

        fixtures_dir = self.fixture_path("fixtures")
        quotes_file = QUOTE_FEEDS[quotes_feed]
        results, evidence, config_view = self._execute(
            fixtures_dir, quotes_file, clock, dsl=dsl.strip(), sort_by=sort_by, sort_dir=sort_dir, limit=limit
        )
        if require_fresh_universe and results["counts"]["fresh_eligible"] == 0:
            raise StaleData(
                "no instrument has a fresh quote at the requested as_of",
                details={
                    "as_of": format_utc_timestamp(clock),
                    "fixture_clock": DEFAULT_CURRENT_AS_OF,
                    "excluded_stale": results["counts"]["excluded_stale"],
                    "max_quote_age_seconds": config_view["max_quote_age_seconds"],
                },
            )

        dataset_files = self._dataset_files(quotes_file)
        dataset_hash = canonical_hash(dataset_files)
        parameters: dict[str, Any] = {
            "as_of": format_utc_timestamp(clock),
            "dsl": dsl.strip(),
            "sort_by": sort_by,
            "sort_dir": sort_dir,
            "limit": limit,
            "quotes_feed": quotes_feed,
            "require_fresh_universe": require_fresh_universe,
            **config_view,
        }
        out: dict[str, Any] = {
            "project": self.project_dir,
            "as_of": format_utc_timestamp(clock),
            "fixture_clock": DEFAULT_CURRENT_AS_OF,
            "historical_fixture_clock": DEFAULT_HISTORICAL_AS_OF,
            "code_revision": _sibling_revision(self.settings.siblings),
            "dataset_hash": dataset_hash,
            "dataset_files": dataset_files,
            "parameters": parameters,
        }
        out.update(results)
        out["evidence"] = evidence
        out["results_hash"] = canonical_hash(results)
        out["assumptions"] = [
            "effective date of a fundamental = period_end; availability time = RNS published_at; "
            "only filings with availability_time <= as_of are used, latest period then highest revision",
            f"quote fresh iff 0 <= as_of - quote_timestamp <= {config_view['max_quote_age_seconds']} s "
            "with positive, uncrossed prices in GBX or GBP; otherwise excluded before metrics",
            "price_native is in the instrument quote unit (GBX or GBP); *_gbp values are GBP "
            "(GBX / 100); money values are exact Decimal strings, ratios are floats rounded by the "
            "sibling (2-6 dp), compare with abs tolerance 1e-9",
            "alert rules are evaluated on the whole fresh point-in-time universe, independent of the "
            "screen DSL; evidence effective_time = quote timestamp, availability_time = latest "
            "availability among the quote and the fundamental filing used, retrieval_time = as_of",
        ]
        out["limitations"] = list(self.limitations) + [_SYNTHETIC_NOTE]
        out["fingerprint"] = canonical_hash(
            {"dataset_hash": dataset_hash, "parameters": parameters, "results": results}
        )
        return out

    def dated_fundamentals_check(self, as_of: Optional[datetime] = None) -> dict[str, Any]:
        """Prove filings published after ``as_of`` cannot influence the scan.

        Works on a temp copy of the fixtures: (1) every filing with
        ``published_at > as_of`` is rewritten with different numbers and the
        results must be identical; (2) as a positive control every filing with
        ``published_at <= as_of`` is rewritten and the results must change.
        ``as_of`` defaults to the sibling's historical replay clock.
        """
        clock = self._validate_as_of(as_of, default=DEFAULT_HISTORICAL_AS_OF)
        fixtures_dir = self.fixture_path("fixtures")
        query = dict(dsl="", sort_by="market_cap_gbp", sort_dir="desc", limit=None)
        baseline, _, _ = self._execute(fixtures_dir, QUOTE_FEEDS["primary"], clock, **query)

        def run_perturbed(select: Callable[[datetime], bool]) -> tuple[dict[str, Any], int]:
            with tempfile.TemporaryDirectory(prefix="ukt-scanner-pit-") as tmp:
                copy_dir = self._copy_fixtures(fixtures_dir, Path(tmp), QUOTE_FEEDS["primary"])
                changed = self._perturb_fundamentals(copy_dir / "fundamentals.jsonl", select)
                perturbed, _, _ = self._execute(copy_dir, QUOTE_FEEDS["primary"], clock, **query)
            return perturbed, changed

        future, future_changed = run_perturbed(lambda published: published > clock)
        available, available_changed = run_perturbed(lambda published: published <= clock)

        used = [
            {
                "ticker": row["ticker"],
                "filing_id": row["fundamental"]["filing_id"],
                "effective_date": row["fundamental"]["effective_date"],
                "availability_time": row["fundamental"]["availability_time"],
                "revision": row["fundamental"]["revision"],
            }
            for row in sorted(baseline["candidates"], key=lambda r: r["ticker"])
            if row["fundamental"]["filing_id"] is not None
        ]
        availability_times = [parse_utc_timestamp(u["availability_time"]) for u in used]
        all_available = all(t <= clock for t in availability_times)
        baseline_hash = canonical_hash(baseline)
        future_hash = canonical_hash(future)
        available_hash = canonical_hash(available)
        invariant = future_changed > 0 and future_hash == baseline_hash
        detected = available_changed > 0 and available_hash != baseline_hash
        return {
            "check": "dated-fundamentals",
            "as_of": format_utc_timestamp(clock),
            "future_filings_perturbed": future_changed,
            "future_filings_blocked": baseline["counts"]["future_filings_blocked"],
            "baseline_results_hash": baseline_hash,
            "future_perturbed_results_hash": future_hash,
            "future_perturbation_invariant": invariant,
            "available_filings_perturbed": available_changed,
            "available_perturbed_results_hash": available_hash,
            "available_perturbation_detected": detected,
            "used_filings": used,
            "max_availability_time_used": (
                format_utc_timestamp(max(availability_times)) if availability_times else None
            ),
            "all_used_filings_available_at_as_of": all_available,
            "passed": bool(invariant and detected and all_available),
        }

    def stale_quote_check(
        self,
        ticker: str = "AZN.L",
        as_of: Optional[datetime] = None,
        *,
        lag_seconds: int = 3600,
    ) -> dict[str, Any]:
        """Prove a stale quote is flagged and excluded, never silently used.

        On a temp copy of the fixtures the quotes of ``ticker`` are delayed by
        ``lag_seconds`` (which must exceed the freshness limit). The instrument
        must move from the candidates to the stale exclusions, lose its alerts,
        and leave every other candidate untouched.
        """
        clock = self._validate_as_of(as_of, default=DEFAULT_CURRENT_AS_OF)
        if not isinstance(ticker, str) or not ticker.strip():
            raise ValidationFailure("ticker must be a non-empty string")
        symbol = ticker.strip().upper()
        if isinstance(lag_seconds, bool) or not isinstance(lag_seconds, int):
            raise ValidationFailure("lag_seconds must be an integer number of seconds")
        fixtures_dir = self.fixture_path("fixtures")
        query = dict(dsl="", sort_by="ticker", sort_dir="asc", limit=None)
        baseline, _, config_view = self._execute(fixtures_dir, QUOTE_FEEDS["primary"], clock, **query)
        max_age = int(config_view["max_quote_age_seconds"])
        if lag_seconds <= max_age or lag_seconds > 7 * 86400:
            raise ValidationFailure(
                "lag_seconds must exceed the freshness limit and be at most 7 days",
                details={"lag_seconds": lag_seconds, "max_quote_age_seconds": max_age},
            )
        before = next((r for r in baseline["candidates"] if r["ticker"] == symbol), None)
        if before is None:
            raise ValidationFailure(
                f"{symbol} has no fresh quote at {format_utc_timestamp(clock)}; nothing to make stale",
                details={"fresh_tickers": [r["ticker"] for r in baseline["candidates"]]},
            )

        with tempfile.TemporaryDirectory(prefix="ukt-scanner-stale-") as tmp:
            copy_dir = self._copy_fixtures(fixtures_dir, Path(tmp), QUOTE_FEEDS["primary"])
            delayed = self._delay_quotes(copy_dir / QUOTE_FEEDS["primary"], symbol, clock, lag_seconds)
            perturbed, _, _ = self._execute(copy_dir, QUOTE_FEEDS["primary"], clock, **query)

        excluded = next((e for e in perturbed["excluded"] if e["ticker"] == symbol), None)
        still_candidate = any(r["ticker"] == symbol for r in perturbed["candidates"])
        alerts_before = sum(1 for a in baseline["alerts"] if a["ticker"] == symbol)
        alerts_after = sum(1 for a in perturbed["alerts"] if a["ticker"] == symbol)

        def others(result: dict[str, Any]) -> dict[str, Any]:
            return {
                r["ticker"]: {k: v for k, v in r.items() if k != "rank"}
                for r in result["candidates"]
                if r["ticker"] != symbol
            }

        others_unchanged = canonical_hash(others(baseline)) == canonical_hash(others(perturbed))
        passed = bool(
            delayed > 0
            and excluded is not None
            and excluded["category"] == "stale"
            and not still_candidate
            and alerts_after == 0
            and others_unchanged
        )
        return {
            "check": "stale-quote",
            "ticker": symbol,
            "as_of": format_utc_timestamp(clock),
            "lag_seconds": lag_seconds,
            "max_quote_age_seconds": max_age,
            "quotes_delayed": delayed,
            "baseline": {
                "is_fresh": before["quote"]["is_fresh"],
                "quote_timestamp": before["quote"]["timestamp"],
                "quote_age_seconds": before["quote"]["age_seconds"],
                "alerts": alerts_before,
            },
            "perturbed": {
                "in_candidates": still_candidate,
                "excluded": excluded is not None,
                "reason": excluded["reason"] if excluded else None,
                "category": excluded["category"] if excluded else None,
                "quote_timestamp": excluded["quote_timestamp"] if excluded else None,
                "quote_age_seconds": excluded["quote_age_seconds"] if excluded else None,
                "alerts": alerts_after,
                "excluded_stale_count": perturbed["counts"]["excluded_stale"],
            },
            "baseline_excluded_stale_count": baseline["counts"]["excluded_stale"],
            "other_candidates_unchanged": others_unchanged,
            "passed": passed,
        }

    def self_check(self) -> AdapterEvidence:
        current = self.scan()
        degraded = self.scan(quotes_feed="degraded")
        dated = self.dated_fundamentals_check()
        stale = self.stale_quote_check()
        if not dated["passed"]:
            raise IntegrationFailure(
                f"{self.capability}: dated-fundamentals proof failed",
                details={k: dated[k] for k in ("future_perturbation_invariant", "available_perturbation_detected")},
            )
        if not stale["passed"]:
            raise IntegrationFailure(
                f"{self.capability}: stale-quote proof failed", details={"perturbed": stale["perturbed"]}
            )
        summary = {
            "fixture_clock": current["fixture_clock"],
            "dataset_hash": current["dataset_hash"],
            "scan": {
                "dsl": current["parameters"]["dsl"],
                "counts": current["counts"],
                "ranked_tickers": [c["ticker"] for c in current["candidates"]],
                "stale_excluded": [
                    {"ticker": e["ticker"], "reason": e["reason"]}
                    for e in current["stale_quote_handling"]["excluded"]
                ],
                "evidence_items": len(current["evidence"]),
                "result_digest": current["result_digest"],
                "fingerprint": current["fingerprint"],
            },
            "degraded_feed": {
                "counts": degraded["counts"],
                "excluded": [
                    {"ticker": e["ticker"], "reason": e["reason"], "category": e["category"]}
                    for e in degraded["excluded"]
                ],
            },
            "dated_fundamentals": {
                k: dated[k]
                for k in (
                    "as_of",
                    "future_filings_perturbed",
                    "future_filings_blocked",
                    "future_perturbation_invariant",
                    "available_filings_perturbed",
                    "available_perturbation_detected",
                    "max_availability_time_used",
                    "all_used_filings_available_at_as_of",
                )
            },
            "stale_quote": {
                "ticker": stale["ticker"],
                "lag_seconds": stale["lag_seconds"],
                "reason": stale["perturbed"]["reason"],
                "alerts_before": stale["baseline"]["alerts"],
                "alerts_after": stale["perturbed"]["alerts"],
                "other_candidates_unchanged": stale["other_candidates_unchanged"],
            },
        }
        return self.evidence(
            invoked=[
                "uk_equity_scanner.adapters.fixture_loader.load_config",
                "uk_equity_scanner.adapters.fixture_loader.load_alert_rules",
                "uk_equity_scanner.adapters.fixture_loader.LocalFixtureRepository",
                "uk_equity_scanner.adapters.sqlite_store.SQLiteScannerStore",
                "uk_equity_scanner.domain.dsl.parse_dsl",
                "uk_equity_scanner.application.scanner_service.EquityScannerService.build_pit_universe",
                "uk_equity_scanner.application.scanner_service.EquityScannerService.screen",
                "uk_equity_scanner.application.scanner_service.EquityScannerService.run_alert_scan",
            ],
            summary=summary,
        )

    # -- validation --------------------------------------------------------

    @staticmethod
    def _validate_as_of(as_of: Optional[datetime], *, default: str) -> datetime:
        if as_of is None:
            return parse_utc_timestamp(default)
        if not isinstance(as_of, datetime):
            raise ValidationFailure("as_of must be a timezone-aware datetime")
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValidationFailure("as_of must be timezone-aware (UTC); naive datetimes are rejected")
        return as_of.astimezone(timezone.utc)

    @staticmethod
    def _validate_query(dsl: str, sort_by: str, sort_dir: str, limit: Optional[int]) -> None:
        if not isinstance(dsl, str) or len(dsl) > _MAX_DSL_CHARS:
            raise ValidationFailure(f"dsl must be a string of at most {_MAX_DSL_CHARS} characters")
        try:
            parse_dsl(dsl)
        except DSLSyntaxError as exc:
            raise ValidationFailure(f"invalid screening DSL: {exc}", details={"dsl": dsl}) from exc
        if sort_by not in ALLOWED_FIELDS:
            raise ValidationFailure(
                f"unsupported sort_by field {sort_by!r}", details={"allowed": sorted(ALLOWED_FIELDS)}
            )
        if sort_dir not in ("asc", "desc"):
            raise ValidationFailure("sort_dir must be 'asc' or 'desc'")
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _MAX_LIMIT:
                raise ValidationFailure(f"limit must be an integer in [1, {_MAX_LIMIT}] or None")

    # -- sibling invocation ------------------------------------------------

    def _dataset_files(self, quotes_file: str) -> dict[str, str]:
        relative = [f"fixtures/{name}" for name in _STATIC_FIXTURES + (quotes_file,)] + list(_CONFIG_FILES)
        return {rel: file_sha256(self.fixture_path(*rel.split("/"))) for rel in sorted(relative)}

    def _execute(
        self,
        fixtures_dir: Path,
        quotes_file: str,
        as_of: datetime,
        *,
        dsl: str,
        sort_by: str,
        sort_dir: str,
        limit: Optional[int],
    ) -> tuple[dict[str, Any], list[ResearchEvidence], dict[str, Any]]:
        """Run the sibling screen + alert scan; returns (results, evidence, config view)."""
        try:
            config = load_config(self.fixture_path(*_CONFIG_FILES[0].split("/")))
            rules = load_alert_rules(self.fixture_path(*_CONFIG_FILES[1].split("/")))
            repository = LocalFixtureRepository(fixtures_dir, quotes_filename=quotes_file)
            with tempfile.TemporaryDirectory(prefix="ukt-scanner-store-") as tmp:
                store = SQLiteScannerStore(Path(tmp) / "scanner_store.sqlite3")
                service = EquityScannerService(repository, store, config)
                fresh_items, _, _ = service.build_pit_universe(as_of)
                screen = service.screen(
                    as_of=as_of,
                    dsl=dsl,
                    sort_by=sort_by,
                    sort_dir=sort_dir,
                    limit=limit,
                    persist_snapshot=False,
                    correlation_id=_CORRELATION_ID,
                )
                alert_summary = service.run_alert_scan(rules, as_of=as_of, correlation_id=_CORRELATION_ID)
        except PlatformError:
            raise
        except Exception as exc:  # noqa: BLE001 - any sibling failure is an integration failure
            raise IntegrationFailure(
                f"{self.capability}: sibling scan failed: {type(exc).__name__}: {exc}",
                details={"project": self.project_dir},
            ) from exc

        max_age = config.max_quote_age_seconds
        config_view = {
            "config_version": config.config_version,
            "max_quote_age_seconds": max_age,
            "max_fundamental_age_days": config.max_fundamental_age_days,
            "require_published_before_as_of": config.require_published_before_as_of,
        }
        lineage_by_isin = {item.instrument.isin: item.lineage.to_dict() for item in fresh_items}
        rules_by_id = {rule.rule_id: rule for rule in rules}

        candidates = [
            self._candidate_row(rank, item.to_dict(), max_age)
            for rank, item in enumerate(screen.results, start=1)
        ]
        excluded: list[dict[str, Any]] = []
        for item in screen.excluded:
            row = item.to_dict()
            row["category"] = _exclusion_category(item.reason)
            row["quote_age_seconds"] = (
                (as_of - item.quote_timestamp).total_seconds() if item.quote_timestamp is not None else None
            )
            excluded.append(row)

        alerts: list[dict[str, Any]] = []
        evidence: list[ResearchEvidence] = []
        for alert in alert_summary.emitted_alerts:
            lineage = lineage_by_isin.get(alert.isin)
            rule = rules_by_id.get(alert.rule_id)
            if lineage is None or rule is None:
                raise IntegrationFailure(
                    f"{self.capability}: alert {alert.alert_id} has no point-in-time lineage",
                    details={"isin": alert.isin, "rule_id": alert.rule_id},
                )
            row = alert.to_dict()
            row.pop("correlation_id", None)
            row["rule_dsl"] = rule.dsl
            row["window_seconds"] = rule.window_seconds
            row["mic"] = lineage["mic"]
            row["quote_age_seconds"] = lineage["quote_age_seconds"]
            row["fundamental"] = self._fundamental_block(lineage)
            alerts.append(row)
            evidence.append(self._alert_evidence(row, as_of))

        counts = {
            "universe_active": screen.universe_active_count,
            "fresh_eligible": screen.fresh_eligible_count,
            "matched": screen.matched_count,
            "returned": screen.returned_count,
            "excluded_stale": screen.excluded_stale_count,
            "excluded_inactive": screen.excluded_inactive_count,
            "excluded_invalid": screen.excluded_invalid_count,
            "future_filings_blocked": screen.future_filings_blocked_count,
            "alert_rules_evaluated": alert_summary.rules_evaluated,
            "alert_matches": alert_summary.total_matches,
            "alerts_emitted": len(alert_summary.emitted_alerts),
            "alerts_suppressed_duplicates": alert_summary.suppressed_duplicates,
            "alerts_capped": alert_summary.capped_alerts,
        }
        stale_rows = [e for e in excluded if e["category"] == "stale"]
        invalid_rows = [e for e in excluded if e["category"] == "invalid"]
        self._assert_fail_closed(as_of, candidates, alerts, excluded, counts, max_age)
        results = {
            "snapshot_id": screen.snapshot_id,
            "result_digest": screen.result_digest,
            "data_licence": screen.data_licence,
            "counts": counts,
            "candidates": candidates,
            "excluded": excluded,
            "stale_quote_handling": {
                "policy": "excluded before metrics; never ranked, never alerted, never substituted",
                "max_quote_age_seconds": max_age,
                "excluded_stale_count": len(stale_rows),
                "excluded_invalid_count": len(invalid_rows),
                "excluded": stale_rows,
                "invalid": invalid_rows,
                "stale_in_candidates": 0,
                "stale_in_alerts": 0,
            },
            "alerts": alerts,
        }
        return results, evidence, config_view

    @staticmethod
    def _fundamental_block(lineage: dict[str, Any]) -> dict[str, Any]:
        return {
            "status": lineage["fundamental_status"],
            "filing_id": lineage["fundamental_filing_id"],
            "effective_date": lineage["fundamental_period_end"],
            "availability_time": lineage["fundamental_published_at"],
            "revision": lineage["fundamental_revision"],
            "source": lineage["fundamental_source"],
            "future_filings_blocked": lineage["excluded_future_filings_count"],
        }

    def _candidate_row(self, rank: int, record: dict[str, Any], max_age: int) -> dict[str, Any]:
        lineage = record["lineage"]
        return {
            "rank": rank,
            "ticker": record["ticker"],
            "isin": record["isin"],
            "mic": record["mic"],
            "venue_ids": {record["mic"]: record["ticker"]},
            "name": record["name"],
            "sector": record["sector"],
            "segment": record["segment"],
            "quote_unit": record["exchange_currency"],
            "metrics": record["metrics"],
            "quote": {
                "timestamp": lineage["quote_timestamp"],
                "age_seconds": lineage["quote_age_seconds"],
                "max_age_seconds": max_age,
                "is_fresh": lineage["is_quote_fresh"],
                "source": lineage["price_source"],
                "revision": lineage["price_revision"],
            },
            "fundamental": self._fundamental_block(lineage),
            "ohlcv": {
                "last_trade_date": lineage["ohlcv_last_trade_date"],
                "bars_used": lineage["ohlcv_bars_used"],
                "adjustment_convention": lineage["adjustment_convention"],
            },
        }

    def _alert_evidence(self, alert: dict[str, Any], as_of: datetime) -> ResearchEvidence:
        fundamental = alert["fundamental"]
        if alert["quote_timestamp"] is None:
            raise IntegrationFailure(f"{self.capability}: alert {alert['alert_id']} has no quote timestamp")
        quote_time = parse_utc_timestamp(alert["quote_timestamp"])
        availability = quote_time
        if fundamental["availability_time"] is not None:
            availability = max(quote_time, parse_utc_timestamp(fundamental["availability_time"]))
        claims = [
            f"{alert['ticker']} ({alert['isin']}) matched alert rule {alert['rule_id']} "
            f"'{alert['rule_name']}' [{alert['rule_dsl']}] as of {alert['as_of']}",
            f"fresh quote: GBP {alert['price_gbp']} at {alert['quote_timestamp']} "
            f"({alert['quote_age_seconds']} s old) from {alert['price_source']}",
        ]
        if fundamental["filing_id"] is not None:
            claims.append(
                f"fundamentals from filing {fundamental['filing_id']} (period end "
                f"{fundamental['effective_date']}, published {fundamental['availability_time']}, "
                f"revision {fundamental['revision']})"
            )
        else:
            claims.append(f"no point-in-time fundamental filing used ({fundamental['status']})")
        return ResearchEvidence(
            evidence_id=f"scanner-18-{alert['alert_id']}",
            source_ref=(
                f"{self.project_dir}/configs/alert_rules.json#{alert['rule_id']}"
                f"|{alert['isin']}|{alert['window_bucket']}"
            ),
            effective_time=quote_time,
            availability_time=availability,
            retrieval_time=as_of,
            checksum=canonical_hash(alert),
            claims=claims,
            limitations=[_SYNTHETIC_NOTE],
            kind="observed",
            payload=alert,
        )

    def _assert_fail_closed(
        self,
        as_of: datetime,
        candidates: list[dict[str, Any]],
        alerts: list[dict[str, Any]],
        excluded: list[dict[str, Any]],
        counts: dict[str, int],
        max_age: int,
    ) -> None:
        """Refuse sibling output that would let stale or not-yet-published data through."""
        problems: list[str] = []
        excluded_tickers = {e["ticker"] for e in excluded}
        for row in candidates:
            quote = row["quote"]
            age = quote["age_seconds"]
            if not quote["is_fresh"] or age is None or age < 0 or age > max_age:
                problems.append(f"{row['ticker']}: candidate with non-fresh quote")
            published = row["fundamental"]["availability_time"]
            if published is not None and parse_utc_timestamp(published) > as_of:
                problems.append(f"{row['ticker']}: fundamental published after as_of")
            if row["ticker"] in excluded_tickers:
                problems.append(f"{row['ticker']}: both ranked and excluded")
        for alert in alerts:
            age = alert["quote_age_seconds"]
            if alert["ticker"] in excluded_tickers or age is None or age < 0 or age > max_age:
                problems.append(f"{alert['ticker']}: alert on excluded or stale instrument")
            published = alert["fundamental"]["availability_time"]
            if published is not None and parse_utc_timestamp(published) > as_of:
                problems.append(f"{alert['ticker']}: alert uses fundamental published after as_of")
        for category in ("stale", "inactive", "invalid"):
            observed = sum(1 for e in excluded if e["category"] == category)
            if observed != counts[f"excluded_{category}"]:
                problems.append(f"exclusion count mismatch for {category}")
        if problems:
            raise IntegrationFailure(
                f"{self.capability}: sibling output violates point-in-time/freshness guarantees",
                details={"problems": problems[:10]},
            )

    # -- temp-copy perturbation helpers (never touch sibling files) --------

    @staticmethod
    def _copy_fixtures(fixtures_dir: Path, target: Path, quotes_file: str) -> Path:
        copy_dir = target / "fixtures"
        copy_dir.mkdir(parents=True, exist_ok=True)
        for name in _STATIC_FIXTURES + (quotes_file,):
            shutil.copyfile(fixtures_dir / name, copy_dir / name)
        return copy_dir

    @staticmethod
    def _perturb_fundamentals(path: Path, select: Callable[[datetime], bool]) -> int:
        """Rewrite the numbers of the selected filings in a temp copy; returns rows changed."""
        changed = 0
        lines: list[str] = []
        for raw in path.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            row = json.loads(raw)
            if select(parse_utc_timestamp(row["published_at"])):
                for field in _FUNDAMENTAL_MONEY_FIELDS:
                    if row.get(field) not in (None, ""):
                        row[field] = str(Decimal(str(row[field])) * Decimal("3") + Decimal("1"))
                if row.get("shares_outstanding"):
                    row["shares_outstanding"] = int(row["shares_outstanding"]) * 2
                changed += 1
            lines.append(json.dumps(row))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return changed

    @staticmethod
    def _delay_quotes(path: Path, ticker: str, as_of: datetime, lag_seconds: int) -> int:
        """Shift the quotes of one ticker (at or before as_of) back in time in a temp copy."""
        payload = json.loads(path.read_text(encoding="utf-8"))
        records = payload["quotes"] if isinstance(payload, dict) else payload
        delayed = 0
        for row in records:
            if str(row["ticker"]).strip().upper() != ticker:
                continue
            stamp = parse_utc_timestamp(row["quote_timestamp"])
            if stamp <= as_of:
                row["quote_timestamp"] = format_utc_timestamp(stamp - timedelta(seconds=lag_seconds))
                delayed += 1
        path.write_text(json.dumps(payload), encoding="utf-8")
        return delayed
