"""Project 23 adapter: LME-style metal forward valuation, carry and margin.

Translation over the sibling ``london-metals-trading-simulator`` (``lme_sim``):
prompt dates are validated by its ``PromptCalendar``, lots and tonnes by its
``ContractSpec``, the forward curve comes from its
``SyntheticMarketGenerator`` and positions, carry and initial margin from its
``PortfolioLedger``. Contracts are the sibling's synthetic, non
exchange-certified specifications (``CU_SYN``, ``AL_SYN``, ``NI_SYN``), priced
in USD per tonne.

Amounts in result dictionaries are the sibling's exact ``Decimal`` values
rendered as strings (USD, 2dp, ROUND_HALF_EVEN).
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Optional

from lme_sim.calendar import PromptCalendar
from lme_sim.contracts import ContractRegistry, ContractSpec, LotRoundingMode
from lme_sim.ledger import FillRecord, PortfolioLedger
from lme_sim.market import MarketSnapshot, SyntheticMarketGenerator
from lme_sim.types import OrderSide

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    PlatformError,
    ValidationFailure,
)
from uk_trading.domain.models import AdapterEvidence, AssetClass, Instrument
from uk_trading.domain.money import to_decimal
from uk_trading.integrations.base import IntegrationAdapter

SYMBOL_KEY = "metals"
SYNTHETIC_SUFFIX = "_SYN"
REGIMES = ("contango", "backwardation", "flat")


class MetalsSimulationAdapter(IntegrationAdapter):
    project_number = 23
    project_dir = "london-metals-trading-simulator"
    capability = "MetalsSimulationAdapter"
    responsibility = "Metals forward and carry simulation"
    required_proof = "prompt date, contract multiplier and margin accounting"
    operations = ["contract_spec", "validate_prompt", "value_forward", "margin_account"]
    limitations = [
        "synthetic LME-inspired contracts only (CU_SYN 25t, AL_SYN 25t, NI_SYN 6t per lot, USD per tonne); "
        "not exchange-certified; other metals and metal options are rejected with CAPABILITY_UNSUPPORTED",
        "simplified prompt calendar: Cash T+2, daily to 3M, Wednesdays to 6M, third Wednesdays to 15M; the holiday "
        "fixture covers 2026-2027 only, so later prompt dates are checked against weekends only",
        "forward curve is the sibling's deterministic generator: mid = cash x (1 + slope_bps/10000 x days_from_cash/30) "
        "snapped to tick; the cash price is the fixture reference unless a flagship cash price is supplied",
        "margin is the sibling's flat model: 10% of notional on net outright lots, 75% credit on matched calendar "
        "spreads per metal (not LME Clear SPAN)",
        "carry is financing at 5.25% ACT/365 on signed notional plus warehouse rent on long tonnage only",
        "whole lots only; USD only (no GBP translation - use the ledger/FX adapters for that)",
    ]

    # -- sibling wiring ----------------------------------------------------

    def _load(self) -> tuple[ContractRegistry, PromptCalendar, dict[str, Any]]:
        try:
            registry = ContractRegistry.from_json_file(self.fixture_path("fixtures", "contracts.json"))
            calendar = PromptCalendar.from_json_file(self.fixture_path("fixtures", "holidays.json"))
            config = json.loads(self.fixture_path("configs", "default.json").read_text(encoding="utf-8"))
        except (OSError, KeyError, ValueError, TypeError) as exc:
            raise IntegrationFailure(f"{self.capability}: sibling fixtures unreadable: {exc}") from exc
        return registry, calendar, config

    @staticmethod
    def _symbol(metal: Optional[str], instrument: Optional[Instrument]) -> str:
        """Sibling contract symbol; a bare metal code such as ``CU`` means the synthetic ``CU_SYN``."""
        raw = MetalsSimulationAdapter._raw_symbol(metal, instrument)
        return raw if raw.endswith(SYNTHETIC_SUFFIX) else f"{raw}{SYNTHETIC_SUFFIX}"

    @staticmethod
    def _raw_symbol(metal: Optional[str], instrument: Optional[Instrument]) -> str:
        if instrument is not None:
            if instrument.asset_class != AssetClass.METAL_FORWARD:
                raise CapabilityUnsupported(
                    f"{instrument.instrument_id}: {instrument.asset_class.value} is not a metal forward",
                    details={"instrument_id": instrument.instrument_id},
                )
            mapped = instrument.venue_ids.get(SYMBOL_KEY)
            if not mapped:
                raise ValidationFailure(
                    f"{instrument.instrument_id}: venue_ids['{SYMBOL_KEY}'] must name a sibling metal (e.g. CU or CU_SYN)",
                )
            if metal is not None and metal != mapped:
                raise ValidationFailure("metal argument and instrument mapping differ")
            return mapped
        if not metal:
            raise ValidationFailure("a metal symbol or a metal-forward instrument is required")
        return str(metal)

    def _spec(self, registry: ContractRegistry, symbol: str, instrument: Optional[Instrument] = None) -> ContractSpec:
        if not registry.contains(symbol):
            raise CapabilityUnsupported(
                f"metal contract {symbol!r} is not modelled by the sibling simulator",
                details={"supported": registry.symbols()},
            )
        spec = registry.get(symbol)
        if instrument is not None:
            if instrument.multiplier != Decimal(spec.tonnes_per_lot) or instrument.settlement_currency != spec.currency:
                raise ValidationFailure(
                    f"{instrument.instrument_id}: multiplier/currency differ from {symbol} "
                    f"({spec.tonnes_per_lot} t/lot, {spec.currency})",
                    details={"multiplier": str(instrument.multiplier), "currency": instrument.settlement_currency},
                )
        return spec

    @staticmethod
    def _spec_dict(spec: ContractSpec) -> dict[str, Any]:
        return {
            "symbol": spec.symbol,
            "name": spec.name,
            "inspired_by": spec.inspired_by,
            "currency": spec.currency,
            "price_unit": f"{spec.currency} per tonne",
            "tonnes_per_lot": spec.tonnes_per_lot,
            "contract_multiplier": str(Decimal(spec.tonnes_per_lot)),
            "tick_size": str(spec.tick_size),
            "reference_cash_price": str(spec.reference_cash_price),
            "warehouse_rent_per_tonne_day": str(spec.warehouse_rent_per_tonne_day),
            "exchange_certified": spec.exchange_certified,
        }

    @staticmethod
    def _lots(spec: ContractSpec, lots: Any, tonnes: Any) -> int:
        if (lots is None) == (tonnes is None):
            raise ValidationFailure("give exactly one of lots or tonnes")
        if tonnes is not None:
            quantity = to_decimal(tonnes, field="tonnes")
            try:
                whole, _ = spec.tonnes_to_lots(abs(quantity), LotRoundingMode.STRICT)
            except (ValueError, TypeError) as exc:
                raise ValidationFailure(str(exc)) from exc
            return whole if quantity > 0 else -whole
        if isinstance(lots, bool) or not isinstance(lots, int):
            raise ValidationFailure(f"lots must be a whole (signed) number of lots; got {lots!r}")
        if lots == 0:
            raise ValidationFailure("lots must be non-zero")
        return lots

    def _check_prompt(
        self, calendar: PromptCalendar, prompt_date: date, valuation_date: date
    ) -> tuple[str, list[str]]:
        if not isinstance(prompt_date, date) or not isinstance(valuation_date, date):
            raise ValidationFailure("prompt_date and valuation_date must be dates")
        result = calendar.validate_prompt_date(prompt_date, valuation_date)
        if not result.valid:
            raise ValidationFailure(
                f"invalid prompt date: {result.reason}",
                details={"prompt_date": prompt_date.isoformat(), "valuation_date": valuation_date.isoformat()},
            )
        warnings: list[str] = []
        covered = max((h.year for h in calendar.holidays), default=None)
        if covered is not None and prompt_date.year > covered:
            warnings.append(
                f"prompt date {prompt_date.isoformat()} is beyond the {calendar.calendar_name} holiday fixture "
                f"(to {covered}); only weekends were checked"
            )
        return str(result.tenor_bucket), warnings

    def _market(
        self,
        registry: ContractRegistry,
        calendar: PromptCalendar,
        config: dict[str, Any],
        *,
        valuation_date: date,
        as_of: datetime,
        regime: str,
        curve_slope_bps_per_month: Optional[Decimal],
        cash_prices: dict[str, Decimal],
    ) -> tuple[ContractRegistry, MarketSnapshot]:
        if regime not in REGIMES:
            raise ValidationFailure(f"unsupported curve regime {regime!r}", details={"supported": list(REGIMES)})
        if not isinstance(as_of, datetime) or as_of.tzinfo is None:
            raise ValidationFailure("as_of must be a timezone-aware datetime")
        specs = []
        for spec in registry.all():
            price = cash_prices.get(spec.symbol)
            if price is not None:
                if not spec.is_valid_price(price):
                    raise ValidationFailure(
                        f"cash price {price} for {spec.symbol} must be positive and a multiple of tick {spec.tick_size}",
                    )
                spec = replace(spec, reference_cash_price=price)
            specs.append(spec)
        priced_registry = ContractRegistry(specs, provenance=registry.provenance)
        market_cfg = config.get("market_generator", {})
        generator = SyntheticMarketGenerator(
            contracts=priced_registry,
            calendar=calendar,
            seed=int(market_cfg.get("seed", 20260615)),
            depth_levels=int(market_cfg.get("depth_levels", 5)),
        )
        try:
            snapshot = generator.generate_snapshot(
                snapshot_id=f"ukt-metals-{valuation_date.isoformat()}",
                valuation_date=valuation_date,
                as_of_utc=as_of,
                regime=regime,
                curve_slope_bps_per_month=curve_slope_bps_per_month,
            )
        except (ValueError, TypeError) as exc:
            raise ValidationFailure(f"sibling rejected the curve inputs: {exc}") from exc
        return priced_registry, snapshot

    def _ledger(self, registry: ContractRegistry, config: dict[str, Any], account_equity: Optional[Decimal]) -> PortfolioLedger:
        carry_cfg = config.get("carry_assumptions", {})
        margin_cfg = config.get("margin_model", {})
        cash = to_decimal(account_equity, field="account_equity") if account_equity is not None else to_decimal(
            str(config.get("initial_cash_usd", "5000000.00")), field="initial_cash_usd"
        )
        return PortfolioLedger(
            contracts=registry,
            initial_cash_usd=cash,
            annual_financing_rate=to_decimal(str(carry_cfg.get("annual_financing_rate", "0.0525"))),
            day_count_basis=int(carry_cfg.get("day_count_basis", 365)),
            outright_im_rate=to_decimal(str(margin_cfg.get("outright_initial_margin_rate", "0.10"))),
            spread_margin_credit=to_decimal(str(margin_cfg.get("spread_margin_credit", "0.75"))),
        )

    # -- operations ----------------------------------------------------------

    def contract_spec(self, metal: Optional[str] = None, *, instrument: Optional[Instrument] = None) -> dict[str, Any]:
        """Lot size (contract multiplier), tick, currency and carry inputs for a supported synthetic metal."""
        registry, calendar, config = self._load()
        spec = self._spec(registry, self._symbol(metal, instrument), instrument)
        out = self._spec_dict(spec)
        out["venue_ids_key"] = SYMBOL_KEY
        out["supported_symbols"] = registry.symbols()
        out["fixture"] = {
            "contracts": registry.provenance,
            "calendar": calendar.calendar_name,
            "holiday_years": sorted({h.year for h in calendar.holidays}),
            "config_version": str(config.get("config_version")),
        }
        return out

    def validate_prompt(self, prompt_date: date, valuation_date: date) -> dict[str, Any]:
        """Check a prompt date against the sibling prompt calendar; invalid dates raise ``ValidationFailure``."""
        _, calendar, _ = self._load()
        bucket, warnings = self._check_prompt(calendar, prompt_date, valuation_date)
        return {
            "prompt_date": prompt_date.isoformat(),
            "valuation_date": valuation_date.isoformat(),
            "valid": True,
            "tenor_bucket": bucket,
            "cash_prompt_date": calendar.cash_date(valuation_date).isoformat(),
            "three_month_date": calendar.three_month_date(valuation_date).isoformat(),
            "calendar": calendar.calendar_name,
            "warnings": warnings,
        }

    def margin_account(
        self,
        positions: list[dict[str, Any]],
        *,
        valuation_date: date,
        as_of: datetime,
        regime: str = "contango",
        curve_slope_bps_per_month: Optional[Decimal] = None,
        cash_prices: Optional[dict[str, Decimal]] = None,
        carry_days: int = 0,
        account_equity: Optional[Decimal] = None,
    ) -> dict[str, Any]:
        """Mark a set of forward positions, compute carry and initial margin in the sibling ledger.

        ``positions`` rows: ``{"metal" | "instrument", "lots" | "tonnes" (signed), "prompt_date",
        "entry_price"}`` with ``entry_price`` in USD per tonne. ``cash_prices`` optionally overrides the
        fixture cash price per symbol; ``account_equity`` (USD) defaults to the sibling config cash.
        """
        if isinstance(carry_days, bool) or not isinstance(carry_days, int) or carry_days < 0:
            raise ValidationFailure("carry_days must be a non-negative whole number of days")
        if not positions:
            raise ValidationFailure("at least one position is required")
        registry, calendar, config = self._load()
        slope = to_decimal(curve_slope_bps_per_month, field="curve_slope_bps_per_month") if curve_slope_bps_per_month is not None else None
        overrides = {
            self._symbol(str(k), None): to_decimal(v, field=f"cash_prices[{k}]") for k, v in (cash_prices or {}).items()
        }
        for symbol in overrides:
            self._spec(registry, symbol)

        parsed = []
        warnings: list[str] = []
        try:
            for index, row in enumerate(positions):
                instrument = row.get("instrument")
                spec = self._spec(registry, self._symbol(row.get("metal"), instrument), instrument)
                lots = self._lots(spec, row.get("lots"), row.get("tonnes"))
                prompt = row["prompt_date"]
                bucket, prompt_warnings = self._check_prompt(calendar, prompt, valuation_date)
                warnings.extend(prompt_warnings)
                entry = to_decimal(row["entry_price"], field=f"positions[{index}].entry_price")
                if not spec.is_valid_price(entry):
                    raise ValidationFailure(
                        f"entry price {entry} for {spec.symbol} must be positive and a multiple of tick {spec.tick_size}",
                    )
                parsed.append((spec.symbol, lots, prompt, entry, bucket))
        except (KeyError, AttributeError, TypeError) as exc:
            raise ValidationFailure(f"malformed metal position: {exc!r}") from exc

        priced_registry, snapshot = self._market(
            registry, calendar, config, valuation_date=valuation_date, as_of=as_of, regime=regime,
            curve_slope_bps_per_month=slope, cash_prices=overrides,
        )
        ledger = self._ledger(priced_registry, config, account_equity)
        try:
            for index, (symbol, lots, prompt, entry, _) in enumerate(parsed):
                spec = priced_registry.get(symbol)
                ledger.record_fill(
                    FillRecord(
                        fill_id=f"UKT-FILL-{index + 1:04d}",
                        order_id=f"UKT-ORD-{index + 1:04d}",
                        correlation_id="ukt-metals",
                        timestamp_utc=as_of.astimezone(timezone.utc),
                        symbol=symbol,
                        prompt_date=prompt,
                        side=OrderSide.BUY if lots > 0 else OrderSide.SELL,
                        lots=abs(lots),
                        tonnes=spec.lots_to_tonnes(abs(lots)),
                        price=entry,
                        notional_usd=spec.notional_value(lots, entry),
                    )
                )
            carry = ledger.accrue_carry(as_of.astimezone(timezone.utc), snapshot, days=carry_days) if carry_days > 0 else None
            summary = ledger.summary(snapshot)
        except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
            raise IntegrationFailure(f"{self.capability}: sibling ledger failed: {exc}") from exc

        rows = []
        for pos in ledger.open_positions():
            spec = priced_registry.get(pos.symbol)
            curve = snapshot.get_curve(pos.symbol)
            mark = curve.mid_price_for_prompt(pos.prompt_date)
            rows.append(
                {
                    "symbol": pos.symbol,
                    "prompt_date": pos.prompt_date.isoformat(),
                    "days_from_cash": (pos.prompt_date - curve.cash_prompt).days,
                    "net_lots": pos.net_lots,
                    "net_tonnes": str(pos.net_tonnes),
                    "contract_multiplier": str(Decimal(spec.tonnes_per_lot)),
                    "avg_entry_price": str(pos.avg_entry_price),
                    "forward_mark": str(mark),
                    "notional_usd": str(spec.notional_value(pos.net_lots, mark)),
                    "unrealised_pnl_usd": str(pos.unrealized_pnl(mark)),
                }
            )
        curves = {}
        for symbol in sorted({p[0] for p in parsed}):
            curve = snapshot.get_curve(symbol)
            cash_d, cash_px = curve.tenor_points["CASH"]
            three_d, three_px = curve.tenor_points["3M"]
            curves[symbol] = {
                "regime": curve.regime,
                "slope_bps_per_month": str(curve.slope_bps_per_month),
                "cash_prompt_date": cash_d.isoformat(),
                "cash_price": str(cash_px),
                "three_month_date": three_d.isoformat(),
                "three_month_price": str(three_px),
                "cash_to_3m_spread": str(curve.calendar_spread(cash_d, three_d)),
                "cash_price_source": "supplied" if symbol in overrides else "sibling fixture reference_cash_price",
                "contract": self._spec_dict(priced_registry.get(symbol)),
            }
        return {
            "currency": "USD",
            "valuation_date": valuation_date.isoformat(),
            "as_of": as_of.isoformat(),
            "positions": rows,
            "curves": curves,
            "unrealised_pnl_usd": str(summary.unrealized_pnl_usd),
            "realised_pnl_usd": str(summary.realized_pnl_usd),
            "carry": None
            if carry is None
            else {
                "days": carry.days,
                "financing_usd": str(carry.financing_cost_usd),
                "warehouse_rent_usd": str(carry.warehouse_rent_usd),
                "total_usd": str(carry.total_carry_usd),
                "sign": "negative = cost",
            },
            "margin": {
                "initial_margin_usd": str(summary.initial_margin_usd),
                "model": "flat rate on net outright notional with calendar-spread credit per metal",
                "outright_initial_margin_rate": str(ledger.outright_im_rate),
                "spread_margin_credit": str(ledger.spread_margin_credit),
                "account_equity_start_usd": str(summary.initial_cash_usd),
                "cash_balance_usd": str(summary.cash_balance_usd),
                "net_equity_usd": str(summary.net_equity_usd),
                "margin_utilisation": str(summary.margin_utilization_ratio),
                "cash_reconciled": summary.reconciled,
                "cash_reconciliation_diff_usd": str(summary.reconciliation_diff_usd),
            },
            "financing": {
                "annual_rate": str(ledger.annual_financing_rate),
                "day_count_basis": ledger.day_count_basis,
            },
            "warnings": sorted(set(warnings)),
            "disclaimer": "Synthetic LME-inspired model; not exchange-certified and not a tradable quote.",
        }

    def value_forward(
        self,
        metal: Optional[str] = None,
        *,
        instrument: Optional[Instrument] = None,
        lots: Optional[int] = None,
        tonnes: Optional[Decimal] = None,
        prompt_date: date,
        entry_price: Decimal,
        valuation_date: date,
        as_of: datetime,
        regime: str = "contango",
        curve_slope_bps_per_month: Optional[Decimal] = None,
        cash_price: Optional[Decimal] = None,
        carry_days: int = 0,
        account_equity: Optional[Decimal] = None,
    ) -> dict[str, Any]:
        """Forward mark, unrealised P&L, carry and initial margin for one position (signed lots or tonnes)."""
        symbol = self._symbol(metal, instrument)
        account = self.margin_account(
            [{"metal": metal, "instrument": instrument, "lots": lots, "tonnes": tonnes,
              "prompt_date": prompt_date, "entry_price": entry_price}],
            valuation_date=valuation_date,
            as_of=as_of,
            regime=regime,
            curve_slope_bps_per_month=curve_slope_bps_per_month,
            cash_prices={symbol: cash_price} if cash_price is not None else None,
            carry_days=carry_days,
            account_equity=account_equity,
        )
        position = account["positions"][0]
        prompt = self.validate_prompt(prompt_date, valuation_date)
        out = dict(position)
        out.update(
            {
                "currency": account["currency"],
                "valuation_date": account["valuation_date"],
                "as_of": account["as_of"],
                "tenor_bucket": prompt["tenor_bucket"],
                "curve": account["curves"][symbol],
                "carry": account["carry"],
                "margin": account["margin"],
                "financing": account["financing"],
                "warnings": account["warnings"],
                "disclaimer": account["disclaimer"],
            }
        )
        return out

    # -- evidence ----------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        """Known-answer copper forward on the sibling's 2026-06-15 demo date, plus rejection paths."""
        valuation = date(2026, 6, 15)
        as_of = datetime(2026, 6, 15, 9, 0, tzinfo=timezone.utc)
        try:
            forward = self.value_forward(
                "CU_SYN", lots=10, prompt_date=date(2026, 9, 15), entry_price=Decimal("9402.00"),
                valuation_date=valuation, as_of=as_of, carry_days=1,
            )
            spread = self.margin_account(
                [
                    {"metal": "CU_SYN", "lots": 10, "prompt_date": date(2026, 6, 17), "entry_price": Decimal("9402.00")},
                    {"metal": "CU_SYN", "lots": -10, "prompt_date": date(2026, 9, 15), "entry_price": Decimal("9527.00")},
                ],
                valuation_date=valuation, as_of=as_of,
            )
            try:
                self.validate_prompt(date(2026, 8, 31), valuation)
                holiday = "NOT REJECTED"
            except ValidationFailure as exc:
                holiday = exc.code
            try:
                self.contract_spec("ZN_SYN")
                unsupported = "NOT REJECTED"
            except CapabilityUnsupported as exc:
                unsupported = exc.code
        except PlatformError:
            raise
        summary = {
            "contract": "CU_SYN",
            "tonnes_per_lot": forward["curve"]["contract"]["tonnes_per_lot"],
            "cash_prompt_date": forward["curve"]["cash_prompt_date"],
            "prompt_date": forward["prompt_date"],
            "tenor_bucket": forward["tenor_bucket"],
            "net_tonnes": forward["net_tonnes"],
            "forward_mark": forward["forward_mark"],
            "unrealised_pnl_usd": forward["unrealised_pnl_usd"],
            "initial_margin_usd": forward["margin"]["initial_margin_usd"],
            "carry_1d_usd": forward["carry"]["total_usd"],
            "matched_spread_initial_margin_usd": spread["margin"]["initial_margin_usd"],
            "cash_reconciled": forward["margin"]["cash_reconciled"],
            "holiday_prompt_rejection": holiday,
            "unsupported_metal_rejection": unsupported,
        }
        ok = (
            forward["net_tonnes"] == "250"
            and forward["forward_mark"] == "9527.00"
            and forward["unrealised_pnl_usd"] == "31250.00"
            and forward["margin"]["initial_margin_usd"] == "238175.00"
            and forward["carry"]["total_usd"] == "-480.08"
            and holiday == "VALIDATION_ERROR"
            and unsupported == "CAPABILITY_UNSUPPORTED"
        )
        if not ok:
            raise IntegrationFailure(f"{self.capability}: self-check failed", details={"summary": summary})
        return self.evidence(
            invoked=[
                "lme_sim.contracts.ContractRegistry.from_json_file(fixtures/contracts.json)",
                "lme_sim.calendar.PromptCalendar.from_json_file(fixtures/holidays.json)",
                "lme_sim.calendar.PromptCalendar.validate_prompt_date",
                "lme_sim.contracts.ContractSpec.tonnes_to_lots / lots_to_tonnes / notional_value",
                "lme_sim.market.SyntheticMarketGenerator.generate_snapshot",
                "lme_sim.market.ForwardCurve.mid_price_for_prompt",
                "lme_sim.ledger.PortfolioLedger.record_fill",
                "lme_sim.ledger.PortfolioLedger.accrue_carry",
                "lme_sim.ledger.PortfolioLedger.calculate_initial_margin / summary",
            ],
            summary=summary,
        )
