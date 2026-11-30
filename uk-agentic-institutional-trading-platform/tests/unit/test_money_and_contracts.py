"""Decimal serialisation, GBX/GBP units and contract validation (C15, Phase 1)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from tests.helpers import CLOCK, make_instrument, make_order, make_quote
from uk_trading.domain.errors import ValidationFailure
from uk_trading.domain.hashing import canonical_hash, canonical_json
from uk_trading.domain.models import (
    CONTRACT_MODELS,
    Approval,
    ApprovalDecision,
    EventEnvelope,
    FXRate,
    JournalEntry,
    Posting,
    Quote,
    Role,
)
from uk_trading.domain.money import (
    dec_str,
    is_lot_aligned,
    is_tick_aligned,
    notional_in_settlement,
    round_money,
    to_decimal,
    to_major,
)


def test_gbx_quote_to_gbp_cash_is_exact():
    # 1,000 shares at 10,412 pence = GBP 104,120.00 exactly (no float drift).
    notional = notional_in_settlement(Decimal("1000"), Decimal("10412"), "GBX", Decimal("1"))
    assert notional == Decimal("104120")
    assert round_money(notional) == Decimal("104120.00")
    # A price with a half-penny tick still converts exactly.
    assert notional_in_settlement(Decimal("333"), Decimal("72.14"), "GBX", Decimal("1")) == Decimal("240.2262")
    assert round_money(Decimal("240.2262")) == Decimal("240.23")


def test_units_are_never_inferred_from_symbol():
    # A GBP-quoted instrument with an LSE-looking symbol is NOT divided by 100.
    assert to_major(Decimal("104.12"), "GBP") == Decimal("104.12")
    assert to_major(Decimal("10412"), "GBX") == Decimal("104.12")
    assert notional_in_settlement(Decimal("10"), Decimal("104.12"), "GBP", Decimal("1")) == Decimal("1041.20")


def test_floats_are_rejected_at_the_decimal_boundary():
    with pytest.raises(ValidationFailure):
        to_decimal(0.1)
    with pytest.raises(ValidationFailure):
        to_decimal("not-a-number")
    with pytest.raises(ValidationFailure):
        to_decimal("NaN")
    assert to_decimal("0.10") == Decimal("0.10")


def test_decimal_serialises_as_string_and_round_trips():
    instrument = make_instrument()
    order = make_order(instrument, broker_id="ibkr", venue_id="XLON", quantity="1500", limit_price="10412.5")
    wire = json.loads(order.model_dump_json())
    assert wire["quantity"] == "1500" and isinstance(wire["quantity"], str)
    assert wire["limit_price"] == "10412.5"
    assert type(order).model_validate(wire) == order


def test_canonical_hash_ignores_decimal_formatting_but_not_value():
    assert canonical_hash({"q": Decimal("1.50")}) == canonical_hash({"q": Decimal("1.5")})
    assert canonical_hash({"q": Decimal("1.5")}) != canonical_hash({"q": Decimal("1.51")})
    assert dec_str(Decimal("-0.00")) == "0"
    assert canonical_json({"b": 1, "a": Decimal("2.0")}) == '{"a":"2","b":1}'


def test_tick_and_lot_alignment():
    assert is_tick_aligned(Decimal("72.14"), Decimal("0.02"))
    assert not is_tick_aligned(Decimal("72.15"), Decimal("0.02"))
    assert is_lot_aligned(Decimal("1500"), Decimal("1"))
    assert not is_lot_aligned(Decimal("1.5"), Decimal("1"))


def test_naive_datetimes_are_rejected():
    instrument = make_instrument()
    with pytest.raises(ValidationError):
        make_quote(instrument, "72.10", "72.14", as_of=datetime(2026, 11, 27, 9, 30))


def test_crossed_quote_is_rejected():
    instrument = make_instrument()
    with pytest.raises(ValidationError):
        make_quote(instrument, "72.20", "72.14")


def test_fx_rate_direction_is_explicit():
    rate = FXRate(base="GBP", quote="USD", mid=Decimal("1.2650"), timestamp=CLOCK, source_id="t")
    assert rate.base == "GBP" and rate.quote == "USD"  # USD per 1 GBP
    with pytest.raises(ValidationError):
        FXRate(base="GBP", quote="GBP", mid=Decimal("1"), timestamp=CLOCK, source_id="t")
    with pytest.raises(ValidationError):
        FXRate(base="GBP", quote="USD", mid=Decimal("0"), timestamp=CLOCK, source_id="t")


def test_journal_entry_must_balance_per_currency():
    balanced = JournalEntry(
        entry_id="je-1", posting_id="fill:1", effective_time=CLOCK, description="buy",
        postings=[
            Posting(account="assets:securities:AZN", currency="GBP", amount=Decimal("104120.00")),
            Posting(account="expenses:fees", currency="GBP", amount=Decimal("12.50")),
            Posting(account="assets:cash:GBP", currency="GBP", amount=Decimal("-104132.50")),
        ],
    )
    assert sum(p.amount for p in balanced.postings) == 0
    with pytest.raises(ValidationError):
        JournalEntry(
            entry_id="je-2", posting_id="fill:2", effective_time=CLOCK, description="unbalanced",
            postings=[
                Posting(account="assets:cash:GBP", currency="GBP", amount=Decimal("-100")),
                Posting(account="assets:cash:USD", currency="USD", amount=Decimal("126.50")),
            ],
        )


@pytest.mark.parametrize("role", [Role.AGENT, Role.EXECUTION_SERVICE])
def test_approvals_can_never_be_model_or_service_generated(role):
    with pytest.raises(ValidationError):
        Approval(
            approval_id="a", proposal_id="p", proposal_hash="h", approver_id="agent.copilot",
            approver_role=role, decision=ApprovalDecision.APPROVE, nonce="n",
            decided_at=CLOCK, expires_at=CLOCK,
        )


def test_event_envelope_requires_positive_version_and_fixed_mode():
    with pytest.raises(ValidationError):
        EventEnvelope(event_id="e", event_type="X", aggregate_id="a", aggregate_version=0,
                      occurred_at=CLOCK, recorded_at=CLOCK, correlation_id="c", payload={})
    with pytest.raises(ValidationError):
        EventEnvelope(event_id="e", event_type="X", aggregate_id="a", aggregate_version=1,
                      occurred_at=CLOCK, recorded_at=CLOCK, correlation_id="c", payload={}, mode="LIVE")


def test_contracts_reject_unknown_fields():
    with pytest.raises(ValidationError):
        Quote(instrument_id="x", quote_unit="GBX", source_time=CLOCK, received_time=CLOCK, as_of=CLOCK,
              source_id="s", surprise="field")


def test_every_contract_has_a_published_schema(settings):
    schema_dir = settings.platform_root / "contracts" / "schemas"
    for name, model in CONTRACT_MODELS.items():
        path = schema_dir / f"{name}.schema.json"
        assert path.is_file(), f"missing schema for {name}"
        published = json.loads(path.read_text())
        current = model.model_json_schema(mode="serialization")
        assert published["properties"].keys() == current["properties"].keys()


def test_utc_normalisation():
    from datetime import timedelta
    london_summer = timezone(timedelta(hours=1))
    instrument = make_instrument()
    quote = make_quote(instrument, "72.10", "72.14", as_of=datetime(2026, 6, 1, 10, 0, tzinfo=london_summer))
    assert quote.as_of == datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc)
