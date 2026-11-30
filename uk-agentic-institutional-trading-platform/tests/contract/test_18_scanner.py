"""Contract tests for project 18: uk-equity-market-scanner (EquityScannerAdapter).

Required proof: dated fundamentals and stale-quote handling. Expected values
are recomputed here straight from the sibling fixture files (plain json/csv +
Decimal), independently of the sibling code the adapter invokes.
"""

from __future__ import annotations

import csv
import json
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pytest

from tests.helpers import CLOCK
from uk_trading.domain.errors import IntegrationFailure, StaleData, ValidationFailure
from uk_trading.domain.hashing import canonical_hash, file_sha256
from uk_trading.domain.models import IntegrationStatus, ResearchEvidence
from uk_trading.integrations.research.scanner import DEFAULT_DSL, EquityScannerAdapter

pytestmark = pytest.mark.sibling

UTC = timezone.utc  # noqa: UP017 - Python 3.9 runtime (datetime.UTC needs 3.11)
FIXTURE_CLOCK = datetime(2026, 3, 10, 15, 30, tzinfo=UTC)
HISTORICAL_CLOCK = datetime(2026, 1, 10, 15, 30, tzinfo=UTC)
MAX_QUOTE_AGE_SECONDS = 900
MAX_FUNDAMENTAL_AGE_DAYS = 540
FIXTURE_FILES = (
    "fixtures/instruments.json",
    "fixtures/quotes.json",
    "fixtures/failure_recovery_quotes.json",
    "fixtures/ohlcv_daily.csv",
    "fixtures/fundamentals.jsonl",
    "configs/scanner_config_v1.json",
    "configs/alert_rules.json",
)


@pytest.fixture(scope="module")
def adapter(settings) -> EquityScannerAdapter:
    return EquityScannerAdapter(settings)


@pytest.fixture(scope="module")
def current(adapter) -> dict[str, Any]:
    return adapter.scan()


@pytest.fixture(scope="module")
def universe(adapter) -> dict[str, Any]:
    """Whole fresh point-in-time universe at the fixture clock (empty DSL)."""
    return adapter.scan(dsl="", sort_by="ticker", sort_dir="asc")


# -- independent fixture readers (no sibling imports) ------------------------


def _ts(text: str) -> datetime:
    """Fixture timestamps are all ``YYYY-MM-DDTHH:MM:SSZ`` (UTC)."""
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def _iso(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _instruments(adapter) -> list[dict[str, Any]]:
    payload = json.loads(adapter.fixture_path("fixtures", "instruments.json").read_text(encoding="utf-8"))
    return payload["instruments"]


def _quotes(adapter, name: str = "quotes.json") -> list[dict[str, Any]]:
    return json.loads(adapter.fixture_path("fixtures", name).read_text(encoding="utf-8"))["quotes"]


def _filings(adapter) -> list[dict[str, Any]]:
    text = adapter.fixture_path("fixtures", "fundamentals.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _active(instrument: dict[str, Any], as_of: datetime) -> bool:
    day = as_of.date()
    if day < date.fromisoformat(instrument["effective_from"]):
        return False
    end = instrument.get("effective_to")
    return not (end and day > date.fromisoformat(end))


def _latest_quote(quotes: list[dict[str, Any]], isin: str, as_of: datetime):
    eligible = [q for q in quotes if q["isin"] == isin and _ts(q["quote_timestamp"]) <= as_of]
    return max(eligible, key=lambda q: _ts(q["quote_timestamp"])) if eligible else None


def _expected_filing(filings: list[dict[str, Any]], isin: str, as_of: datetime):
    """Latest period among filings already published at as_of, then highest revision."""
    eligible = [f for f in filings if f["isin"] == isin and _ts(f["published_at"]) <= as_of]
    if not eligible:
        return None
    chosen = max(eligible, key=lambda f: (f["period_end"], f["revision"], _ts(f["published_at"])))
    if (as_of.date() - date.fromisoformat(chosen["period_end"])).days > MAX_FUNDAMENTAL_AGE_DAYS:
        return None
    return chosen


def _gbp(native: str, unit: str) -> Decimal:
    value = Decimal(native) / 100 if unit == "GBX" else Decimal(native)
    return value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _by_ticker(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["ticker"]: row for row in result["candidates"]}


# -- registry / shape ---------------------------------------------------------


def test_registry_resolves_adapter(registry):
    assert registry.adapter_class(18) is EquityScannerAdapter
    instance = registry.get(18)
    assert isinstance(instance, EquityScannerAdapter)
    assert registry.by_capability("EquityScannerAdapter") is instance
    descriptor = instance.describe()
    assert descriptor.project_dir == "uk-equity-market-scanner"
    assert descriptor.status is IntegrationStatus.FIXTURE_VERIFIED
    assert descriptor.operations == ["scan", "dated_fundamentals_check", "stale_quote_check"]


def test_scan_headline_numbers_and_ranking(adapter, current, universe):
    assert current["as_of"] == current["fixture_clock"] == "2026-03-10T15:30:00Z"
    assert current["parameters"]["dsl"] == DEFAULT_DSL
    assert current["counts"]["universe_active"] == 18
    assert current["counts"]["fresh_eligible"] == 17
    assert current["counts"]["matched"] == current["counts"]["returned"] == 11
    assert current["counts"]["excluded_stale"] == 1
    assert current["counts"]["excluded_inactive"] == 1
    assert current["counts"]["excluded_invalid"] == 0
    tickers = [row["ticker"] for row in current["candidates"]]
    assert tickers == [
        "RR.L", "JET2.L", "BARC.L", "SHEL.L", "LSEG.L", "IMB.L",
        "AUTO.L", "HSBA.L", "AZN.L", "SMIT.L", "TSCO.L",
    ]  # fmt: skip
    assert [row["rank"] for row in current["candidates"]] == list(range(1, 12))
    momenta = [row["metrics"]["momentum_20d"] for row in current["candidates"]]
    assert momenta == sorted(momenta, reverse=True)

    # The DSL partition is exact: every fresh instrument either satisfies both
    # thresholds and is ranked, or fails one and is absent.
    def matches(row: dict[str, Any]) -> bool:
        adv, mom = row["metrics"]["adv_value_gbp_20d"], row["metrics"]["momentum_20d"]
        return adv is not None and mom is not None and Decimal(adv) >= 5_000_000 and mom >= 0.04

    assert len(universe["candidates"]) == 17
    assert sorted(t for t, row in _by_ticker(universe).items() if matches(row)) == sorted(tickers)
    for row in current["candidates"]:
        assert row["venue_ids"] == {row["mic"]: row["ticker"]}
        assert row["quote_unit"] in ("GBX", "GBP")


def test_native_units_and_momentum_recomputed_from_fixture_files(adapter, universe):
    rows = _by_ticker(universe)
    quotes = _quotes(adapter)
    instruments = {i["ticker"]: i for i in _instruments(adapter)}
    for ticker, row in rows.items():
        quote = _latest_quote(quotes, instruments[ticker]["isin"], FIXTURE_CLOCK)
        assert row["quote_unit"] == quote["currency"] == instruments[ticker]["exchange_currency"]
        assert Decimal(row["metrics"]["price_native"]) == Decimal(quote["price_native"])
        assert Decimal(row["metrics"]["price_gbp"]) == _gbp(quote["price_native"], quote["currency"])
    assert rows["AZN.L"]["quote_unit"] == "GBX"
    assert Decimal(rows["AZN.L"]["metrics"]["price_gbp"]) == Decimal("158.9793")
    assert rows["ISF.L"]["quote_unit"] == "GBP"
    assert Decimal(rows["ISF.L"]["metrics"]["price_gbp"]) == Decimal("8.5473")

    # 20-bar momentum for RR.L from the raw OHLCV file: only bars stamped at or
    # before as_of count; base = 20th most recent adjusted close in GBP.
    isin = instruments["RR.L"]["isin"]
    with adapter.fixture_path("fixtures", "ohlcv_daily.csv").open(encoding="utf-8", newline="") as handle:
        bars = [b for b in csv.DictReader(handle) if b["isin"] == isin and _ts(b["bar_timestamp"]) <= FIXTURE_CLOCK]
    bars.sort(key=lambda b: b["trade_date"])
    closes = [
        (_gbp(b["close_native"], b["currency"]) * Decimal(b["adjustment_factor"])).quantize(Decimal("0.0001"))
        for b in bars
    ]
    price = Decimal(rows["RR.L"]["metrics"]["price_gbp"])
    expected = float((price - closes[-20]) / closes[-20])
    assert rows["RR.L"]["metrics"]["momentum_20d"] == pytest.approx(expected, abs=1e-6)
    assert rows["RR.L"]["ohlcv"]["bars_used"] == len(bars) == 75


# -- required proof: dated fundamentals --------------------------------------


@pytest.mark.parametrize("as_of", [FIXTURE_CLOCK, HISTORICAL_CLOCK])
def test_fundamentals_are_selected_by_availability_date(adapter, as_of):
    result = adapter.scan(as_of, dsl="", sort_by="ticker", sort_dir="asc")
    filings = _filings(adapter)
    assert result["candidates"], "expected a fresh universe at a fixture clock"
    naive_latest_differs = 0
    for row in result["candidates"]:
        fundamental = row["fundamental"]
        expected = _expected_filing(filings, row["isin"], as_of)
        if expected is None:
            assert fundamental["filing_id"] is None
            assert fundamental["status"] in ("NONE_PUBLISHED_AS_OF", "STALE_FUNDAMENTAL")
            assert row["metrics"]["pe_ratio"] is None
            continue
        assert fundamental["status"] == "AVAILABLE_PIT"
        assert fundamental["filing_id"] == expected["filing_id"]
        assert fundamental["effective_date"] == expected["period_end"]
        assert fundamental["availability_time"] == expected["published_at"]
        assert fundamental["revision"] == expected["revision"]
        # effective (period end) precedes availability (publication), which precedes as_of
        assert date.fromisoformat(fundamental["effective_date"]) < _ts(fundamental["availability_time"]).date()
        assert _ts(fundamental["availability_time"]) <= as_of
        all_for_isin = [f for f in filings if f["isin"] == row["isin"]]
        look_ahead = max(all_for_isin, key=lambda f: (f["period_end"], f["revision"]))
        naive_latest_differs += look_ahead["filing_id"] != expected["filing_id"]
        blocked = sum(1 for f in all_for_isin if _ts(f["published_at"]) > as_of)
        assert fundamental["future_filings_blocked"] == blocked
    # the fixtures do contain later filings a look-ahead implementation would have picked
    assert naive_latest_differs >= 2
    active = {i["isin"] for i in _instruments(adapter) if _active(i, as_of)}
    blocked_total = sum(1 for f in filings if f["isin"] in active and _ts(f["published_at"]) > as_of)
    assert result["counts"]["future_filings_blocked"] == blocked_total
    assert blocked_total == (2 if as_of == FIXTURE_CLOCK else 21)


def test_filing_published_between_clocks_changes_what_is_used(adapter, universe):
    historical = adapter.scan(HISTORICAL_CLOCK, dsl="", sort_by="ticker", sort_dir="asc")
    then, now = _by_ticker(historical), _by_ticker(universe)
    # FY2025 results were published 2026-02-18: invisible in January, used in March.
    assert then["AZN.L"]["fundamental"]["filing_id"] == "RNS-AZN-FY2024-R1"
    assert now["AZN.L"]["fundamental"]["filing_id"] == "RNS-AZN-FY2025-R1"
    assert now["AZN.L"]["fundamental"]["future_filings_blocked"] == 1  # Q1 2026, published 2026-04-28
    # restatement R2 (published 2026-03-02) supersedes R1 only once it is available
    assert now["BARC.L"]["fundamental"]["filing_id"] == "RNS-BARC-FY2025-R2"
    assert now["BARC.L"]["fundamental"]["revision"] == 2
    # NEWT.L (IPO 2026-02-26) has no filing: explicit status, null ratios, never a guess
    assert now["NEWT.L"]["fundamental"]["status"] == "NONE_PUBLISHED_AS_OF"
    assert now["NEWT.L"]["metrics"]["pe_ratio"] is None
    assert "NEWT.L" not in then

    # P/E recomputed from raw files: GBX price / 100 * filing shares / filing net income
    filings = {f["filing_id"]: f for f in _filings(adapter)}
    quotes = _quotes(adapter)
    for as_of, rows in ((HISTORICAL_CLOCK, then), (FIXTURE_CLOCK, now)):
        row = rows["AZN.L"]
        filing = filings[row["fundamental"]["filing_id"]]
        quote = _latest_quote(quotes, row["isin"], as_of)
        cap = (_gbp(quote["price_native"], "GBX") * filing["shares_outstanding"]).quantize(Decimal("0.01"))
        assert Decimal(row["metrics"]["market_cap_gbp"]) == cap
        expected_pe = float(cap) / float(Decimal(filing["net_income_gbp"]))
        assert row["metrics"]["pe_ratio"] == pytest.approx(expected_pe, abs=0.005 + 1e-9)
    assert Decimal(now["AZN.L"]["metrics"]["market_cap_gbp"]) == Decimal("246417915000.00")
    assert then["AZN.L"]["metrics"]["pe_ratio"] != now["AZN.L"]["metrics"]["pe_ratio"]


def test_dated_fundamentals_check_proves_no_look_ahead(adapter):
    before = {rel: file_sha256(adapter.fixture_path(*rel.split("/"))) for rel in FIXTURE_FILES}
    check = adapter.dated_fundamentals_check()
    assert check["as_of"] == "2026-01-10T15:30:00Z"
    future = sum(1 for f in _filings(adapter) if _ts(f["published_at"]) > HISTORICAL_CLOCK)
    assert check["future_filings_perturbed"] == future == 21
    assert check["future_perturbed_results_hash"] == check["baseline_results_hash"]
    assert check["future_perturbation_invariant"] is True
    # positive control: the same perturbation applied to available filings is detected
    assert check["available_filings_perturbed"] == len(_filings(adapter)) - future == 18
    assert check["available_perturbed_results_hash"] != check["baseline_results_hash"]
    assert check["available_perturbation_detected"] is True
    assert check["max_availability_time_used"] == "2025-02-20T07:00:00Z"
    assert all(_ts(u["availability_time"]) <= HISTORICAL_CLOCK for u in check["used_filings"])
    assert check["passed"] is True

    at_fixture_clock = adapter.dated_fundamentals_check(FIXTURE_CLOCK)
    assert at_fixture_clock["future_filings_perturbed"] == 2
    assert at_fixture_clock["passed"] is True
    # perturbation ran on temp copies: the sibling files are byte-identical
    after = {rel: file_sha256(adapter.fixture_path(*rel.split("/"))) for rel in FIXTURE_FILES}
    assert after == before


# -- required proof: stale-quote handling ------------------------------------


def test_stale_quotes_are_flagged_and_excluded_never_used(adapter, current, universe):
    quotes = _quotes(adapter)
    expected_fresh, expected_stale = set(), {}
    for instrument in _instruments(adapter):
        if not _active(instrument, FIXTURE_CLOCK):
            continue
        quote = _latest_quote(quotes, instrument["isin"], FIXTURE_CLOCK)
        age = (FIXTURE_CLOCK - _ts(quote["quote_timestamp"])).total_seconds()
        if age > MAX_QUOTE_AGE_SECONDS:
            expected_stale[instrument["ticker"]] = age
        else:
            expected_fresh.add(instrument["ticker"])
    assert expected_stale == {"STAL.L": 7200.0}
    assert set(_by_ticker(universe)) == expected_fresh

    for result in (current, universe):
        handling = result["stale_quote_handling"]
        assert handling["max_quote_age_seconds"] == MAX_QUOTE_AGE_SECONDS
        assert handling["excluded_stale_count"] == result["counts"]["excluded_stale"] == 1
        (stale,) = handling["excluded"]
        assert stale["ticker"] == "STAL.L"
        assert stale["category"] == "stale"
        assert stale["reason"] == "STALE_QUOTE_AGE_7200S_EXCEEDS_900S"
        assert stale["quote_timestamp"] == "2026-03-10T13:30:00Z"
        assert stale["quote_age_seconds"] == 7200.0
        assert "STAL.L" not in _by_ticker(result)
        assert all(alert["ticker"] != "STAL.L" for alert in result["alerts"])
        assert all(row["quote"]["is_fresh"] for row in result["candidates"])
        assert all(0 <= row["quote"]["age_seconds"] <= MAX_QUOTE_AGE_SECONDS for row in result["candidates"])
    inactive = [e for e in current["excluded"] if e["category"] == "inactive"]
    assert [e["ticker"] for e in inactive] == ["DARK.L"]  # delisted 2026-01-20


def test_stale_quote_check_on_temp_copy(adapter):
    before = file_sha256(adapter.fixture_path("fixtures", "quotes.json"))
    check = adapter.stale_quote_check("AZN.L", lag_seconds=3600)
    quote = _latest_quote(_quotes(adapter), "GB0009895292", FIXTURE_CLOCK)
    original_age = (FIXTURE_CLOCK - _ts(quote["quote_timestamp"])).total_seconds()
    assert original_age == 30.0
    assert check["baseline"] == {
        "is_fresh": True,
        "quote_timestamp": quote["quote_timestamp"],
        "quote_age_seconds": original_age,
        "alerts": 2,
    }
    perturbed = check["perturbed"]
    assert perturbed["in_candidates"] is False
    assert perturbed["excluded"] is True
    assert perturbed["category"] == "stale"
    assert perturbed["reason"] == f"STALE_QUOTE_AGE_{int(original_age) + 3600}S_EXCEEDS_900S"
    assert perturbed["quote_timestamp"] == _iso(_ts(quote["quote_timestamp"]) - timedelta(seconds=3600))
    assert perturbed["quote_age_seconds"] == original_age + 3600
    assert perturbed["alerts"] == 0
    assert perturbed["excluded_stale_count"] == check["baseline_excluded_stale_count"] + 1 == 2
    assert check["other_candidates_unchanged"] is True
    assert check["passed"] is True
    assert file_sha256(adapter.fixture_path("fixtures", "quotes.json")) == before


def test_degraded_feed_quarantines_stale_and_invalid_quotes(adapter):
    degraded = adapter.scan(quotes_feed="degraded")
    quotes = _quotes(adapter, "failure_recovery_quotes.json")
    expected: dict[str, str] = {}
    for instrument in _instruments(adapter):
        if not _active(instrument, FIXTURE_CLOCK):
            continue
        quote = _latest_quote(quotes, instrument["isin"], FIXTURE_CLOCK)
        age = (FIXTURE_CLOCK - _ts(quote["quote_timestamp"])).total_seconds()
        if age > MAX_QUOTE_AGE_SECONDS:
            expected[instrument["ticker"]] = "stale"
        elif Decimal(quote["price_native"]) <= 0 or quote["currency"] not in ("GBX", "GBP"):
            expected[instrument["ticker"]] = "invalid"
    assert expected == {
        "AZN.L": "stale", "HSBA.L": "stale", "RR.L": "stale", "SHEL.L": "stale", "STAL.L": "stale",
        "BARC.L": "invalid", "RIO.L": "invalid",
    }  # fmt: skip
    observed = {e["ticker"]: e["category"] for e in degraded["excluded"] if e["category"] != "inactive"}
    assert observed == expected
    reasons = {e["ticker"]: e["reason"] for e in degraded["excluded"]}
    assert reasons["SHEL.L"] == "STALE_QUOTE_AGE_2700S_EXCEEDS_900S"
    assert reasons["BARC.L"] == "INVALID_NON_POSITIVE_QUOTE_PRICE"
    assert reasons["RIO.L"] == "UNSUPPORTED_QUOTE_CURRENCY_USD"
    assert degraded["counts"]["fresh_eligible"] == 11
    assert degraded["counts"]["excluded_stale"] == 5
    assert degraded["counts"]["excluded_invalid"] == 2
    assert degraded["counts"]["matched"] == 6
    used = {row["ticker"] for row in degraded["candidates"]} | {a["ticker"] for a in degraded["alerts"]}
    assert not used & set(expected)
    assert "fixtures/failure_recovery_quotes.json" in degraded["dataset_files"]
    assert degraded["dataset_hash"] != adapter.scan()["dataset_hash"]


def test_flagship_clock_finds_every_fixture_quote_stale(adapter):
    result = adapter.scan(CLOCK)  # 2026-11-27: months after the newest fixture quote
    assert result["as_of"] == "2026-11-27T09:30:00Z"
    assert result["candidates"] == []
    assert result["alerts"] == []
    assert result["evidence"] == []
    assert result["counts"]["fresh_eligible"] == 0
    assert result["counts"]["excluded_stale"] == result["counts"]["universe_active"] == 18
    assert all(e["category"] in ("stale", "inactive") for e in result["excluded"])
    assert all(e["reason"].startswith("STALE_QUOTE_AGE_") for e in result["stale_quote_handling"]["excluded"])
    with pytest.raises(StaleData) as excinfo:
        adapter.scan(CLOCK, require_fresh_universe=True)
    assert excinfo.value.details["excluded_stale"] == 18


# -- alerts and research evidence --------------------------------------------


def test_alerts_become_dated_research_evidence(adapter, current, universe):
    alerts, evidence = current["alerts"], current["evidence"]
    assert current["counts"]["alerts_emitted"] == len(alerts) == len(evidence) == 23
    by_rule: dict[str, list[str]] = {}
    for alert in alerts:
        by_rule.setdefault(alert["rule_id"], []).append(alert["ticker"])
    assert {rule: len(tickers) for rule, tickers in by_rule.items()} == {
        "RULE-LIQ-MOM-01": 11,
        "RULE-VAL-YIELD-02": 6,
        "RULE-RELVOL-03": 6,
    }
    # rule 2 recomputed from the universe metrics: ADV >= 2m, P/E <= 18, yield >= 3%
    expected_value = sorted(
        ticker
        for ticker, row in _by_ticker(universe).items()
        if Decimal(row["metrics"]["adv_value_gbp_20d"] or "0") >= 2_000_000
        and row["metrics"]["pe_ratio"] is not None
        and row["metrics"]["pe_ratio"] <= 18
        and row["metrics"]["dividend_yield_pct"] is not None
        and row["metrics"]["dividend_yield_pct"] >= 3.0
    )
    assert sorted(by_rule["RULE-VAL-YIELD-02"]) == expected_value
    assert len(expected_value) == 6

    fresh = set(_by_ticker(universe))
    assert len({item.evidence_id for item in evidence}) == 23
    for alert, item in zip(alerts, evidence):
        assert isinstance(item, ResearchEvidence)
        assert item.evidence_id == f"scanner-18-{alert['alert_id']}"
        assert item.kind == "observed"
        assert item.payload == alert
        assert item.checksum == canonical_hash(alert)
        assert alert["ticker"] in fresh
        assert "correlation_id" not in alert
        assert item.effective_time == _ts(alert["quote_timestamp"])
        assert item.retrieval_time == FIXTURE_CLOCK
        assert item.effective_time <= item.availability_time <= item.retrieval_time
        assert (FIXTURE_CLOCK - item.effective_time).total_seconds() <= MAX_QUOTE_AGE_SECONDS
        published = alert["fundamental"]["availability_time"]
        if published is not None:
            assert _ts(published) <= FIXTURE_CLOCK
            assert item.availability_time == max(_ts(published), item.effective_time)
            assert alert["fundamental"]["filing_id"] in item.claims[2]
        assert alert["rule_id"] in item.source_ref and alert["isin"] in item.source_ref
        assert item.limitations and "synthetic" in item.limitations[0]


# -- determinism, invalid input, failure mapping ------------------------------


def test_scan_is_deterministic(adapter, current):
    again = adapter.scan()
    assert again["fingerprint"] == current["fingerprint"]
    assert canonical_hash(again) == canonical_hash(current)
    assert current["fingerprint"] == canonical_hash(
        {
            "dataset_hash": current["dataset_hash"],
            "parameters": current["parameters"],
            "results": {
                key: current[key]
                for key in (
                    "snapshot_id", "result_digest", "data_licence", "counts",
                    "candidates", "excluded", "stale_quote_handling", "alerts",
                )
            },
        }
    )
    assert adapter.scan(limit=3)["fingerprint"] != current["fingerprint"]
    assert current["dataset_hash"] == canonical_hash(current["dataset_files"])
    for rel, digest in current["dataset_files"].items():
        assert digest == file_sha256(adapter.fixture_path(*rel.split("/")))
    assert sorted(current["dataset_files"]) == sorted(
        rel for rel in FIXTURE_FILES if rel != "fixtures/failure_recovery_quotes.json"
    )
    assert len(current["code_revision"]) == 40 or current["code_revision"] == "unknown"


def test_limit_keeps_rank_order_and_reports_total_matches(adapter, current):
    top = adapter.scan(limit=3)
    assert [row["ticker"] for row in top["candidates"]] == ["RR.L", "JET2.L", "BARC.L"]
    assert top["counts"]["matched"] == 11
    assert top["counts"]["returned"] == 3
    assert top["alerts"] == current["alerts"]  # alerts cover the fresh universe, not the page


@pytest.mark.parametrize(
    "kwargs",
    [
        {"as_of": datetime(2026, 3, 10, 15, 30)},  # naive datetime
        {"as_of": "2026-03-10T15:30:00Z"},
        {"dsl": "momentum_20d >>> 0.04"},
        {"dsl": "__import__('os').system('true') == 1"},
        {"dsl": "secret_field > 1"},
        {"dsl": 42},
        {"sort_by": "not_a_field"},
        {"sort_dir": "sideways"},
        {"limit": 0},
        {"limit": True},
        {"limit": 501},
        {"quotes_feed": "live"},
        {"require_fresh_universe": "yes"},
    ],
)
def test_invalid_scan_input_is_rejected(adapter, kwargs):
    with pytest.raises(ValidationFailure):
        adapter.scan(**kwargs)


def test_invalid_check_input_is_rejected(adapter):
    with pytest.raises(ValidationFailure):
        adapter.stale_quote_check("STAL.L")  # already stale: nothing fresh to degrade
    with pytest.raises(ValidationFailure):
        adapter.stale_quote_check("VOD.L")  # flagship symbol is not in the sibling universe
    with pytest.raises(ValidationFailure):
        adapter.stale_quote_check("AZN.L", lag_seconds=900)  # not beyond the freshness limit
    with pytest.raises(ValidationFailure):
        adapter.stale_quote_check("AZN.L", lag_seconds=1.5)
    with pytest.raises(ValidationFailure):
        adapter.dated_fundamentals_check(datetime(2026, 1, 10, 15, 30))


def test_sibling_failure_maps_to_integration_failure(adapter, tmp_path):
    # an empty fixtures directory makes the sibling loader raise FileNotFoundError
    with pytest.raises(IntegrationFailure) as excinfo:
        adapter._execute(
            tmp_path, "quotes.json", FIXTURE_CLOCK, dsl="", sort_by="ticker", sort_dir="asc", limit=None
        )
    assert excinfo.value.code == "INTEGRATION_ERROR"
    assert "FileNotFoundError" in excinfo.value.message


def test_self_check_evidence(adapter):
    first = adapter.self_check()
    second = adapter.self_check()
    assert first.output_sha256 == second.output_sha256 == canonical_hash(first.summary)
    assert first.project_number == 18
    assert first.status is IntegrationStatus.FIXTURE_VERIFIED
    assert first.proof == "dated fundamentals and stale-quote handling"
    assert any("EquityScannerService.screen" in name for name in first.invoked)
    json.dumps(first.summary)  # JSON-safe
    summary = first.summary
    assert summary["fixture_clock"] == "2026-03-10T15:30:00Z"
    assert summary["scan"]["counts"]["matched"] == 11
    assert summary["scan"]["evidence_items"] == 23
    assert summary["scan"]["stale_excluded"] == [
        {"ticker": "STAL.L", "reason": "STALE_QUOTE_AGE_7200S_EXCEEDS_900S"}
    ]
    assert summary["degraded_feed"]["counts"]["excluded_stale"] == 5
    assert summary["dated_fundamentals"]["future_filings_perturbed"] == 21
    assert summary["dated_fundamentals"]["future_perturbation_invariant"] is True
    assert summary["dated_fundamentals"]["available_perturbation_detected"] is True
    assert summary["stale_quote"]["reason"] == "STALE_QUOTE_AGE_3630S_EXCEEDS_900S"
    assert summary["stale_quote"]["alerts_after"] == 0
