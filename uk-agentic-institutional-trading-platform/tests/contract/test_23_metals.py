"""Contract tests for project 23: London metals trading simulator.

Required proof: prompt date, contract multiplier and margin accounting.

Expected values are worked out here in ``Decimal`` from the sibling's
documented conventions: 25 tonnes per copper lot, Cash = T+2 London business
days, forward mid = cash x (1 + 45bp x days_from_cash / 30) snapped to the
0.50 tick, 10% initial margin on outright notional with a 75% credit on
matched calendar spreads, financing at 5.25% ACT/365 and 0.55 USD/t/day
warehouse rent on long tonnage. Money is ROUND_HALF_EVEN to cents.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal

import pytest

from tests.helpers import make_instrument
from uk_trading.domain.errors import CapabilityUnsupported, ValidationFailure
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import AssetClass, IntegrationStatus
from uk_trading.integrations.analytics.metals import MetalsSimulationAdapter

pytestmark = pytest.mark.sibling

D = Decimal
UTC = timezone.utc  # noqa: UP017 - datetime.UTC does not exist on Python 3.9
VALUATION = date(2026, 6, 15)  # Monday: the sibling's demo valuation date
AS_OF = datetime(2026, 6, 15, 9, 0, tzinfo=UTC)
CASH_PROMPT = date(2026, 6, 17)  # T+2 business days
THREE_MONTH = date(2026, 9, 15)
TONNES_PER_LOT = D(25)


def cents(value: Decimal) -> Decimal:
    return value.quantize(D("0.01"), rounding=ROUND_HALF_EVEN)


def snap_to_tick(value: Decimal, tick: Decimal = D("0.50")) -> Decimal:
    return (value / tick).quantize(D(1), rounding=ROUND_HALF_EVEN) * tick


def forward_mid(cash: Decimal, days_from_cash: int, slope_bps: Decimal = D(45)) -> Decimal:
    return snap_to_tick(cash * (1 + slope_bps / D(10000) * D(days_from_cash) / D(30)))


@pytest.fixture(scope="module")
def adapter(settings) -> MetalsSimulationAdapter:
    return MetalsSimulationAdapter(settings)


def long_copper(adapter, **overrides) -> dict:
    kwargs = dict(
        lots=10, prompt_date=THREE_MONTH, entry_price=D("9402.00"), valuation_date=VALUATION, as_of=AS_OF, carry_days=1
    )
    kwargs.update(overrides)
    return adapter.value_forward("CU_SYN", **kwargs)


# --------------------------------------------------------------------------
# Contract multiplier
# --------------------------------------------------------------------------


def test_contract_multiplier_and_lot_conversion(adapter):
    spec = adapter.contract_spec("CU_SYN")
    assert spec["tonnes_per_lot"] == 25 and spec["contract_multiplier"] == "25"
    assert spec["currency"] == "USD" and spec["price_unit"] == "USD per tonne"
    assert spec["tick_size"] == "0.50" and spec["exchange_certified"] is False
    assert spec["supported_symbols"] == ["AL_SYN", "CU_SYN", "NI_SYN"]
    assert adapter.contract_spec("CU")["symbol"] == "CU_SYN"  # bare metal code
    assert adapter.contract_spec("NI_SYN")["tonnes_per_lot"] == 6

    by_lots = long_copper(adapter)
    by_tonnes = long_copper(adapter, lots=None, tonnes=D(250))
    assert by_lots["net_lots"] == by_tonnes["net_lots"] == 10
    assert D(by_lots["net_tonnes"]) == 10 * TONNES_PER_LOT == D(250)
    assert by_lots["contract_multiplier"] == "25"
    assert canonical_hash(by_lots) == canonical_hash(by_tonnes)

    short = long_copper(adapter, lots=None, tonnes=D(-100))
    assert short["net_lots"] == -4 and D(short["net_tonnes"]) == D(-100)

    for bad in (dict(lots=None, tonnes=D(30)), dict(lots=1.5), dict(lots=0), dict(lots=True), dict(lots=2, tonnes=D(50)), dict(lots=None)):
        with pytest.raises(ValidationFailure):
            long_copper(adapter, **bad)


# --------------------------------------------------------------------------
# Prompt dates
# --------------------------------------------------------------------------


def test_prompt_date_validation(adapter):
    cash = adapter.validate_prompt(CASH_PROMPT, VALUATION)
    assert cash["valid"] is True and cash["tenor_bucket"] == "CASH"
    assert cash["cash_prompt_date"] == "2026-06-17" and cash["three_month_date"] == "2026-09-15"
    assert adapter.validate_prompt(THREE_MONTH, VALUATION)["tenor_bucket"] == "3M"
    assert adapter.validate_prompt(date(2026, 7, 14), VALUATION)["tenor_bucket"] == "DAILY_0_3M"
    assert adapter.validate_prompt(date(2026, 10, 21), VALUATION)["tenor_bucket"] == "WEEKLY_3_6M"  # a Wednesday
    assert adapter.validate_prompt(date(2027, 3, 17), VALUATION)["tenor_bucket"] == "MONTHLY_6_15M"  # third Wednesday

    invalid = {
        date(2026, 6, 20): "weekend",
        date(2026, 8, 31): "bank holiday",
        date(2026, 6, 16): "earlier than Cash",
        date(2026, 10, 22): "not a valid weekly Wednesday",  # Thursday between 3M and 6M
        date(2027, 3, 10): "not a valid 3rd-Wednesday",  # second Wednesday beyond 6M
        date(2027, 12, 15): "exceeds maximum supported prompt horizon",
    }
    for prompt, reason in invalid.items():
        with pytest.raises(ValidationFailure) as excinfo:
            adapter.validate_prompt(prompt, VALUATION)
        assert excinfo.value.code == "VALIDATION_ERROR"
        assert reason in excinfo.value.message, prompt
        with pytest.raises(ValidationFailure):
            long_copper(adapter, prompt_date=prompt)  # valuation refuses the same dates


# --------------------------------------------------------------------------
# Forward valuation, carry, margin
# --------------------------------------------------------------------------


def test_forward_valuation_known_answer(adapter):
    result = long_copper(adapter)

    days = (THREE_MONTH - CASH_PROMPT).days
    assert days == 90
    mark = forward_mid(D("9400.00"), days)  # 9400 x 1.0135 = 9526.90 -> 9527.00
    assert mark == D("9527.00")
    tonnes = 10 * TONNES_PER_LOT

    assert result["symbol"] == "CU_SYN" and result["currency"] == "USD"
    assert result["days_from_cash"] == 90 and result["tenor_bucket"] == "3M"
    assert D(result["forward_mark"]) == mark
    assert D(result["avg_entry_price"]) == D("9402.00")
    assert D(result["notional_usd"]) == tonnes * mark == D("2381750.00")
    assert D(result["unrealised_pnl_usd"]) == (mark - D("9402.00")) * tonnes == D("31250.00")

    curve = result["curve"]
    assert curve["regime"] == "contango" and curve["slope_bps_per_month"] == "45"
    assert curve["cash_prompt_date"] == "2026-06-17" and D(curve["cash_price"]) == D("9400.00")
    assert D(curve["three_month_price"]) == mark and D(curve["cash_to_3m_spread"]) == D("127.00")
    assert curve["cash_price_source"] == "sibling fixture reference_cash_price"
    assert "not a tradable quote" in result["disclaimer"]


def test_margin_and_carry_accounting(adapter):
    result = long_copper(adapter)
    notional = D(250) * D("9527.00")

    margin = result["margin"]
    assert D(margin["initial_margin_usd"]) == cents(notional * D("0.10")) == D("238175.00")
    assert margin["outright_initial_margin_rate"] == "0.10" and margin["spread_margin_credit"] == "0.75"

    financing = cents(-notional * D("0.0525") * D(1) / D(365))
    rent = cents(-D(250) * D("0.55") * 1)
    assert (financing, rent) == (D("-342.58"), D("-137.50"))
    carry = result["carry"]
    assert D(carry["financing_usd"]) == financing and D(carry["warehouse_rent_usd"]) == rent
    assert D(carry["total_usd"]) == financing + rent == D("-480.08")

    # cash moves only by carry; equity adds the unrealised mark-to-market
    assert D(margin["account_equity_start_usd"]) == D("5000000.00")
    assert D(margin["cash_balance_usd"]) == D("5000000.00") + D("-480.08")
    assert D(margin["net_equity_usd"]) == D("5000000.00") - D("480.08") + D("31250.00") == D("5030769.92")
    assert D(margin["margin_utilisation"]) == (D("238175.00") / D("5030769.92")).quantize(D("0.0001"))
    assert margin["cash_reconciled"] is True and margin["cash_reconciliation_diff_usd"] == "0.00"

    no_carry = long_copper(adapter, carry_days=0, account_equity=D("1000000.00"))
    assert no_carry["carry"] is None
    assert D(no_carry["margin"]["net_equity_usd"]) == D("1031250.00")

    short = long_copper(adapter, lots=-10, carry_days=30)
    assert D(short["unrealised_pnl_usd"]) == D("-31250.00")
    assert D(short["carry"]["warehouse_rent_usd"]) == 0  # rent is charged on long tonnage only
    assert D(short["carry"]["financing_usd"]) == cents(notional * D("0.0525") * D(30) / D(365))
    assert D(short["margin"]["initial_margin_usd"]) == D("238175.00")


def test_calendar_spread_margin_credit(adapter):
    spread = adapter.margin_account(
        [
            {"metal": "CU_SYN", "lots": 10, "prompt_date": CASH_PROMPT, "entry_price": D("9402.00")},
            {"metal": "CU_SYN", "lots": -10, "prompt_date": THREE_MONTH, "entry_price": D("9527.00")},
        ],
        valuation_date=VALUATION,
        as_of=AS_OF,
    )
    # matched spread: 250t at the lot-weighted mark (9400 + 9527)/2, 10% x (1 - 75%)
    average_mark = (D("9400.00") + D("9527.00")) / 2
    expected = cents(D(250) * average_mark * D("0.10") * D("0.25"))
    assert expected == D("59146.88")
    assert D(spread["margin"]["initial_margin_usd"]) == expected
    assert [p["net_lots"] for p in spread["positions"]] == [10, -10]
    assert D(spread["unrealised_pnl_usd"]) == (D("9400.00") - D("9402.00")) * 250 == D("-500.00")

    two_metals = adapter.margin_account(
        [
            {"metal": "CU_SYN", "lots": 4, "prompt_date": THREE_MONTH, "entry_price": D("9500.00")},
            {"metal": "AL_SYN", "lots": -6, "prompt_date": THREE_MONTH, "entry_price": D("2512.00")},
        ],
        valuation_date=VALUATION,
        as_of=AS_OF,
    )
    aluminium_mark = forward_mid(D("2480.00"), 90)
    assert aluminium_mark == D("2513.50")
    expected = cents(D(100) * D("9527.00") * D("0.10")) + cents(D(150) * aluminium_mark * D("0.10"))
    assert D(two_metals["margin"]["initial_margin_usd"]) == expected  # no credit across metals
    with pytest.raises(ValidationFailure):
        adapter.margin_account([], valuation_date=VALUATION, as_of=AS_OF)


def test_curve_regimes_and_supplied_cash_price(adapter):
    backwardation = long_copper(adapter, regime="backwardation")
    assert D(backwardation["forward_mark"]) == forward_mid(D("9400.00"), 90, D(-90)) == D("9146.00")
    assert D(backwardation["curve"]["cash_to_3m_spread"]) < 0
    flat = long_copper(adapter, regime="flat")
    assert D(flat["forward_mark"]) == D("9400.00")
    custom = long_copper(adapter, curve_slope_bps_per_month=D(100))
    assert D(custom["forward_mark"]) == forward_mid(D("9400.00"), 90, D(100)) == D("9682.00")

    supplied = long_copper(adapter, cash_price=D("9650.00"))
    assert supplied["curve"]["cash_price_source"] == "supplied"
    assert D(supplied["forward_mark"]) == forward_mid(D("9650.00"), 90) == D("9780.50")

    for bad in (dict(regime="sideways"), dict(cash_price=D("9650.10")), dict(entry_price=D("9402.25")), dict(entry_price=9402.0), dict(carry_days=-1), dict(as_of=datetime(2026, 6, 15, 9, 0))):
        with pytest.raises(ValidationFailure):
            long_copper(adapter, **bad)


def test_flagship_instrument_and_clock(adapter):
    copper = make_instrument(
        instrument_id="MTL.CU-3M",
        symbol="LME CU 3M",
        asset_class=AssetClass.METAL_FORWARD,
        venue_ids={"metals": "CU"},
        quote_unit="USD",
        settlement_currency="USD",
        tick_size=D("0.5"),
        multiplier=D(25),
        expiry=date(2027, 2, 26),
    )
    clock = datetime(2026, 11, 27, 9, 30, tzinfo=UTC)
    valuation = clock.date()  # Friday 27 November 2026
    cash_prompt = date(2026, 12, 1)  # Monday 30 Nov, Tuesday 1 Dec
    days = (copper.expiry - cash_prompt).days
    assert days == 87

    result = adapter.value_forward(
        instrument=copper, lots=4, prompt_date=copper.expiry, entry_price=D("9700.00"),
        valuation_date=valuation, as_of=clock, cash_price=D("9650.00"),
    )
    mark = forward_mid(D("9650.00"), days)
    assert mark == D("9776.00")
    assert result["symbol"] == "CU_SYN" and result["tenor_bucket"] == "3M"
    assert result["curve"]["cash_prompt_date"] == "2026-12-01"
    assert D(result["forward_mark"]) == mark
    assert D(result["unrealised_pnl_usd"]) == (mark - D("9700.00")) * 100 == D("7600.00")
    assert D(result["margin"]["initial_margin_usd"]) == cents(D(100) * mark * D("0.10")) == D("97760.00")
    assert adapter.contract_spec(instrument=copper)["symbol"] == "CU_SYN"

    late = adapter.validate_prompt(date(2028, 2, 16), valuation + timedelta(days=3))  # beyond the holiday fixture
    assert late["valid"] is True and "only weekends were checked" in late["warnings"][0]

    wrong_multiplier = copper.model_copy(update={"multiplier": D(10)})
    with pytest.raises(ValidationFailure):
        adapter.contract_spec(instrument=wrong_multiplier)


# --------------------------------------------------------------------------
# Unsupported, determinism, registry
# --------------------------------------------------------------------------


def test_unsupported_metals_and_instruments(adapter):
    for metal in ("ZN_SYN", "AU", "SN_SYN"):
        with pytest.raises(CapabilityUnsupported) as excinfo:
            adapter.contract_spec(metal)
        assert excinfo.value.code == "CAPABILITY_UNSUPPORTED"
        assert excinfo.value.details["supported"] == ["AL_SYN", "CU_SYN", "NI_SYN"]
    with pytest.raises(CapabilityUnsupported):
        adapter.value_forward(
            "ZN", lots=1, prompt_date=THREE_MONTH, entry_price=D("2800.00"), valuation_date=VALUATION, as_of=AS_OF
        )
    with pytest.raises(CapabilityUnsupported):
        adapter.contract_spec(instrument=make_instrument())  # an equity
    option_on_metal = make_instrument(instrument_id="OPT.CU", asset_class=AssetClass.OPTION, venue_ids={"metals": "CU"})
    with pytest.raises(CapabilityUnsupported):
        adapter.value_forward(
            instrument=option_on_metal, lots=1, prompt_date=THREE_MONTH, entry_price=D("9400.00"),
            valuation_date=VALUATION, as_of=AS_OF,
        )


def test_outputs_are_deterministic(adapter):
    assert canonical_hash(long_copper(adapter)) == canonical_hash(long_copper(adapter))
    assert canonical_hash(adapter.validate_prompt(THREE_MONTH, VALUATION)) == canonical_hash(
        adapter.validate_prompt(THREE_MONTH, VALUATION)
    )
    json.dumps(long_copper(adapter))  # JSON-safe


def test_registry_resolves_adapter_and_self_check_is_deterministic(registry):
    adapter = registry.get(23)
    assert isinstance(adapter, MetalsSimulationAdapter)
    assert registry.by_capability("MetalsSimulationAdapter") is adapter
    descriptor = adapter.describe()
    assert descriptor.status == IntegrationStatus.FIXTURE_VERIFIED
    assert {"value_forward", "margin_account", "validate_prompt"} <= set(descriptor.operations)

    evidence = adapter.self_check()
    assert evidence.project_number == 23
    assert evidence.proof == "prompt date, contract multiplier and margin accounting"
    assert evidence.summary["tonnes_per_lot"] == 25
    assert evidence.summary["forward_mark"] == "9527.00"
    assert evidence.summary["initial_margin_usd"] == "238175.00"
    assert evidence.summary["carry_1d_usd"] == "-480.08"
    assert evidence.summary["holiday_prompt_rejection"] == "VALIDATION_ERROR"
    assert evidence.summary["unsupported_metal_rejection"] == "CAPABILITY_UNSUPPORTED"
    assert any("PromptCalendar.validate_prompt_date" in call for call in evidence.invoked)
    assert adapter.self_check().output_sha256 == evidence.output_sha256
