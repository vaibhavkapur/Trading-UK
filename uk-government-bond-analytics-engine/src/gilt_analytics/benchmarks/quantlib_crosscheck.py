"""Cross-check conventional UK gilt analytics against QuantLib and static reference fixtures."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from gilt_analytics.calendar import UKLondonCalendar
from gilt_analytics.config import NumericalTolerances, RoundingConfig
from gilt_analytics.models import GiltSpec
from gilt_analytics.pricing.bond_pricer import value_gilt_from_yield


try:
    import QuantLib as ql  # type: ignore

    _HAS_QUANTLIB = True
except ImportError:
    ql = None
    _HAS_QUANTLIB = False


def quantlib_available() -> bool:
    """Return True if optional QuantLib dependency is importable."""
    return _HAS_QUANTLIB


@dataclass(frozen=True)
class BenchmarkComparison:
    case_id: str
    isin: str
    settlement_date: date
    source: str
    clean_price_diff: float
    dirty_price_diff: float
    accrued_diff: float
    mod_duration_diff: float
    convexity_diff: float
    passed: bool


def _to_ql_date(d: date) -> Any:
    return ql.Date(d.day, d.month, d.year)


def run_live_quantlib_crosscheck(
    gilt: GiltSpec,
    trade_date: date,
    settlement_date: date,
    ytm: float,
    calendar: UKLondonCalendar,
    tolerances: Optional[NumericalTolerances] = None,
    rounding: Optional[RoundingConfig] = None,
) -> BenchmarkComparison:
    """Price a conventional UK gilt in QuantLib (FixedRateBond + ActualActual.ISMA) and compare."""
    if not _HAS_QUANTLIB:
        raise RuntimeError(
            "QuantLib is not installed in this environment. Install optional extra '.[quantlib]' "
            "or run run_reference_benchmark_suite() for offline benchmark verification."
        )

    tol_px = tolerances.quantlib_price_tol if tolerances is not None else 1e-5
    engine_val = value_gilt_from_yield(
        gilt=gilt,
        trade_date=trade_date,
        ytm=ytm,
        calendar=calendar,
        settlement_date=settlement_date,
        tolerances=tolerances,
        rounding=rounding,
    )

    ql_settle = _to_ql_date(settlement_date)
    ql.Settings.instance().evaluationDate = ql_settle

    ql_cal = ql.UnitedKingdom(ql.UnitedKingdom.Exchange)
    ql_freq = {1: ql.Annual, 2: ql.Semiannual, 4: ql.Quarterly}[gilt.frequency]
    ql_tenor = ql.Period(ql_freq)
    ql_dc = ql.ActualActual(ql.ActualActual.ISMA)

    sched = ql.Schedule(
        _to_ql_date(gilt.issue_date),
        _to_ql_date(gilt.maturity_date),
        ql_tenor,
        ql_cal,
        ql.Unadjusted,
        ql.Unadjusted,
        ql.DateGeneration.Backward,
        False,
    )
    bond = ql.FixedRateBond(
        gilt.settlement_lag_days,
        float(gilt.redemption_value),
        sched,
        [float(gilt.coupon_rate)],
        ql_dc,
        ql.Following,
        float(gilt.redemption_value),
        _to_ql_date(gilt.issue_date),
        ql_cal,
        ql.Period(gilt.ex_dividend_days, ql.Days),
        ql_cal,
        ql.Unadjusted,
        False,
    )

    ql_clean = bond.cleanPrice(ytm, ql_dc, ql.Compounded, ql_freq, ql_settle)
    ql_dirty = bond.dirtyPrice(ytm, ql_dc, ql.Compounded, ql_freq, ql_settle)
    ql_accrued = bond.accruedAmount(ql_settle)
    ql_mod_dur = ql.BondFunctions.duration(
        bond, ytm, ql_dc, ql.Compounded, ql_freq, ql.Duration.Modified, ql_settle
    )
    ql_conv = ql.BondFunctions.convexity(
        bond, ytm, ql_dc, ql.Compounded, ql_freq, ql_settle
    )

    clean_diff = abs(float(engine_val.clean_price) - ql_clean)
    dirty_diff = abs(float(engine_val.dirty_price) - ql_dirty)
    accrued_diff = abs(float(engine_val.accrued_interest) - ql_accrued)
    dur_diff = abs(engine_val.modified_duration - ql_mod_dur)
    conv_diff = abs(engine_val.convexity - ql_conv)

    passed = (
        clean_diff <= tol_px
        and dirty_diff <= tol_px
        and accrued_diff <= tol_px
        and dur_diff <= 1e-4
        and conv_diff <= 1e-3
    )

    return BenchmarkComparison(
        case_id=f"QL_LIVE_{gilt.isin}",
        isin=gilt.isin,
        settlement_date=settlement_date,
        source="QuantLib_live",
        clean_price_diff=clean_diff,
        dirty_price_diff=dirty_diff,
        accrued_diff=accrued_diff,
        mod_duration_diff=dur_diff,
        convexity_diff=conv_diff,
        passed=passed,
    )


def run_reference_benchmark_suite(
    fixture_path: Path,
    calendar: UKLondonCalendar,
    tolerances: Optional[NumericalTolerances] = None,
    rounding: Optional[RoundingConfig] = None,
) -> List[BenchmarkComparison]:
    """Verify engine outputs against offline QuantLib-aligned reference benchmark fixtures."""
    with Path(fixture_path).open("r", encoding="utf-8") as f:
        raw = json.load(f)

    tol_px = tolerances.quantlib_price_tol if tolerances is not None else 1e-5
    results: List[BenchmarkComparison] = []
    for case in raw["cases"]:
        gilt = GiltSpec.from_dict(case["gilt"])
        trade_d = date.fromisoformat(str(case["trade_date"]))
        settle_d = date.fromisoformat(str(case["settlement_date"]))
        ytm = float(case["input_ytm"])
        expected = case["expected"]

        val = value_gilt_from_yield(
            gilt=gilt,
            trade_date=trade_d,
            ytm=ytm,
            calendar=calendar,
            settlement_date=settle_d,
            tolerances=tolerances,
            rounding=rounding,
        )

        clean_diff = abs(float(val.clean_price) - float(expected["clean_price"]))
        dirty_diff = abs(float(val.dirty_price) - float(expected["dirty_price"]))
        accrued_diff = abs(float(val.accrued_interest) - float(expected["accrued_interest"]))
        dur_diff = abs(val.modified_duration - float(expected["modified_duration"]))
        conv_diff = abs(val.convexity - float(expected["convexity"]))
        ex_div_ok = val.is_ex_dividend == bool(expected["is_ex_dividend"])

        passed = (
            ex_div_ok
            and clean_diff <= tol_px
            and dirty_diff <= tol_px
            and accrued_diff <= tol_px
            and dur_diff <= 1e-5
            and conv_diff <= 1e-4
        )
        results.append(
            BenchmarkComparison(
                case_id=str(case["case_id"]),
                isin=gilt.isin,
                settlement_date=settle_d,
                source="reference_fixture",
                clean_price_diff=clean_diff,
                dirty_price_diff=dirty_diff,
                accrued_diff=accrued_diff,
                mod_duration_diff=dur_diff,
                convexity_diff=conv_diff,
                passed=passed,
            )
        )

    return results
