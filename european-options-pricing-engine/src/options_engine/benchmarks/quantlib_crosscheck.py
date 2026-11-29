"""QuantLib cross-check adapter and published benchmark fixture verifier."""

from __future__ import annotations

import json
import math
import platform
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from options_engine.config import NumericalTolerances
from options_engine.models import OptionType, PricingModel
from options_engine.pricing.dispatcher import price_option
from options_engine.pricing.implied_vol import solve_implied_volatility

try:
    import QuantLib as ql  # type: ignore

    _QUANTLIB_AVAILABLE = True
    _QUANTLIB_VERSION = getattr(ql, "__version__", "installed")
except ImportError:  # pragma: no cover - optional dependency
    ql = None
    _QUANTLIB_AVAILABLE = False
    _QUANTLIB_VERSION = None


def has_quantlib() -> bool:
    return _QUANTLIB_AVAILABLE


@dataclass(frozen=True)
class BenchmarkCaseResult:
    case_id: str
    model: PricingModel
    option_type: OptionType
    engine_price: float
    reference_price: float
    price_diff: float
    max_greek_diff: float
    reference_source: str
    passed: bool

    def to_dict(self) -> Dict[str, object]:
        return {
            "case_id": self.case_id,
            "model": self.model.value,
            "option_type": self.option_type.value,
            "engine_price": self.engine_price,
            "reference_price": self.reference_price,
            "price_diff": self.price_diff,
            "max_greek_diff": self.max_greek_diff,
            "reference_source": self.reference_source,
            "passed": self.passed,
        }


@dataclass(frozen=True)
class BenchmarkSuiteReport:
    quantlib_live_available: bool
    quantlib_version: Optional[str]
    cases_run: int
    cases_passed: int
    all_passed: bool
    max_price_diff: float
    max_greek_diff: float
    results: List[BenchmarkCaseResult]

    def to_dict(self) -> Dict[str, object]:
        return {
            "quantlib_live_available": self.quantlib_live_available,
            "quantlib_version": self.quantlib_version,
            "cases_run": self.cases_run,
            "cases_passed": self.cases_passed,
            "all_passed": self.all_passed,
            "max_price_diff": self.max_price_diff,
            "max_greek_diff": self.max_greek_diff,
            "results": [r.to_dict() for r in self.results],
        }


@dataclass(frozen=True)
class TimingBenchmarkResult:
    workload: str
    iterations: int
    elapsed_seconds: float
    ops_per_second: float
    python_version: str
    platform_info: str

    def to_dict(self) -> Dict[str, object]:
        return {
            "workload": self.workload,
            "iterations": self.iterations,
            "elapsed_seconds": self.elapsed_seconds,
            "ops_per_second": self.ops_per_second,
            "python_version": self.python_version,
            "platform_info": self.platform_info,
        }


def _price_with_quantlib(
    model: PricingModel,
    spot_or_forward: float,
    strike: float,
    time_to_expiry: float,
    risk_free_rate: float,
    dividend_yield: float,
    volatility: float,
    option_type: OptionType,
) -> Dict[str, float]:
    """Price and compute analytic Greeks using QuantLib when installed."""
    if not _QUANTLIB_AVAILABLE or ql is None:  # pragma: no cover
        raise RuntimeError("QuantLib is not installed.")

    ql_opt_type = ql.Option.Call if option_type == OptionType.CALL else ql.Option.Put
    payoff = ql.PlainVanillaPayoff(ql_opt_type, strike)
    df = math.exp(-risk_free_rate * time_to_expiry)

    if model == PricingModel.BLACK76:
        std_dev = volatility * math.sqrt(time_to_expiry)
        calc = ql.BlackCalculator(payoff, spot_or_forward, std_dev, df)
        return {
            "price": float(calc.value()),
            "delta": float(calc.deltaForward()),
            "gamma": float(calc.gammaForward()),
            "vega": float(calc.vega(time_to_expiry)),
            "theta": float(calc.theta(spot_or_forward, time_to_expiry)),
            "rho": float(calc.rho(time_to_expiry)),
        }

    # BSM via QuantLib BlackScholesMertonProcess + AnalyticEuropeanEngine
    eval_date = ql.Date(15, 1, 2026)
    ql.Settings.instance().evaluationDate = eval_date
    days = max(1, int(round(time_to_expiry * 365.0)))
    # Use BlackCalculator on forward for exact arbitrary continuous T matching ACT/365F
    forward = spot_or_forward * math.exp((risk_free_rate - dividend_yield) * time_to_expiry)
    std_dev = volatility * math.sqrt(time_to_expiry)
    calc = ql.BlackCalculator(payoff, forward, std_dev, df)

    # Also verify against AnalyticEuropeanEngine when T is an integer day fraction
    if abs(time_to_expiry - days / 365.0) < 1e-10:
        maturity = eval_date + ql.Period(days, ql.Days)
        dc = ql.Actual365Fixed()
        spot_handle = ql.QuoteHandle(ql.SimpleQuote(spot_or_forward))
        rf_handle = ql.YieldTermStructureHandle(ql.FlatForward(eval_date, risk_free_rate, dc))
        div_handle = ql.YieldTermStructureHandle(ql.FlatForward(eval_date, dividend_yield, dc))
        vol_handle = ql.BlackVolTermStructureHandle(ql.BlackConstantVol(eval_date, ql.NullCalendar(), volatility, dc))
        process = ql.BlackScholesMertonProcess(spot_handle, div_handle, rf_handle, vol_handle)
        option = ql.VanillaOption(payoff, ql.EuropeanExercise(maturity))
        option.setPricingEngine(ql.AnalyticEuropeanEngine(process))
        return {
            "price": float(option.NPV()),
            "delta": float(option.delta()),
            "gamma": float(option.gamma()),
            "vega": float(option.vega()),
            "theta": float(option.theta()),
            "rho": float(option.rho()),
        }

    return {
        "price": float(calc.value()),
        "delta": float(calc.delta(spot_or_forward)),
        "gamma": float(calc.gamma(spot_or_forward)),
        "vega": float(calc.vega(time_to_expiry)),
        "theta": float(calc.theta(spot_or_forward, time_to_expiry)),
        "rho": float(calc.rho(time_to_expiry)),
    }


def run_benchmark_suite(
    fixture_path: Path,
    tolerances: Optional[NumericalTolerances] = None,
    prefer_live_quantlib: bool = True,
) -> BenchmarkSuiteReport:
    """Cross-check pricing engine against live QuantLib (if installed) and benchmark fixtures."""
    tols = tolerances or NumericalTolerances()
    data = json.loads(fixture_path.read_text(encoding="utf-8"))
    cases = data["cases"]

    results: List[BenchmarkCaseResult] = []
    max_price_diff = 0.0
    max_greek_diff = 0.0

    for case in cases:
        model = PricingModel(case["model"])
        option_type = OptionType(case["option_type"])
        spot = float(case["spot_or_forward"])
        strike = float(case["strike"])
        t_years = float(case["time_to_expiry"])
        r = float(case["risk_free_rate"])
        q = float(case.get("dividend_yield", 0.0))
        vol = float(case["volatility"])

        out = price_option(model, spot, strike, t_years, r, q, vol, option_type)

        if prefer_live_quantlib and _QUANTLIB_AVAILABLE and t_years > 0.0 and vol > 0.0:
            ref = _price_with_quantlib(model, spot, strike, t_years, r, q, vol, option_type)
            ref_source = f"QuantLib {_QUANTLIB_VERSION} (live)"
        else:
            ref = {
                "price": float(case["expected"]["price"]),
                "delta": float(case["expected"]["delta"]),
                "gamma": float(case["expected"]["gamma"]),
                "vega": float(case["expected"]["vega"]),
                "theta": float(case["expected"]["theta"]),
                "rho": float(case["expected"]["rho"]),
            }
            ref_source = "published_benchmark_fixture"

        price_diff = abs(out.price - ref["price"])
        greek_diffs = [
            abs(out.greeks.delta - ref["delta"]),
            abs(out.greeks.gamma - ref["gamma"]),
            abs(out.greeks.vega - ref["vega"]),
            abs(out.greeks.theta - ref["theta"]),
            abs(out.greeks.rho - ref["rho"]),
        ]
        case_max_greek_diff = max(greek_diffs)
        passed = (
            price_diff <= tols.quantlib_price_abs_tol
            and case_max_greek_diff <= tols.quantlib_greek_abs_tol
        )

        max_price_diff = max(max_price_diff, price_diff)
        max_greek_diff = max(max_greek_diff, case_max_greek_diff)

        results.append(
            BenchmarkCaseResult(
                case_id=case["case_id"],
                model=model,
                option_type=option_type,
                engine_price=out.price,
                reference_price=ref["price"],
                price_diff=price_diff,
                max_greek_diff=case_max_greek_diff,
                reference_source=ref_source,
                passed=passed,
            )
        )

    passed_count = sum(1 for r in results if r.passed)
    return BenchmarkSuiteReport(
        quantlib_live_available=_QUANTLIB_AVAILABLE,
        quantlib_version=_QUANTLIB_VERSION,
        cases_run=len(results),
        cases_passed=passed_count,
        all_passed=(passed_count == len(results)),
        max_price_diff=max_price_diff,
        max_greek_diff=max_greek_diff,
        results=results,
    )


def run_local_timing_benchmark(iterations: int = 10000) -> List[TimingBenchmarkResult]:
    """Measure real local throughput for BSM pricing and IV inversion on current hardware."""
    py_ver = platform.python_version()
    plat = f"{platform.system()} {platform.machine()}"

    t0 = time.perf_counter()
    for i in range(iterations):
        strike = 7500.0 + (i % 15) * 100.0
        price_option(PricingModel.BSM, 8200.0, strike, 0.25, 0.045, 0.036, 0.165, OptionType.CALL)
    t1 = time.perf_counter()
    bsm_elapsed = max(t1 - t0, 1e-9)

    iv_iters = max(iterations // 10, 500)
    sample_prices = [
        (
            7600.0 + (i % 11) * 100.0,
            price_option(
                PricingModel.BSM, 8200.0, 7600.0 + (i % 11) * 100.0, 0.25, 0.045, 0.036, 0.175, OptionType.CALL
            ).price,
        )
        for i in range(11)
    ]
    t2 = time.perf_counter()
    for i in range(iv_iters):
        k, p = sample_prices[i % 11]
        solve_implied_volatility(PricingModel.BSM, p, 8200.0, k, 0.25, 0.045, 0.036, OptionType.CALL)
    t3 = time.perf_counter()
    iv_elapsed = max(t3 - t2, 1e-9)

    return [
        TimingBenchmarkResult(
            workload="BSM price + full analytic Greeks (pure Python stdlib)",
            iterations=iterations,
            elapsed_seconds=bsm_elapsed,
            ops_per_second=iterations / bsm_elapsed,
            python_version=py_ver,
            platform_info=plat,
        ),
        TimingBenchmarkResult(
            workload="BSM implied-volatility inversion (safeguarded Newton-Brent)",
            iterations=iv_iters,
            elapsed_seconds=iv_elapsed,
            ops_per_second=iv_iters / iv_elapsed,
            python_version=py_ver,
            platform_info=plat,
        ),
    ]
