"""Project 22 adapter: European option valuation, Greeks and implied volatility.

Translation over the sibling ``european-options-pricing-engine``
(``options_engine``): pricing and implied-vol inversion go through
``PricingService.price`` / ``PricingService.implied_volatility`` so the
sibling's contract and market-data validation, model routing (BSM for
spot/index, Black-76 for futures) and solver bounds apply unchanged.

Inputs are supplied by the caller (the sibling takes them directly; its
fixture chain is exposed only as reference data through ``fixture_chain``).
Results are analytics payloads of floats and always state that a model price
is not a tradable quote.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any, Optional

from options_engine.config import load_config
from options_engine.models import (
    ContractSpec,
    Currency,
    DayCountConvention,
    ExerciseStyle,
    MarketDataProvenance,
    MarketDataSnapshot,
    OptionType,
    PricingRequest,
    UnderlyingType,
)
from options_engine.service import PricingService
from options_engine.validation import (
    ImpliedVolConvergenceError,
    NoArbitrageViolationError,
    OptionsEngineError,
    StaleMarketDataError,
    UnsupportedExerciseStyleError,
)
from options_engine.validation import ValidationError as SiblingValidationError

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    PlatformError,
    StaleData,
    ValidationFailure,
)
from uk_trading.domain.hashing import file_sha256
from uk_trading.domain.models import AdapterEvidence, AssetClass, Instrument
from uk_trading.domain.money import to_decimal
from uk_trading.integrations.base import IntegrationAdapter

DISCLAIMER = (
    "Model price from stated assumptions on supplied inputs; not a tradable or executable quote."
)
PROVENANCE_SOURCE = "uk-trading-platform:supplied-inputs"
PROVENANCE_LICENCE = "synthetic (caller-supplied offline inputs)"
UNDERLYING_KEY = "options"
# a date-only Instrument.expiry is taken at the sibling fixture's FTSE 100 expiry time
EXPIRY_TIME_UTC = time(10, 15)


class OptionsAnalyticsAdapter(IntegrationAdapter):
    project_number = 22
    project_dir = "european-options-pricing-engine"
    capability = "OptionsAnalyticsAdapter"
    responsibility = "European option valuation and Greeks"
    required_proof = "model assumptions, implied vol and numerical reference checks"
    operations = ["price_option", "implied_vol", "parity_check", "fixture_chain"]
    limitations = [
        "European exercise only; American/Bermudan contracts are rejected with CAPABILITY_UNSUPPORTED",
        "Black-Scholes-Merton with continuous dividend yield for EQUITY / EQUITY_INDEX underlyings, Black-76 for "
        "FUTURES; flat volatility, flat continuously-compounded rate, ACT/365F time to expiry",
        "model prices are not tradable quotes; no bid/ask, no early exercise, no discrete dividends, no smile",
        "expired contracts (valuation_time after expiry) are rejected rather than priced at intrinsic",
        "implied volatility is solved inside the sibling's bracket (1e-6..5.0, widened to 15.0 if needed); a price "
        "outside European no-arbitrage bounds or a non-converging solve is a VALIDATION_ERROR",
        "currencies limited to GBP, GBX, EUR and USD (sibling enum)",
        "with a flagship instrument, underlying/multiplier/currency come from it (venue_ids['options'] = underlying); "
        "strike and option type are always explicit, and a date-only expiry is taken at 10:15 UTC",
        "spot, rate, dividend yield and volatility are caller inputs; the sibling's option-chain fixture "
        "(clock 2026-06-15T10:00Z) is reference data only",
    ]

    # -- sibling wiring ----------------------------------------------------

    def _service(self) -> PricingService:
        try:
            return PricingService(config=load_config(self.fixture_path("configs", "default.json")))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise IntegrationFailure(f"{self.capability}: sibling configuration unreadable: {exc}") from exc

    def _call(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except UnsupportedExerciseStyleError as exc:
            raise CapabilityUnsupported(str(exc)) from exc
        except StaleMarketDataError as exc:
            raise StaleData(str(exc)) from exc
        except (SiblingValidationError, NoArbitrageViolationError, ImpliedVolConvergenceError) as exc:
            raise ValidationFailure(str(exc), details={"sibling_error": exc.error_code}) from exc
        except OptionsEngineError as exc:
            raise IntegrationFailure(f"{self.capability}: sibling failed: {exc}") from exc
        except (ValueError, ArithmeticError) as exc:
            raise ValidationFailure(f"option inputs rejected by the sibling model: {exc}") from exc

    @staticmethod
    def _number(value: Any, field: str) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
            raise ValidationFailure(f"{field} must be a number")
        number = float(value)
        if not math.isfinite(number):
            raise ValidationFailure(f"{field} must be finite")
        return number

    def _contract_and_market(
        self,
        *,
        option_type: str,
        strike: Any,
        expiry: Optional[datetime],
        valuation_time: datetime,
        spot_or_forward: Any,
        risk_free_rate: Any,
        dividend_yield: Any,
        volatility: Any,
        underlying: str,
        underlying_type: str,
        multiplier: Any,
        currency: str,
        exercise_style: str,
        contract_id: Optional[str],
        instrument: Optional[Instrument] = None,
    ) -> dict[str, Any]:
        if instrument is not None:
            # flagship reference data wins over the keyword defaults
            if instrument.asset_class != AssetClass.OPTION:
                raise CapabilityUnsupported(
                    f"{instrument.instrument_id}: {instrument.asset_class.value} is not an option",
                    details={"instrument_id": instrument.instrument_id},
                )
            mapped = instrument.venue_ids.get(UNDERLYING_KEY)
            if not mapped:
                raise ValidationFailure(
                    f"{instrument.instrument_id}: venue_ids['{UNDERLYING_KEY}'] must name the option underlying",
                )
            underlying = mapped
            multiplier = instrument.multiplier
            currency = instrument.settlement_currency
            contract_id = contract_id or instrument.instrument_id
            if expiry is None and instrument.expiry is not None:
                expiry = datetime.combine(instrument.expiry, EXPIRY_TIME_UTC, tzinfo=timezone.utc)
        for name, stamp in (("expiry", expiry), ("valuation_time", valuation_time)):
            if not isinstance(stamp, datetime) or stamp.tzinfo is None:
                raise ValidationFailure(f"{name} must be a timezone-aware datetime")
        assert expiry is not None
        if valuation_time > expiry:
            raise ValidationFailure(
                "option has expired: valuation_time is after expiry (negative time to expiry)",
                details={"expiry": expiry.isoformat(), "valuation_time": valuation_time.isoformat()},
            )
        try:
            contract = ContractSpec(
                contract_id=contract_id or f"{underlying}_{expiry:%Y%m%d}_{option_type[:1].upper()}{strike}",
                underlying=str(underlying),
                underlying_type=UnderlyingType(str(underlying_type).upper()),
                option_type=OptionType(str(option_type).upper()),
                strike=to_decimal(strike, field="strike"),
                expiry=expiry,
                exercise_style=ExerciseStyle(str(exercise_style).upper()),
                currency=Currency(str(currency).upper()),
                multiplier=to_decimal(multiplier, field="multiplier"),
                day_count=DayCountConvention.ACT_365F,
            )
        except ValueError as exc:
            raise ValidationFailure(f"unsupported option contract term: {exc}") from exc
        market = MarketDataSnapshot(
            underlying=str(underlying),
            spot_or_forward=self._number(spot_or_forward, "spot_or_forward"),
            risk_free_rate=self._number(risk_free_rate, "risk_free_rate"),
            dividend_yield=self._number(dividend_yield, "dividend_yield"),
            volatility=self._number(volatility, "volatility"),
            provenance=MarketDataProvenance(
                source=PROVENANCE_SOURCE,
                as_of=valuation_time,
                revision="1",
                licence=PROVENANCE_LICENCE,
            ),
        )
        return {"contract": contract, "market": market}

    @staticmethod
    def _assumptions(contract: ContractSpec, market: MarketDataSnapshot, model: str) -> dict[str, Any]:
        futures = contract.underlying_type == UnderlyingType.FUTURES
        return {
            "model": model,
            "exercise_style": contract.exercise_style.value,
            "underlying_type": contract.underlying_type.value,
            "underlying_input": "futures/forward price" if futures else "spot price",
            "volatility": "flat lognormal, annualised",
            "rates": "flat continuously-compounded risk-free rate",
            "dividends": "not applicable (Black-76)" if futures else "continuous dividend yield",
            "day_count": contract.day_count.value,
            "risk_free_rate": market.risk_free_rate,
            "dividend_yield": market.dividend_yield,
            "greek_units": {
                "delta": "per 1.0 move in the underlying",
                "gamma": "per 1.0 move squared",
                "vega": "per 1.00 (100 vol points); vega_per_1pct per vol point",
                "theta": "per year; theta_per_day per calendar day (/365)",
                "rho": "per 1.00 rate; rho_per_1bp per basis point",
            },
        }

    # -- operations ----------------------------------------------------------

    def price_option(
        self,
        *,
        option_type: str,
        strike: Decimal,
        expiry: Optional[datetime] = None,
        valuation_time: datetime,
        spot_or_forward: float,
        volatility: float,
        risk_free_rate: float,
        dividend_yield: float = 0.0,
        underlying: str = "UKX",
        underlying_type: str = "EQUITY_INDEX",
        multiplier: Decimal = Decimal("10"),
        currency: str = "GBP",
        exercise_style: str = "EUROPEAN",
        contract_id: Optional[str] = None,
        instrument: Optional[Instrument] = None,
    ) -> dict[str, Any]:
        """Model price and analytic Greeks for one European option, with the assumptions used."""
        built = self._contract_and_market(
            option_type=option_type, strike=strike, expiry=expiry, valuation_time=valuation_time,
            spot_or_forward=spot_or_forward, risk_free_rate=risk_free_rate, dividend_yield=dividend_yield,
            volatility=volatility, underlying=underlying, underlying_type=underlying_type, multiplier=multiplier,
            currency=currency, exercise_style=exercise_style, contract_id=contract_id, instrument=instrument,
        )
        contract: ContractSpec = built["contract"]
        market: MarketDataSnapshot = built["market"]
        service = self._service()
        result = self._call(
            service.price,
            PricingRequest(
                contract=contract,
                market=market,
                valuation_time=valuation_time,
                correlation_id=f"ukt-opt-{contract.contract_id}",
            ),
        )
        return {
            "contract_id": result.contract_id,
            "option_type": contract.option_type.value,
            "strike": str(contract.strike),
            "expiry": contract.expiry.isoformat(),
            "valuation_time": valuation_time.isoformat(),
            "currency": result.currency.value,
            "multiplier": str(contract.multiplier),
            "model": result.model.value,
            "unit_price": result.unit_price,
            "unit_price_rounded": str(result.unit_price_decimal),
            "contract_value": str(result.contract_value),
            "intrinsic_value": result.intrinsic_value,
            "time_value": result.time_value,
            "time_to_expiry_years": result.time_to_expiry_years,
            "forward_price": result.forward_price,
            "discount_factor": result.discount_factor,
            "d1": result.d1,
            "d2": result.d2,
            "greeks": result.greeks.to_dict(),
            "inputs": {
                "spot_or_forward": market.spot_or_forward,
                "volatility": market.volatility,
                "risk_free_rate": market.risk_free_rate,
                "dividend_yield": market.dividend_yield,
            },
            "assumptions": self._assumptions(contract, market, result.model.value),
            "warnings": list(result.warnings),
            "config_version": result.config_version,
            "tradable": False,
            "disclaimer": DISCLAIMER,
        }

    def implied_vol(
        self,
        *,
        market_price: float,
        option_type: str,
        strike: Decimal,
        expiry: Optional[datetime] = None,
        valuation_time: datetime,
        spot_or_forward: float,
        risk_free_rate: float,
        dividend_yield: float = 0.0,
        underlying: str = "UKX",
        underlying_type: str = "EQUITY_INDEX",
        multiplier: Decimal = Decimal("10"),
        currency: str = "GBP",
        exercise_style: str = "EUROPEAN",
        contract_id: Optional[str] = None,
        instrument: Optional[Instrument] = None,
    ) -> dict[str, Any]:
        """Implied volatility for an observed option price; fails with ``ValidationFailure`` if unsolvable."""
        built = self._contract_and_market(
            option_type=option_type, strike=strike, expiry=expiry, valuation_time=valuation_time,
            spot_or_forward=spot_or_forward, risk_free_rate=risk_free_rate, dividend_yield=dividend_yield,
            volatility=0.0, underlying=underlying, underlying_type=underlying_type, multiplier=multiplier,
            currency=currency, exercise_style=exercise_style, contract_id=contract_id, instrument=instrument,
        )
        contract: ContractSpec = built["contract"]
        market: MarketDataSnapshot = built["market"]
        service = self._service()
        tolerances = service.config.numerical_tolerances
        result = self._call(
            service.implied_volatility,
            contract,
            market,
            self._number(market_price, "market_price"),
            valuation_time=valuation_time,
            correlation_id=f"ukt-iv-{contract.contract_id}",
        )
        return {
            "contract_id": result.contract_id,
            "model": result.model.value,
            "market_price": result.market_price,
            "implied_volatility": result.implied_volatility,
            "model_price": result.model_price,
            "price_error": result.price_error,
            "iterations": result.iterations,
            "method": result.method,
            "no_arbitrage_bounds": {"lower": result.lower_bound, "upper": result.upper_bound},
            "solver": {
                "min_vol": tolerances.iv_min_vol,
                "max_vol": tolerances.iv_max_vol,
                "max_vol_after_bracket_expansion": 15.0,
                "price_tolerance": tolerances.iv_price_tol,
                "vol_tolerance": tolerances.iv_vol_tol,
                "max_iterations": tolerances.iv_max_iterations,
            },
            "assumptions": self._assumptions(contract, market, result.model.value),
            "tradable": False,
            "disclaimer": DISCLAIMER,
        }

    def parity_check(
        self,
        *,
        strike: Decimal,
        expiry: datetime,
        valuation_time: datetime,
        spot_or_forward: float,
        volatility: float,
        risk_free_rate: float,
        dividend_yield: float = 0.0,
        underlying: str = "UKX",
        underlying_type: str = "EQUITY_INDEX",
        multiplier: Decimal = Decimal("10"),
        currency: str = "GBP",
    ) -> dict[str, Any]:
        """Put-call parity and implied-vol round trip on the sibling's call and put prices.

        Parity: ``C - P = DF x (F - K)`` with the sibling's own forward and discount factor.
        Round trip: the implied vol of each model price must return the input volatility.
        """
        common = dict(
            strike=strike, expiry=expiry, valuation_time=valuation_time, spot_or_forward=spot_or_forward,
            risk_free_rate=risk_free_rate, dividend_yield=dividend_yield, underlying=underlying,
            underlying_type=underlying_type, multiplier=multiplier, currency=currency,
        )
        call = self.price_option(option_type="CALL", volatility=volatility, **common)
        put = self.price_option(option_type="PUT", volatility=volatility, **common)
        tolerances = self._service().config.numerical_tolerances
        lhs = call["unit_price"] - put["unit_price"]
        rhs = call["discount_factor"] * (call["forward_price"] - float(to_decimal(strike, field="strike")))
        iv_call = self.implied_vol(market_price=call["unit_price"], option_type="CALL", **common)
        iv_put = self.implied_vol(market_price=put["unit_price"], option_type="PUT", **common)
        vol = self._number(volatility, "volatility")
        round_trip_error = max(
            abs(iv_call["implied_volatility"] - vol), abs(iv_put["implied_volatility"] - vol)
        )
        return {
            "model": call["model"],
            "call_price": call["unit_price"],
            "put_price": put["unit_price"],
            "call_minus_put": lhs,
            "discounted_forward_minus_strike": rhs,
            "parity_error": lhs - rhs,
            "parity_tolerance": tolerances.parity_abs_tol,
            "parity_holds": abs(lhs - rhs) <= tolerances.parity_abs_tol,
            "implied_vol_call": iv_call["implied_volatility"],
            "implied_vol_put": iv_put["implied_volatility"],
            "round_trip_error": round_trip_error,
            "round_trip_tolerance": 1e-8,
            "round_trip_holds": round_trip_error <= 1e-8,
            "tradable": False,
            "disclaimer": DISCLAIMER,
        }

    def fixture_chain(self) -> dict[str, Any]:
        """The sibling's synthetic option chain (reference contracts and inputs) with its clock and hash."""
        path = self.fixture_path("fixtures", "uk_eu_option_chain.json")
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            contracts: list[dict[str, Any]] = [
                {**item["contract"], "market": dict(item["market"])} for item in raw["contracts"]
            ]
            return {
                "valuation_time": raw["valuation_time"],
                "provenance": raw["provenance"],
                "sha256": file_sha256(path),
                "contracts": contracts,
            }
        except (KeyError, ValueError, TypeError) as exc:
            raise IntegrationFailure(f"{self.capability}: sibling option chain unreadable: {exc}") from exc

    # -- evidence ----------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        """Hull ATM reference price, the sibling benchmark suite, parity and implied-vol round trip."""
        valuation = datetime(2026, 6, 15, 10, 0, tzinfo=timezone.utc)
        hull = dict(
            strike=Decimal("100"), expiry=valuation + timedelta(days=365), valuation_time=valuation,
            spot_or_forward=100.0, risk_free_rate=0.05, dividend_yield=0.0, underlying="REF",
            underlying_type="EQUITY", multiplier=Decimal("1"),
        )
        try:
            call = self.price_option(option_type="CALL", volatility=0.2, **hull)
            parity = self.parity_check(volatility=0.2, **hull)
            suite = self._call(self._service().run_benchmarks)
            try:
                self.price_option(option_type="CALL", volatility=-0.2, **hull)
                negative_vol = "NOT REJECTED"
            except ValidationFailure as exc:
                negative_vol = exc.code
        except PlatformError:
            raise
        results = list(getattr(suite, "results", []))
        summary = {
            "model": call["model"],
            "hull_atm_call_price": round(call["unit_price"], 10),
            "hull_atm_call_reference": 10.4505835722,
            "hull_atm_call_delta": round(call["greeks"]["delta"], 10),
            "parity_error": round(parity["parity_error"], 12),
            "parity_holds": parity["parity_holds"],
            "implied_vol_round_trip_error": round(parity["round_trip_error"], 12),
            "round_trip_holds": parity["round_trip_holds"],
            "sibling_benchmark_cases": len(results),
            "sibling_benchmarks_passed": bool(getattr(suite, "all_passed", False)),
            "negative_volatility_rejection": negative_vol,
            "tradable": call["tradable"],
        }
        ok = (
            abs(call["unit_price"] - 10.4505835722) < 1e-9
            and parity["parity_holds"]
            and parity["round_trip_holds"]
            and summary["sibling_benchmarks_passed"]
            and negative_vol == "VALIDATION_ERROR"
        )
        if not ok:
            raise IntegrationFailure(f"{self.capability}: self-check failed", details={"summary": summary})
        return self.evidence(
            invoked=[
                "options_engine.config.load_config(configs/default.json)",
                "options_engine.service.PricingService.price",
                "options_engine.service.PricingService.implied_volatility",
                "options_engine.service.PricingService.run_benchmarks(fixtures/quantlib_reference_benchmarks.json)",
            ],
            summary=summary,
        )
