"""Typed, rate-limit-aware Trading 212 v0 demo client with ambiguity safety."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

from t212_engine.domain import (
    AccountCash,
    AccountInfo,
    BrokerOrder,
    CashTransaction,
    DividendRecord,
    Exchange,
    HistoricalOrder,
    Instrument,
    Position,
)
from t212_engine.errors import AmbiguousOrderOutcomeError, BrokerAPIError
from t212_engine.rate_limit import RateLimitController
from t212_engine.security import Trading212Credentials, validate_demo_base_url
from t212_engine.transport import HttpResponse, HttpTransport

AMBIGUOUS_HTTP_STATUSES = frozenset({502, 503, 504})


class Trading212Client:
    """Typed REST client for Trading 212 beta equity endpoints (demo allowlist only)."""

    def __init__(
        self,
        *,
        transport: HttpTransport,
        base_url: str = "https://demo.trading212.com",
        credentials: Optional[Trading212Credentials] = None,
        rate_limiter: Optional[RateLimitController] = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.base_url = validate_demo_base_url(base_url)
        self.transport = transport
        self._credentials = credentials
        self.rate_limiter = rate_limiter or RateLimitController()
        self.timeout_seconds = timeout_seconds

    def _build_headers(self) -> Dict[str, str]:
        headers = {
            "Accept": "application/json",
            "User-Agent": "trading-212-trading-engine/0.1.0",
        }
        if self._credentials is not None:
            headers["Authorization"] = self._credentials.authorization_header()
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        bucket: str,
        json_body: Optional[Dict[str, Any]] = None,
        allow_429_retry: bool = True,
        is_order_mutation: bool = False,
    ) -> HttpResponse:
        url = urljoin(self.base_url + "/", path.lstrip("/"))
        validate_demo_base_url(url)

        attempt = 0
        while True:
            self.rate_limiter.before_request(bucket)
            try:
                response = self.transport.send(
                    method,
                    url,
                    headers=self._build_headers(),
                    json_body=json_body,
                    timeout_seconds=self.timeout_seconds,
                )
            except AmbiguousOrderOutcomeError:
                # Never retry an ambiguous order mutation blindly.
                raise

            self.rate_limiter.record_response(bucket, response.headers)

            if response.status_code == 429:
                attempt += 1
                if not allow_429_retry:
                    # Still validate wait & raise immediately when retries are disabled
                    self.rate_limiter.compute_429_wait(
                        bucket, response.headers, attempt=self.rate_limiter.max_retries + 1
                    )
                self.rate_limiter.sleep_for_429(bucket, response.headers, attempt=attempt)
                continue

            if response.status_code in AMBIGUOUS_HTTP_STATUSES and is_order_mutation:
                raise AmbiguousOrderOutcomeError(
                    f"Ambiguous HTTP {response.status_code} on order mutation {method} {path}. "
                    "Reconcile broker state before any retry.",
                    status_code=response.status_code,
                    reason=f"http_{response.status_code}",
                )

            if response.status_code >= 400:
                raise BrokerAPIError(
                    f"Trading 212 API returned HTTP {response.status_code} for {method} {path}",
                    status_code=response.status_code,
                    endpoint=path,
                    body=response.text,
                )

            return response

    # --- Metadata ---

    def get_instruments(self) -> List[Instrument]:
        resp = self._request("GET", "/api/v0/equity/metadata/instruments", bucket="metadata.instruments")
        return [Instrument.from_api(item) for item in resp.json()]

    def get_exchanges(self) -> List[Exchange]:
        resp = self._request("GET", "/api/v0/equity/metadata/exchanges", bucket="metadata.exchanges")
        return [Exchange.from_api(item) for item in resp.json()]

    # --- Account & Portfolio ---

    def get_account_info(self) -> AccountInfo:
        resp = self._request("GET", "/api/v0/equity/account/info", bucket="account.info")
        return AccountInfo.from_api(resp.json())

    def get_account_cash(self) -> AccountCash:
        resp = self._request("GET", "/api/v0/equity/account/cash", bucket="account.cash")
        return AccountCash.from_api(resp.json())

    def get_portfolio(self) -> List[Position]:
        resp = self._request("GET", "/api/v0/equity/portfolio", bucket="portfolio.list")
        return [Position.from_api(item) for item in resp.json()]

    def get_position(self, ticker: str) -> Optional[Position]:
        try:
            resp = self._request("GET", f"/api/v0/equity/portfolio/{ticker}", bucket="portfolio.item")
        except BrokerAPIError as exc:
            if exc.status_code == 404:
                return None
            raise
        return Position.from_api(resp.json())

    # --- Active Orders ---

    def get_orders(self) -> List[BrokerOrder]:
        resp = self._request("GET", "/api/v0/equity/orders", bucket="orders.list")
        return [BrokerOrder.from_api(item) for item in resp.json()]

    def get_order(self, order_id: int) -> Optional[BrokerOrder]:
        try:
            resp = self._request("GET", f"/api/v0/equity/orders/{order_id}", bucket="orders.item")
        except BrokerAPIError as exc:
            if exc.status_code == 404:
                return None
            raise
        return BrokerOrder.from_api(resp.json())

    # --- Order Placement & Cancellation (Demo Only) ---

    def place_market_order(
        self,
        *,
        ticker: str,
        signed_quantity: Decimal,
        extended_hours: bool = False,
    ) -> BrokerOrder:
        payload: Dict[str, Any] = {
            "ticker": ticker,
            "quantity": float(signed_quantity),
            "extendedHours": extended_hours,
        }
        resp = self._request(
            "POST",
            "/api/v0/equity/orders/market",
            bucket="orders.create",
            json_body=payload,
            is_order_mutation=True,
        )
        return BrokerOrder.from_api(resp.json())

    def place_limit_order(
        self,
        *,
        ticker: str,
        signed_quantity: Decimal,
        limit_price: Decimal,
        time_validity: str = "DAY",
    ) -> BrokerOrder:
        payload: Dict[str, Any] = {
            "ticker": ticker,
            "quantity": float(signed_quantity),
            "limitPrice": float(limit_price),
            "timeValidity": time_validity,
        }
        resp = self._request(
            "POST",
            "/api/v0/equity/orders/limit",
            bucket="orders.create",
            json_body=payload,
            is_order_mutation=True,
        )
        return BrokerOrder.from_api(resp.json())

    def place_stop_order(
        self,
        *,
        ticker: str,
        signed_quantity: Decimal,
        stop_price: Decimal,
        time_validity: str = "DAY",
    ) -> BrokerOrder:
        payload: Dict[str, Any] = {
            "ticker": ticker,
            "quantity": float(signed_quantity),
            "stopPrice": float(stop_price),
            "timeValidity": time_validity,
        }
        resp = self._request(
            "POST",
            "/api/v0/equity/orders/stop",
            bucket="orders.create",
            json_body=payload,
            is_order_mutation=True,
        )
        return BrokerOrder.from_api(resp.json())

    def place_stop_limit_order(
        self,
        *,
        ticker: str,
        signed_quantity: Decimal,
        limit_price: Decimal,
        stop_price: Decimal,
        time_validity: str = "DAY",
    ) -> BrokerOrder:
        payload: Dict[str, Any] = {
            "ticker": ticker,
            "quantity": float(signed_quantity),
            "limitPrice": float(limit_price),
            "stopPrice": float(stop_price),
            "timeValidity": time_validity,
        }
        resp = self._request(
            "POST",
            "/api/v0/equity/orders/stop_limit",
            bucket="orders.create",
            json_body=payload,
            is_order_mutation=True,
        )
        return BrokerOrder.from_api(resp.json())

    def cancel_order(self, order_id: int) -> None:
        self._request(
            "DELETE",
            f"/api/v0/equity/orders/{order_id}",
            bucket="orders.cancel",
            is_order_mutation=True,
        )

    # --- Historical Data (Cursor Paginated) ---

    def _paginate(self, initial_path: str, *, bucket: str, max_pages: int = 20) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        next_path: Optional[str] = initial_path
        pages = 0
        while next_path and pages < max_pages:
            resp = self._request("GET", next_path, bucket=bucket)
            data = resp.json()
            items.extend(data.get("items", []))
            next_path = data.get("nextPagePath")
            pages += 1
        return items

    def get_historical_orders(self, *, max_pages: int = 20) -> List[HistoricalOrder]:
        raw = self._paginate("/api/v0/equity/history/orders", bucket="history.orders", max_pages=max_pages)
        return [HistoricalOrder.from_api(item) for item in raw]

    def get_dividends(self, *, max_pages: int = 20) -> List[DividendRecord]:
        raw = self._paginate(
            "/api/v0/equity/history/dividends", bucket="history.dividends", max_pages=max_pages
        )
        return [DividendRecord.from_api(item) for item in raw]

    def get_transactions(self, *, max_pages: int = 20) -> List[CashTransaction]:
        raw = self._paginate(
            "/api/v0/equity/history/transactions", bucket="history.transactions", max_pages=max_pages
        )
        return [CashTransaction.from_api(item) for item in raw]

    def get_history_bundle(
        self,
    ) -> Tuple[List[HistoricalOrder], List[DividendRecord], List[CashTransaction]]:
        return (
            self.get_historical_orders(),
            self.get_dividends(),
            self.get_transactions(),
        )
