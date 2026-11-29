"""Optional Saxo OpenAPI SIM HTTP transport adapter (requires `httpx` optional extra).

Strictly enforces SIM-only endpoints via ``validate_sim_only_url``. Never invoked in default
offline ``local_mock`` mode.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, List, Optional

from saxo_engine.auth import OAuthTokenManager
from saxo_engine.config import validate_sim_only_url
from saxo_engine.domain.exceptions import (
    InstrumentNotFoundError,
    MarketDataUnavailableError,
    TokenExpiredError,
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
    OrderType,
    PositionRecord,
    PriceLevel,
    QuoteSnapshot,
)
from saxo_engine.domain.money import ZERO, parse_utc_timestamp, round_money, to_decimal, utc_now


class SaxoSimHttpAdapter:
    """Thin HTTP client for Saxo OpenAPI SIM REST endpoints."""

    def __init__(
        self,
        *,
        base_url: str,
        token_manager: OAuthTokenManager,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._base_url = validate_sim_only_url(base_url, field_name="sim_http.base_url").rstrip("/")
        self._token_manager = token_manager
        self._timeout = timeout_seconds

    def _request(
        self,
        method: str,
        path: str,
        *,
        correlation_id: str,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        try:
            import httpx  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "Optional dependency 'httpx' is required for sim_http transport mode. "
                "Install with: pip install -e '.[http]'"
            ) from exc

        auth_header = self._token_manager.get_authorization_header(correlation_id=correlation_id)
        headers = {
            "Authorization": auth_header,
            "Accept": "application/json",
            "X-Correlation-ID": correlation_id,
        }
        url = f"{self._base_url}{path}"
        with httpx.Client(timeout=self._timeout) as client:
            resp = client.request(method, url, headers=headers, params=params, json=json_body)
        if resp.status_code == 401:
            raise TokenExpiredError(
                "Saxo SIM API returned HTTP 401 Unauthorized (token expired or revoked)",
                correlation_id=correlation_id,
            )
        if resp.status_code == 404:
            raise InstrumentNotFoundError(
                f"Saxo SIM resource not found at {path}",
                correlation_id=correlation_id,
            )
        if resp.status_code == 403:
            raise MarketDataUnavailableError(
                f"Saxo SIM entitlement forbidden (HTTP 403) for {path}",
                correlation_id=correlation_id,
            )
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    def get_client_me(self, *, correlation_id: str) -> ClientInfo:
        data = self._request("GET", "/port/v1/clients/me", correlation_id=correlation_id)
        legal = tuple(
            AssetType.parse(a)
            for a in data.get("LegalAssetTypes", [])
            if a in {m.value for m in AssetType}
        )
        return ClientInfo(
            client_key=str(data["ClientKey"]),
            client_id=str(data["ClientId"]),
            name=str(data.get("Name", "Saxo SIM Client")),
            default_account_key=str(data["DefaultAccountKey"]),
            default_currency=str(data.get("DefaultCurrency", "GBP")),
            jurisdiction=str(data.get("ClientJurisdiction", "UK")),
            legal_asset_types=legal,
        )

    def get_accounts(self, *, correlation_id: str) -> List[AccountInfo]:
        data = self._request("GET", "/port/v1/accounts/me", correlation_id=correlation_id)
        accounts: List[AccountInfo] = []
        for item in data.get("Data", []):
            allowed = tuple(
                AssetType.parse(a)
                for a in item.get("LegalAssetTypes", [])
                if a in {m.value for m in AssetType}
            )
            accounts.append(
                AccountInfo(
                    account_key=str(item["AccountKey"]),
                    account_id=str(item["AccountId"]),
                    client_key=str(item["ClientKey"]),
                    display_name=str(item.get("DisplayName", item["AccountId"])),
                    account_type=str(item.get("AccountType", "Normal")),
                    currency=str(item.get("Currency", "GBP")),
                    active=bool(item.get("Active", True)),
                    allowed_asset_types=allowed,
                )
            )
        return accounts

    def search_instruments(
        self,
        *,
        keywords: Optional[str] = None,
        asset_types: Optional[List[AssetType]] = None,
        correlation_id: str,
    ) -> List[InstrumentDetails]:
        params: Dict[str, Any] = {}
        if keywords:
            params["Keywords"] = keywords
        if asset_types:
            params["AssetTypes"] = ",".join(a.value for a in asset_types)
        data = self._request("GET", "/ref/v1/instruments", correlation_id=correlation_id, params=params)
        results: List[InstrumentDetails] = []
        for item in data.get("Data", []):
            key = InstrumentKey.from_raw(int(item["Identifier"]), str(item["AssetType"]))
            results.append(self.get_instrument_details(key, correlation_id=correlation_id))
        return results

    def get_instrument_details(
        self, key: InstrumentKey, *, correlation_id: str
    ) -> InstrumentDetails:
        data = self._request(
            "GET",
            f"/ref/v1/instruments/details/{key.uic}/{key.asset_type.value}",
            correlation_id=correlation_id,
        )
        return InstrumentDetails(
            key=key,
            symbol=str(data.get("Symbol", key.canonical_id)),
            description=str(data.get("Description", "")),
            exchange_id=str(data.get("Exchange", {}).get("ExchangeId", "UNKNOWN")),
            currency=str(data.get("CurrencyCode", "GBP")),
            tick_size=to_decimal(str(data.get("TickSize", "0.01")), field_name="TickSize"),
            lot_size=to_decimal(str(data.get("IncrementSize", "1")), field_name="IncrementSize"),
            min_trade_size=to_decimal(str(data.get("MinimumTradeSize", "1")), field_name="MinimumTradeSize"),
            amount_decimals=int(data.get("AmountDecimals", 0)),
            price_decimals=int(data.get("Format", {}).get("Decimals", 2)),
            tradable=bool(data.get("IsTradable", False)),
            sim_market_data_entitlement=DataEntitlement.DELAYED,
            supported_order_types=tuple(
                OrderType(ot)
                for ot in data.get("SupportedOrderTypes", ["Market", "Limit"])
                if ot in {m.value for m in OrderType}
            ),
            supported_durations=(OrderDuration.DAY_ORDER, OrderDuration.GOOD_TILL_CANCEL),
        )

    def get_infoprice_snapshot(
        self, key: InstrumentKey, *, correlation_id: str
    ) -> QuoteSnapshot:
        data = self._request(
            "GET",
            "/trade/v1/infoprices",
            correlation_id=correlation_id,
            params={
                "Uic": key.uic,
                "AssetType": key.asset_type.value,
                "FieldGroups": "Quote,PriceInfoDetails",
            },
        )
        quote = data.get("Quote", {})
        if quote.get("PriceTypeBid") == "NoAccess" or quote.get("Bid") is None:
            raise MarketDataUnavailableError(
                f"Saxo SIM returned NoAccess/empty quote for {key.canonical_id}",
                correlation_id=correlation_id,
            )
        bid = to_decimal(str(quote["Bid"]), field_name="Quote.Bid")
        ask = to_decimal(str(quote["Ask"]), field_name="Quote.Ask")
        ts = parse_utc_timestamp(data["LastUpdated"]) if "LastUpdated" in data else utc_now()
        return QuoteSnapshot(
            key=key,
            currency=str(data.get("CurrencyCode", "GBP")),
            source="SIM_REALTIME",
            entitlement=DataEntitlement.REALTIME,
            is_synthetic=False,
            fixture_label=None,
            sequence=1,
            timestamp_utc=ts,
            bids=(PriceLevel(bid, Decimal("1")),),
            asks=(PriceLevel(ask, Decimal("1")),),
        )

    def precheck_order(self, payload: Dict[str, Any], *, correlation_id: str) -> Dict[str, Any]:
        return self._request(
            "POST", "/trade/v2/orders/precheck", correlation_id=correlation_id, json_body=payload
        )

    def place_order(self, payload: Dict[str, Any], *, correlation_id: str) -> Dict[str, Any]:
        return self._request(
            "POST", "/trade/v2/orders", correlation_id=correlation_id, json_body=payload
        )

    def cancel_order(
        self, account_key: str, broker_order_id: str, *, correlation_id: str
    ) -> Dict[str, Any]:
        return self._request(
            "DELETE",
            f"/trade/v2/orders/{broker_order_id}",
            correlation_id=correlation_id,
            params={"AccountKey": account_key},
        )

    def get_open_orders(self, account_key: str, *, correlation_id: str) -> List[Dict[str, Any]]:
        data = self._request(
            "GET", "/port/v1/orders/me", correlation_id=correlation_id, params={"AccountKey": account_key}
        )
        return list(data.get("Data", []))

    def get_all_orders(self, account_key: str, *, correlation_id: str) -> List[Dict[str, Any]]:
        return self.get_open_orders(account_key, correlation_id=correlation_id)

    def get_net_positions(self, account_key: str, *, correlation_id: str) -> List[PositionRecord]:
        data = self._request(
            "GET",
            "/port/v1/netpositions/me",
            correlation_id=correlation_id,
            params={"AccountKey": account_key},
        )
        positions: List[PositionRecord] = []
        for item in data.get("Data", []):
            base = item.get("NetPositionBase", {})
            view = item.get("NetPositionView", {})
            key = InstrumentKey.from_raw(int(base["Uic"]), str(base["AssetType"]))
            positions.append(
                PositionRecord(
                    account_key=account_key,
                    instrument_key=key,
                    symbol=str(view.get("Symbol", key.canonical_id)),
                    currency=str(view.get("Currency", "GBP")),
                    net_quantity=to_decimal(str(base.get("Amount", "0")), field_name="Amount"),
                    average_price=to_decimal(str(view.get("AverageOpenPrice", "0")), field_name="AverageOpenPrice"),
                    market_price=to_decimal(str(view.get("CurrentPrice", "0")), field_name="CurrentPrice"),
                )
            )
        return positions

    def get_account_balances(self, account_key: str, *, correlation_id: str) -> BalanceSnapshot:
        data = self._request(
            "GET",
            "/port/v1/balances",
            correlation_id=correlation_id,
            params={"AccountKey": account_key},
        )
        ccy = str(data.get("Currency", "GBP"))
        cash_val = round_money(to_decimal(str(data.get("CashBalance", "0")), field_name="CashBalance"))
        total_val = round_money(to_decimal(str(data.get("TotalValue", "0")), field_name="TotalValue"))
        margin_avail = round_money(
            to_decimal(str(data.get("MarginAvailableForTrading", "0")), field_name="MarginAvailableForTrading")
        )
        return BalanceSnapshot(
            account_key=account_key,
            currency=ccy,
            cash_balances={ccy: cash_val},
            total_cash_base_ccy=cash_val,
            positions_market_value_base_ccy=round_money(total_val - cash_val),
            unrealized_pnl_base_ccy=ZERO,
            total_equity_base_ccy=total_val,
            margin_available_base_ccy=margin_avail,
            as_of_utc=utc_now(),
        )

    def get_fx_rates_to_gbp(self, *, correlation_id: str) -> Dict[str, Decimal]:
        return {"GBP": Decimal("1.000000")}
