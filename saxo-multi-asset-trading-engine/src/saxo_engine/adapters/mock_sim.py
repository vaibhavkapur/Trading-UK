"""Offline local Saxo OpenAPI SIM mock adapter and deterministic fixture repository."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from saxo_engine.auth import OAuthTokenManager
from saxo_engine.domain.exceptions import (
    AmbiguousExecutionError,
    InstrumentNotFoundError,
    MarketDataUnavailableError,
    OrderValidationError,
)
from saxo_engine.domain.models import (
    AccountInfo,
    AssetType,
    BalanceSnapshot,
    ClientInfo,
    DataEntitlement,
    InstrumentDetails,
    InstrumentKey,
    OrderDuration,
    OrderSide,
    OrderStatus,
    OrderType,
    PositionRecord,
    PriceLevel,
    QuoteSnapshot,
)
from saxo_engine.domain.money import (
    ZERO,
    Clock,
    format_utc_timestamp,
    parse_utc_timestamp,
    round_money,
    to_decimal,
    utc_now,
)


def parse_snapshot_dict(raw: Dict[str, Any]) -> QuoteSnapshot:
    """Parse a QuoteSnapshot from JSON fixture data."""
    key = InstrumentKey.from_raw(raw["uic"], raw["asset_type"])
    source = str(raw.get("source", "FIXTURE_FALLBACK"))
    if source == "SIM_REALTIME":
        entitlement = DataEntitlement.REALTIME
    elif source == "SIM_DELAYED":
        entitlement = DataEntitlement.DELAYED
    elif source == "FIXTURE_FALLBACK":
        entitlement = DataEntitlement.FIXTURE_FALLBACK
    else:
        entitlement = DataEntitlement.UNAVAILABLE

    bids = tuple(
        PriceLevel(
            price=to_decimal(lvl["price"], field_name="bid.price"),
            size=to_decimal(lvl["size"], field_name="bid.size"),
        )
        for lvl in raw.get("bids", [])
    )
    asks = tuple(
        PriceLevel(
            price=to_decimal(lvl["price"], field_name="ask.price"),
            size=to_decimal(lvl["size"], field_name="ask.size"),
        )
        for lvl in raw.get("asks", [])
    )
    return QuoteSnapshot(
        key=key,
        currency=str(raw["currency"]),
        source=source,
        entitlement=entitlement,
        is_synthetic=bool(raw.get("is_synthetic", False)),
        fixture_label=raw.get("fixture_label"),
        sequence=int(raw["sequence"]),
        timestamp_utc=parse_utc_timestamp(raw["timestamp_utc"]),
        bids=bids,
        asks=asks,
    )


class FixtureRepository:
    """Loads synthetic accounts, instruments, market snapshots, and replay streams."""

    def __init__(self, fixtures_dir: Path) -> None:
        self._dir = fixtures_dir.resolve()
        self._accounts_raw = json.loads((self._dir / "accounts.json").read_text(encoding="utf-8"))
        self._instruments_raw = json.loads(
            (self._dir / "instruments.json").read_text(encoding="utf-8")
        )
        self._snapshots_raw = json.loads(
            (self._dir / "market_snapshots.json").read_text(encoding="utf-8")
        )
        replay_path = self._dir / "stream_replay.json"
        self._replay_raw = (
            json.loads(replay_path.read_text(encoding="utf-8")) if replay_path.exists() else {"frames": []}
        )

    @property
    def fixture_label(self) -> str:
        return str(self._snapshots_raw.get("fixture_label", "synthetic-fixture"))

    def load_client(self) -> ClientInfo:
        c = self._accounts_raw["client"]
        return ClientInfo(
            client_key=c["client_key"],
            client_id=c["client_id"],
            name=c["name"],
            default_account_key=c["default_account_key"],
            default_currency=c["default_currency"],
            jurisdiction=c["jurisdiction"],
            legal_asset_types=tuple(AssetType.parse(a) for a in c["legal_asset_types"]),
        )

    def load_accounts(self) -> List[AccountInfo]:
        accounts: List[AccountInfo] = []
        for a in self._accounts_raw["accounts"]:
            cash = {
                ccy: to_decimal(val, field_name=f"cash_balances.{ccy}")
                for ccy, val in a.get("cash_balances", {}).items()
            }
            accounts.append(
                AccountInfo(
                    account_key=a["account_key"],
                    account_id=a["account_id"],
                    client_key=a["client_key"],
                    display_name=a["display_name"],
                    account_type=a["account_type"],
                    currency=a["currency"],
                    active=bool(a["active"]),
                    allowed_asset_types=tuple(AssetType.parse(t) for t in a["allowed_asset_types"]),
                    cash_balances=cash,
                    margin_available_gbp=to_decimal(
                        a.get("margin_available_gbp", "0"), field_name="margin_available_gbp"
                    ),
                )
            )
        return accounts

    def load_fx_rates_to_gbp(self) -> Dict[str, Decimal]:
        return {
            ccy: to_decimal(rate, field_name=f"fx_rate.{ccy}")
            for ccy, rate in self._accounts_raw.get("fx_rates_to_gbp", {"GBP": "1.000000"}).items()
        }

    def load_instruments(self) -> Dict[InstrumentKey, InstrumentDetails]:
        instruments: Dict[InstrumentKey, InstrumentDetails] = {}
        for item in self._instruments_raw["instruments"]:
            key = InstrumentKey.from_raw(item["uic"], item["asset_type"])
            instruments[key] = InstrumentDetails(
                key=key,
                symbol=item["symbol"],
                description=item["description"],
                exchange_id=item["exchange_id"],
                currency=item["currency"],
                tick_size=to_decimal(item["tick_size"], field_name="tick_size"),
                lot_size=to_decimal(item["lot_size"], field_name="lot_size"),
                min_trade_size=to_decimal(item["min_trade_size"], field_name="min_trade_size"),
                amount_decimals=int(item["amount_decimals"]),
                price_decimals=int(item["price_decimals"]),
                tradable=bool(item["tradable"]),
                sim_market_data_entitlement=DataEntitlement(item["sim_market_data_entitlement"]),
                supported_order_types=tuple(OrderType(ot) for ot in item["supported_order_types"]),
                supported_durations=tuple(OrderDuration(d) for d in item["supported_durations"]),
                base_currency=item.get("base_currency"),
                quote_currency=item.get("quote_currency"),
            )
        return instruments

    def load_fallback_snapshots(self) -> Dict[InstrumentKey, QuoteSnapshot]:
        result: Dict[InstrumentKey, QuoteSnapshot] = {}
        for raw in self._snapshots_raw.get("snapshots", {}).values():
            snap = parse_snapshot_dict(raw)
            result[snap.key] = snap
        return result

    def load_stream_replay_frames(self) -> List[Dict[str, Any]]:
        return list(self._replay_raw.get("frames", []))


@dataclass
class _BrokerOrder:
    broker_order_id: str
    external_reference: str
    account_key: str
    key: InstrumentKey
    side: OrderSide
    quantity: Decimal
    order_type: OrderType
    duration: OrderDuration
    limit_price: Optional[Decimal]
    stop_price: Optional[Decimal]
    status: OrderStatus
    filled_quantity: Decimal
    average_fill_price: Optional[Decimal]
    commission_gbp: Decimal
    created_at_utc: datetime
    updated_at_utc: datetime

    def to_api_dict(self) -> Dict[str, Any]:
        return {
            "OrderId": self.broker_order_id,
            "ExternalReference": self.external_reference,
            "AccountKey": self.account_key,
            "Uic": self.key.uic,
            "AssetType": self.key.asset_type.value,
            "BuySell": self.side.value,
            "Amount": str(self.quantity),
            "FilledAmount": str(self.filled_quantity),
            "OrderType": self.order_type.value,
            "OrderDuration": {"DurationType": self.duration.value},
            "OrderPrice": str(self.limit_price) if self.limit_price is not None else None,
            "AverageFillPrice": (
                str(self.average_fill_price) if self.average_fill_price is not None else None
            ),
            "CommissionGbp": str(round_money(self.commission_gbp)),
            "Status": self.status.value,
            "CreatedAtUtc": format_utc_timestamp(self.created_at_utc),
            "UpdatedAtUtc": format_utc_timestamp(self.updated_at_utc),
        }


class MockSaxoSimAdapter:
    """In-process deterministic simulator of Saxo OpenAPI SIM REST endpoints."""

    def __init__(
        self,
        *,
        fixtures: FixtureRepository,
        token_manager: OAuthTokenManager,
        clock: Clock = utc_now,
    ) -> None:
        self._fixtures = fixtures
        self._token_manager = token_manager
        self._clock = clock

        self._client = fixtures.load_client()
        self._accounts: Dict[str, AccountInfo] = {a.account_key: a for a in fixtures.load_accounts()}
        self._cash_by_account: Dict[str, Dict[str, Decimal]] = {
            a.account_key: dict(a.cash_balances) for a in self._accounts.values()
        }
        self._fx_rates_to_gbp = fixtures.load_fx_rates_to_gbp()
        self._instruments = fixtures.load_instruments()
        self._snapshots = fixtures.load_fallback_snapshots()

        self._order_seq = 500000
        self._orders: Dict[str, _BrokerOrder] = {}
        self._orders_by_ext_ref: Dict[str, _BrokerOrder] = {}
        self._positions: Dict[Tuple[str, InstrumentKey], PositionRecord] = {}

        # Fault injection hooks for reliability testing
        self._ambiguous_timeout_refs: Dict[str, bool] = {}

    def _authenticate(self, correlation_id: str) -> None:
        self._token_manager.get_authorization_header(correlation_id=correlation_id)

    def inject_ambiguous_timeout(self, external_reference: str, *, execute_on_broker: bool = True) -> None:
        """Simulate transport timeout after broker receives (or drops) an order."""
        self._ambiguous_timeout_refs[external_reference] = execute_on_broker

    def set_snapshot(self, snapshot: QuoteSnapshot) -> None:
        """Update the broker's latest mark-to-market snapshot for an instrument."""
        self._snapshots[snapshot.key] = snapshot
        for (acc_key, inst_key), pos in list(self._positions.items()):
            if inst_key == snapshot.key and snapshot.mid_price is not None:
                pos.market_price = snapshot.mid_price

    def inject_position_drift_for_test(
        self, account_key: str, key: InstrumentKey, delta_quantity: Decimal
    ) -> None:
        """Mutate broker-side position directly to test reconciliation drift detection."""
        pos_key = (account_key, key)
        if pos_key in self._positions:
            self._positions[pos_key].net_quantity += delta_quantity
        else:
            details = self._instruments[key]
            snap = self._snapshots[key]
            price = snap.mid_price or Decimal("1")
            self._positions[pos_key] = PositionRecord(
                account_key=account_key,
                instrument_key=key,
                symbol=details.symbol,
                currency=details.currency,
                net_quantity=delta_quantity,
                average_price=price,
                market_price=price,
            )

    def get_client_me(self, *, correlation_id: str) -> ClientInfo:
        self._authenticate(correlation_id)
        return self._client

    def get_accounts(self, *, correlation_id: str) -> List[AccountInfo]:
        self._authenticate(correlation_id)
        result: List[AccountInfo] = []
        for acc_key, acc in self._accounts.items():
            result.append(
                AccountInfo(
                    account_key=acc.account_key,
                    account_id=acc.account_id,
                    client_key=acc.client_key,
                    display_name=acc.display_name,
                    account_type=acc.account_type,
                    currency=acc.currency,
                    active=acc.active,
                    allowed_asset_types=acc.allowed_asset_types,
                    cash_balances=dict(self._cash_by_account[acc_key]),
                    margin_available_gbp=self._compute_margin_available_gbp(acc_key),
                )
            )
        return result

    def search_instruments(
        self,
        *,
        keywords: Optional[str] = None,
        asset_types: Optional[List[AssetType]] = None,
        correlation_id: str,
    ) -> List[InstrumentDetails]:
        self._authenticate(correlation_id)
        results: List[InstrumentDetails] = []
        kw = keywords.lower().strip() if keywords else None
        for inst in self._instruments.values():
            if asset_types and inst.key.asset_type not in asset_types:
                continue
            if kw and kw not in inst.symbol.lower() and kw not in inst.description.lower():
                continue
            results.append(inst)
        return sorted(results, key=lambda i: (i.key.asset_type.value, i.key.uic))

    def get_instrument_details(
        self, key: InstrumentKey, *, correlation_id: str
    ) -> InstrumentDetails:
        self._authenticate(correlation_id)
        if key not in self._instruments:
            raise InstrumentNotFoundError(
                f"Instrument ({key.uic}, {key.asset_type.value}) not found in Saxo SIM reference data",
                correlation_id=correlation_id,
            )
        return self._instruments[key]

    def get_infoprice_snapshot(
        self, key: InstrumentKey, *, correlation_id: str
    ) -> QuoteSnapshot:
        self._authenticate(correlation_id)
        details = self.get_instrument_details(key, correlation_id=correlation_id)
        if details.sim_market_data_entitlement == DataEntitlement.UNAVAILABLE:
            raise MarketDataUnavailableError(
                f"SIM market data entitlement unavailable for {details.symbol} ({key.canonical_id})",
                correlation_id=correlation_id,
            )
        if key not in self._snapshots:
            raise MarketDataUnavailableError(
                f"No SIM snapshot available for {key.canonical_id}",
                correlation_id=correlation_id,
            )
        snap = self._snapshots[key]
        # Refresh timestamp to current clock if snapshot is from initial fixture baseline
        return snap

    def get_fx_rates_to_gbp(self, *, correlation_id: str) -> Dict[str, Decimal]:
        self._authenticate(correlation_id)
        return dict(self._fx_rates_to_gbp)

    def precheck_order(
        self, payload: Dict[str, Any], *, correlation_id: str
    ) -> Dict[str, Any]:
        self._authenticate(correlation_id)
        account_key = str(payload["AccountKey"])
        if account_key not in self._accounts:
            raise OrderValidationError(
                f"Unknown Saxo SIM account {account_key!r}", correlation_id=correlation_id
            )
        account = self._accounts[account_key]
        key = InstrumentKey.from_raw(int(payload["Uic"]), str(payload["AssetType"]))
        details = self.get_instrument_details(key, correlation_id=correlation_id)

        if not account.active:
            raise OrderValidationError(
                f"Account {account_key} is inactive", correlation_id=correlation_id
            )
        if key.asset_type not in account.allowed_asset_types:
            raise OrderValidationError(
                f"AssetType {key.asset_type.value} is not permitted on account {account_key}",
                correlation_id=correlation_id,
            )
        if not details.tradable:
            raise OrderValidationError(
                f"Instrument {details.symbol} ({key.canonical_id}) is not tradable in SIM",
                correlation_id=correlation_id,
            )

        qty = to_decimal(payload["Amount"], field_name="Amount")
        ref_price = self._estimate_execution_price(details, payload)
        notional_ccy = round_money(qty * ref_price)
        fx_rate = self._fx_rates_to_gbp.get(details.currency, Decimal("1"))
        notional_gbp = round_money(notional_ccy * fx_rate)
        commission_gbp = self._estimate_commission_gbp(details, notional_gbp)

        return {
            "PreCheckSuccess": True,
            "EstimatedNotionalCcy": str(notional_ccy),
            "EstimatedNotionalGbp": str(notional_gbp),
            "EstimatedCostGbp": str(commission_gbp),
            "Currency": details.currency,
        }

    def place_order(
        self, payload: Dict[str, Any], *, correlation_id: str
    ) -> Dict[str, Any]:
        self._authenticate(correlation_id)
        ext_ref = str(payload.get("ExternalReference", ""))
        if not ext_ref:
            raise OrderValidationError(
                "ExternalReference is required for idempotent order submission",
                correlation_id=correlation_id,
            )

        # Idempotent broker protection if same ExternalReference was already accepted
        if ext_ref in self._orders_by_ext_ref:
            return self._orders_by_ext_ref[ext_ref].to_api_dict()

        # Check fault injection for ambiguous timeout
        inject_timeout = ext_ref in self._ambiguous_timeout_refs
        execute_before_timeout = self._ambiguous_timeout_refs.pop(ext_ref, False) if inject_timeout else True

        if inject_timeout and not execute_before_timeout:
            raise AmbiguousExecutionError(
                f"Transport timeout placing order {ext_ref}; broker state unknown; reconcile before retry",
                correlation_id=correlation_id,
            )

        self.precheck_order(payload, correlation_id=correlation_id)

        account_key = str(payload["AccountKey"])
        key = InstrumentKey.from_raw(int(payload["Uic"]), str(payload["AssetType"]))
        details = self._instruments[key]
        side = OrderSide(payload["BuySell"])
        qty = to_decimal(payload["Amount"], field_name="Amount")
        order_type = OrderType(payload["OrderType"])
        duration = OrderDuration(payload["OrderDuration"]["DurationType"])
        limit_price = (
            to_decimal(payload["OrderPrice"], field_name="OrderPrice")
            if payload.get("OrderPrice") is not None
            else None
        )
        stop_price = (
            to_decimal(payload["StopPrice"], field_name="StopPrice")
            if payload.get("StopPrice") is not None
            else None
        )

        self._order_seq += 1
        broker_order_id = f"SIM-ORD-{self._order_seq}"
        now = self._clock()

        fill_price = self._check_immediate_fill_price(details, side, order_type, limit_price)
        if fill_price is not None:
            notional_ccy = round_money(qty * fill_price)
            fx_rate = self._fx_rates_to_gbp.get(details.currency, Decimal("1"))
            notional_gbp = round_money(notional_ccy * fx_rate)
            commission_gbp = self._estimate_commission_gbp(details, notional_gbp)

            order = _BrokerOrder(
                broker_order_id=broker_order_id,
                external_reference=ext_ref,
                account_key=account_key,
                key=key,
                side=side,
                quantity=qty,
                order_type=order_type,
                duration=duration,
                limit_price=limit_price,
                stop_price=stop_price,
                status=OrderStatus.FILLED,
                filled_quantity=qty,
                average_fill_price=fill_price,
                commission_gbp=commission_gbp,
                created_at_utc=now,
                updated_at_utc=now,
            )
            self._apply_fill_to_ledger(account_key, details, side, qty, fill_price, commission_gbp)
        else:
            order = _BrokerOrder(
                broker_order_id=broker_order_id,
                external_reference=ext_ref,
                account_key=account_key,
                key=key,
                side=side,
                quantity=qty,
                order_type=order_type,
                duration=duration,
                limit_price=limit_price,
                stop_price=stop_price,
                status=OrderStatus.WORKING,
                filled_quantity=ZERO,
                average_fill_price=None,
                commission_gbp=ZERO,
                created_at_utc=now,
                updated_at_utc=now,
            )

        self._orders[broker_order_id] = order
        self._orders_by_ext_ref[ext_ref] = order

        if inject_timeout:
            raise AmbiguousExecutionError(
                f"Transport timeout AFTER broker accepted order {ext_ref}; reconcile before retry",
                correlation_id=correlation_id,
            )

        return order.to_api_dict()

    def cancel_order(
        self, account_key: str, broker_order_id: str, *, correlation_id: str
    ) -> Dict[str, Any]:
        self._authenticate(correlation_id)
        order = self._orders.get(broker_order_id)
        if order is None or order.account_key != account_key:
            raise OrderValidationError(
                f"Broker order {broker_order_id} not found for account {account_key}",
                correlation_id=correlation_id,
            )
        if order.status != OrderStatus.WORKING:
            raise OrderValidationError(
                f"Cannot cancel order {broker_order_id} in terminal state {order.status.value}",
                correlation_id=correlation_id,
            )
        order.status = OrderStatus.CANCELLED
        order.updated_at_utc = self._clock()
        return order.to_api_dict()

    def get_open_orders(
        self, account_key: str, *, correlation_id: str
    ) -> List[Dict[str, Any]]:
        self._authenticate(correlation_id)
        return [
            o.to_api_dict()
            for o in self._orders.values()
            if o.account_key == account_key and o.status in {OrderStatus.WORKING, OrderStatus.PARTIALLY_FILLED}
        ]

    def get_all_orders(
        self, account_key: str, *, correlation_id: str
    ) -> List[Dict[str, Any]]:
        self._authenticate(correlation_id)
        return [o.to_api_dict() for o in self._orders.values() if o.account_key == account_key]

    def get_net_positions(
        self, account_key: str, *, correlation_id: str
    ) -> List[PositionRecord]:
        self._authenticate(correlation_id)
        positions: List[PositionRecord] = []
        for (acc_key, inst_key), pos in self._positions.items():
            if acc_key != account_key or pos.net_quantity == ZERO:
                continue
            snap = self._snapshots.get(inst_key)
            mkt_price = snap.mid_price if (snap and snap.mid_price is not None) else pos.market_price
            positions.append(
                PositionRecord(
                    account_key=pos.account_key,
                    instrument_key=pos.instrument_key,
                    symbol=pos.symbol,
                    currency=pos.currency,
                    net_quantity=pos.net_quantity,
                    average_price=pos.average_price,
                    market_price=mkt_price,
                    realized_pnl_ccy=pos.realized_pnl_ccy,
                )
            )
        return sorted(positions, key=lambda p: (p.instrument_key.asset_type.value, p.instrument_key.uic))

    def get_account_balances(
        self, account_key: str, *, correlation_id: str
    ) -> BalanceSnapshot:
        self._authenticate(correlation_id)
        if account_key not in self._accounts:
            raise OrderValidationError(
                f"Unknown account {account_key!r}", correlation_id=correlation_id
            )
        account = self._accounts[account_key]
        cash = dict(self._cash_by_account[account_key])
        total_cash_gbp = ZERO
        for ccy, amount in cash.items():
            rate = self._fx_rates_to_gbp.get(ccy, Decimal("1"))
            total_cash_gbp += round_money(amount * rate)

        positions = self.get_net_positions(account_key, correlation_id=correlation_id)
        pos_mv_gbp = ZERO
        unrealized_gbp = ZERO
        fx_unrealized_gbp = ZERO
        for pos in positions:
            rate = self._fx_rates_to_gbp.get(pos.currency, Decimal("1"))
            pos_unrl_gbp = round_money(pos.unrealized_pnl_ccy * rate)
            unrealized_gbp += pos_unrl_gbp
            if pos.instrument_key.asset_type == AssetType.FX_SPOT:
                # FX spot margin positions contribute unrealized P&L to equity (not gross notional)
                fx_unrealized_gbp += pos_unrl_gbp
            else:
                # Funded equity/ETF market value already incorporates cost + unrealized P&L
                pos_mv_gbp += round_money(pos.market_value_ccy * rate)

        total_equity_gbp = round_money(total_cash_gbp + pos_mv_gbp + fx_unrealized_gbp)
        margin_avail = self._compute_margin_available_gbp(account_key)
        return BalanceSnapshot(
            account_key=account_key,
            currency=account.currency,
            cash_balances=cash,
            total_cash_base_ccy=round_money(total_cash_gbp),
            positions_market_value_base_ccy=round_money(pos_mv_gbp),
            unrealized_pnl_base_ccy=round_money(unrealized_gbp),
            fx_unrealized_pnl_base_ccy=round_money(fx_unrealized_gbp),
            total_equity_base_ccy=total_equity_gbp,
            margin_available_base_ccy=margin_avail,
            as_of_utc=self._clock(),
        )

    def _compute_margin_available_gbp(self, account_key: str) -> Decimal:
        cash = self._cash_by_account[account_key]
        total_cash_gbp = sum(
            (round_money(amt * self._fx_rates_to_gbp.get(ccy, Decimal("1"))) for ccy, amt in cash.items()),
            ZERO,
        )
        used_margin_gbp = ZERO
        for (acc_key, _), pos in self._positions.items():
            if acc_key != account_key or pos.net_quantity == ZERO:
                continue
            rate = self._fx_rates_to_gbp.get(pos.currency, Decimal("1"))
            notional_gbp = round_money(abs(pos.net_quantity) * pos.market_price * rate)
            if pos.instrument_key.asset_type == AssetType.FX_SPOT:
                # 5% retail/SIM FX margin requirement
                used_margin_gbp += round_money(notional_gbp * Decimal("0.05"))
        return round_money(max(ZERO, total_cash_gbp - used_margin_gbp))

    def _estimate_execution_price(
        self, details: InstrumentDetails, payload: Dict[str, Any]
    ) -> Decimal:
        if payload.get("OrderPrice") is not None:
            return to_decimal(payload["OrderPrice"], field_name="OrderPrice")
        snap = self._snapshots.get(details.key)
        if snap is not None:
            side = OrderSide(payload["BuySell"])
            if side == OrderSide.BUY and snap.best_ask is not None:
                return snap.best_ask
            if side == OrderSide.SELL and snap.best_bid is not None:
                return snap.best_bid
        return Decimal("1")

    def _estimate_commission_gbp(
        self, details: InstrumentDetails, notional_gbp: Decimal
    ) -> Decimal:
        if details.key.asset_type == AssetType.FX_SPOT:
            return Decimal("0.00")
        pct_fee = round_money(notional_gbp * Decimal("0.0005"))
        return max(Decimal("3.00"), pct_fee)

    def _check_immediate_fill_price(
        self,
        details: InstrumentDetails,
        side: OrderSide,
        order_type: OrderType,
        limit_price: Optional[Decimal],
    ) -> Optional[Decimal]:
        snap = self._snapshots.get(details.key)
        if snap is None or snap.best_bid is None or snap.best_ask is None:
            return limit_price
        if order_type == OrderType.MARKET:
            return snap.best_ask if side == OrderSide.BUY else snap.best_bid
        if order_type == OrderType.LIMIT and limit_price is not None:
            if side == OrderSide.BUY and limit_price >= snap.best_ask:
                return snap.best_ask
            if side == OrderSide.SELL and limit_price <= snap.best_bid:
                return snap.best_bid
        return None

    def _apply_fill_to_ledger(
        self,
        account_key: str,
        details: InstrumentDetails,
        side: OrderSide,
        qty: Decimal,
        fill_price: Decimal,
        commission_gbp: Decimal,
    ) -> None:
        cash = self._cash_by_account[account_key]
        signed_qty = qty if side == OrderSide.BUY else -qty

        # Cash settlement: funded equity/ETF settles cash in instrument currency; FX spot uses margin
        if details.key.asset_type != AssetType.FX_SPOT:
            cash_delta = round_money(-signed_qty * fill_price)
            cash[details.currency] = round_money(cash.get(details.currency, ZERO) + cash_delta)
        if commission_gbp > ZERO:
            cash["GBP"] = round_money(cash.get("GBP", ZERO) - commission_gbp)

        pos_key = (account_key, details.key)
        existing = self._positions.get(pos_key)
        if existing is None or existing.net_quantity == ZERO:
            self._positions[pos_key] = PositionRecord(
                account_key=account_key,
                instrument_key=details.key,
                symbol=details.symbol,
                currency=details.currency,
                net_quantity=signed_qty,
                average_price=fill_price,
                market_price=fill_price,
                realized_pnl_ccy=existing.realized_pnl_ccy if existing else ZERO,
            )
            return

        new_qty = existing.net_quantity + signed_qty
        same_direction = (existing.net_quantity > ZERO and signed_qty > ZERO) or (
            existing.net_quantity < ZERO and signed_qty < ZERO
        )
        if same_direction:
            total_cost = (abs(existing.net_quantity) * existing.average_price) + (
                abs(signed_qty) * fill_price
            )
            existing.average_price = total_cost / abs(new_qty)
            existing.net_quantity = new_qty
            existing.market_price = fill_price
        else:
            closed_qty = min(abs(existing.net_quantity), abs(signed_qty))
            if existing.net_quantity > ZERO:
                realized = round_money((fill_price - existing.average_price) * closed_qty)
            else:
                realized = round_money((existing.average_price - fill_price) * closed_qty)
            existing.realized_pnl_ccy = round_money(existing.realized_pnl_ccy + realized)
            # Credit/debit realized FX PnL to quote currency cash
            if details.key.asset_type == AssetType.FX_SPOT and realized != ZERO:
                cash[details.currency] = round_money(cash.get(details.currency, ZERO) + realized)
            existing.net_quantity = new_qty
            existing.market_price = fill_price
            if new_qty == ZERO:
                existing.average_price = ZERO
            elif (existing.net_quantity > ZERO and signed_qty > ZERO) or (
                existing.net_quantity < ZERO and signed_qty < ZERO
            ):
                existing.average_price = fill_price


class MockSaxoStreamAdapter:
    """In-process deterministic simulator of Saxo OpenAPI SIM WebSocket streaming."""

    def __init__(
        self,
        *,
        rest_adapter: MockSaxoSimAdapter,
        token_manager: OAuthTokenManager,
        frames: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        self._rest = rest_adapter
        self._token_manager = token_manager
        self._frames = list(frames or [])
        self._connected_context_id: Optional[str] = None
        self._active_subscriptions: Dict[str, InstrumentKey] = {}
        self._connect_count = 0

    @property
    def connect_count(self) -> int:
        return self._connect_count

    @property
    def active_context_id(self) -> Optional[str]:
        return self._connected_context_id

    def set_frames(self, frames: List[Dict[str, Any]]) -> None:
        self._frames = list(frames)

    def connect(self, context_id: str, *, correlation_id: str) -> None:
        self._token_manager.get_authorization_header(correlation_id=correlation_id)
        self._connected_context_id = context_id
        self._connect_count += 1

    def subscribe_infoprices(
        self,
        context_id: str,
        reference_id: str,
        key: InstrumentKey,
        *,
        correlation_id: str,
    ) -> QuoteSnapshot:
        self._token_manager.get_authorization_header(correlation_id=correlation_id)
        if self._connected_context_id != context_id:
            raise RuntimeError(
                f"Stream context mismatch: connected={self._connected_context_id}, requested={context_id}"
            )
        snapshot = self._rest.get_infoprice_snapshot(key, correlation_id=correlation_id)
        self._active_subscriptions[reference_id] = key
        return snapshot

    def iter_frames(self) -> Iterable[Dict[str, Any]]:
        for frame in self._frames:
            yield frame

    def disconnect(self) -> None:
        self._connected_context_id = None
        self._active_subscriptions.clear()
