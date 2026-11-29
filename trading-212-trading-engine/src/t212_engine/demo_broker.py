"""Offline fixture-backed Trading 212 Demo simulator with rate-limit headers & fault injection."""

from __future__ import annotations

import copy
import json
import time
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional
from urllib.parse import urlparse

from t212_engine.domain import format_utc_timestamp, to_decimal
from t212_engine.errors import AmbiguousOrderOutcomeError
from t212_engine.rate_limit import DEFAULT_ENDPOINT_QUOTAS
from t212_engine.security import validate_demo_base_url
from t212_engine.transport import HttpResponse

GBP_QUANT = Decimal("0.01")


def _q2(value: Decimal) -> Decimal:
    return value.quantize(GBP_QUANT, rounding=ROUND_HALF_UP)


class OfflineDemoBrokerTransport:
    """Deterministic local Trading 212 v0 demo API simulator backed by JSON fixtures.

    Supports:
    - Exact Decimal cash, position, blocked funds, fee, and history accounting
    - Trading 212 `x-ratelimit-*` headers on every response
    - Programmable fault injection (e.g., HTTP 429, post-commit timeout, pre-commit timeout, 503)
    """

    def __init__(
        self,
        fixtures_dir: Path,
        *,
        fx_rates_to_gbp: Optional[Mapping[str, Decimal]] = None,
        clock: Callable[[], float] = time.time,
        now_utc: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.fixtures_dir = fixtures_dir
        self._clock = clock
        self._now_utc = now_utc or (lambda: datetime.now(timezone.utc))
        self.fx_rates_to_gbp: Dict[str, Decimal] = {
            "GBP": Decimal("1.000000"),
            "GBX": Decimal("0.010000"),
            "USD": Decimal("0.785000"),
            "EUR": Decimal("0.855000"),
        }
        if fx_rates_to_gbp:
            for k, v in fx_rates_to_gbp.items():
                self.fx_rates_to_gbp[k.upper()] = to_decimal(v)

        self.account_info: Dict[str, Any] = self._load_json("account_info.json")
        self.cash: Dict[str, Any] = self._load_json("account_cash.json")
        self.instruments: List[Dict[str, Any]] = self._load_json("instruments.json")
        self.exchanges: List[Dict[str, Any]] = self._load_json("exchanges.json")
        self.positions: List[Dict[str, Any]] = self._load_json("portfolio.json")
        self.active_orders: List[Dict[str, Any]] = self._load_json("orders.json")
        self.history_orders: List[Dict[str, Any]] = self._load_json("history_orders.json")["items"]
        self.history_dividends: List[Dict[str, Any]] = self._load_json("history_dividends.json")["items"]
        self.history_transactions: List[Dict[str, Any]] = self._load_json("history_transactions.json")["items"]

        quotes_doc = self._load_json("quotes.json")
        self.market_prices: Dict[str, Decimal] = {
            item["ticker"]: to_decimal(item["last"]) for item in quotes_doc["quotes"]
        }

        self._instruments_by_ticker: Dict[str, Dict[str, Any]] = {
            item["ticker"]: item for item in self.instruments
        }
        max_order_id = max(
            [o["id"] for o in self.active_orders] + [o["id"] for o in self.history_orders] + [700000]
        )
        self._next_order_id = max_order_id + 1
        self._request_log: List[Dict[str, Any]] = []
        self._bucket_usage: Dict[str, int] = {}

        # Fault injection queues keyed by (METHOD, path) or "*"
        self._injected_faults: Dict[tuple, List[Dict[str, Any]]] = {}

    def _load_json(self, filename: str) -> Any:
        return json.loads((self.fixtures_dir / filename).read_text(encoding="utf-8"))

    @property
    def request_log(self) -> List[Dict[str, Any]]:
        return list(self._request_log)

    def inject_fault(self, method: str, path: str, fault: Dict[str, Any]) -> None:
        """Schedule a deterministic fault on the next call to (method, path).

        Supported fault types:
        - {"type": "http_429", "retry_after": 1, "reset_in": 2}
        - {"type": "timeout_after_accept"}  # commits order on broker, then raises timeout!
        - {"type": "timeout_before_accept"} # raises timeout without creating order
        - {"type": "http_status", "status_code": 503, "body": "..."}
        """
        key = (method.upper(), path)
        self._injected_faults.setdefault(key, []).append(fault)

    def set_market_price(self, ticker: str, price: Decimal) -> None:
        self.market_prices[ticker] = price
        self._recompute_portfolio_and_cash()

    def _pop_fault(self, method: str, path: str) -> Optional[Dict[str, Any]]:
        key = (method.upper(), path)
        queue = self._injected_faults.get(key)
        if queue:
            return queue.pop(0)
        return None

    def _rate_limit_headers(self, bucket: str, *, remaining_override: Optional[int] = None, reset_in: Optional[float] = None) -> Dict[str, str]:
        limit, period = DEFAULT_ENDPOINT_QUOTAS.get(bucket, (30, 60))
        used = self._bucket_usage.get(bucket, 0) + 1
        self._bucket_usage[bucket] = used
        remaining = remaining_override if remaining_override is not None else max(0, limit - (used % max(1, limit)))
        reset_epoch = int(self._clock() + (reset_in if reset_in is not None else period))
        return {
            "x-ratelimit-limit": str(limit),
            "x-ratelimit-period": str(period),
            "x-ratelimit-remaining": str(remaining),
            "x-ratelimit-used": str(used),
            "x-ratelimit-reset": str(reset_epoch),
        }

    def _json_response(
        self,
        status_code: int,
        payload: Any,
        *,
        bucket: str,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> HttpResponse:
        headers = self._rate_limit_headers(bucket)
        headers["content-type"] = "application/json"
        if extra_headers:
            headers.update(extra_headers)
        body = b"" if payload is None else json.dumps(payload).encode("utf-8")
        return HttpResponse(status_code=status_code, headers=headers, body=body)

    def _to_gbp(self, native_amount: Decimal, currency: str) -> Decimal:
        rate = self.fx_rates_to_gbp[currency.upper()]
        return _q2(native_amount * rate)

    def send(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        json_body: Optional[Dict[str, Any]] = None,
        timeout_seconds: float = 10.0,
    ) -> HttpResponse:
        validate_demo_base_url(url)
        parsed = urlparse(url)
        path = parsed.path
        method_up = method.upper()
        self._request_log.append(
            {"method": method_up, "path": path, "query": parsed.query, "body": copy.deepcopy(json_body)}
        )

        fault = self._pop_fault(method_up, path)
        if fault is not None:
            fault_type = fault.get("type")
            if fault_type == "http_429":
                bucket = self._bucket_for_path(method_up, path)
                reset_in = float(fault.get("reset_in", 1.0))
                hdrs = self._rate_limit_headers(bucket, remaining_override=0, reset_in=reset_in)
                if "retry_after" in fault:
                    hdrs["retry-after"] = str(fault["retry_after"])
                return HttpResponse(
                    status_code=429,
                    headers=hdrs,
                    body=json.dumps({"message": "Too Many Requests"}).encode("utf-8"),
                )
            if fault_type == "timeout_before_accept":
                raise AmbiguousOrderOutcomeError(
                    f"Simulated timeout before broker accepted {method_up} {path}",
                    reason="simulated_timeout_before_accept",
                )
            if fault_type == "http_status":
                status_code = int(fault.get("status_code", 503))
                return self._json_response(
                    status_code,
                    {"message": fault.get("body", "Simulated broker error")},
                    bucket=self._bucket_for_path(method_up, path),
                )
            if fault_type == "timeout_after_accept":
                # Execute request on broker state first, then raise timeout so response is lost!
                self._dispatch(method_up, path, json_body)
                raise AmbiguousOrderOutcomeError(
                    f"Simulated socket timeout after broker committed {method_up} {path}",
                    reason="simulated_timeout_after_accept",
                )

        return self._dispatch(method_up, path, json_body)

    def _bucket_for_path(self, method: str, path: str) -> str:
        if path == "/api/v0/equity/metadata/instruments":
            return "metadata.instruments"
        if path == "/api/v0/equity/metadata/exchanges":
            return "metadata.exchanges"
        if path == "/api/v0/equity/account/info":
            return "account.info"
        if path == "/api/v0/equity/account/cash":
            return "account.cash"
        if path == "/api/v0/equity/portfolio":
            return "portfolio.list"
        if path.startswith("/api/v0/equity/portfolio/"):
            return "portfolio.item"
        if path == "/api/v0/equity/orders":
            return "orders.list"
        if path.startswith("/api/v0/equity/orders/") and method == "POST":
            return "orders.create"
        if path.startswith("/api/v0/equity/orders/") and method == "DELETE":
            return "orders.cancel"
        if path.startswith("/api/v0/equity/orders/"):
            return "orders.item"
        if path == "/api/v0/equity/history/orders":
            return "history.orders"
        if path == "/api/v0/equity/history/dividends":
            return "history.dividends"
        if path == "/api/v0/equity/history/transactions":
            return "history.transactions"
        return "default"

    def _dispatch(
        self,
        method: str,
        path: str,
        json_body: Optional[Dict[str, Any]],
    ) -> HttpResponse:
        if method == "GET" and path == "/api/v0/equity/account/info":
            return self._json_response(200, self.account_info, bucket="account.info")
        if method == "GET" and path == "/api/v0/equity/account/cash":
            self._recompute_portfolio_and_cash()
            return self._json_response(200, self.cash, bucket="account.cash")
        if method == "GET" and path == "/api/v0/equity/metadata/instruments":
            return self._json_response(200, self.instruments, bucket="metadata.instruments")
        if method == "GET" and path == "/api/v0/equity/metadata/exchanges":
            return self._json_response(200, self.exchanges, bucket="metadata.exchanges")
        if method == "GET" and path == "/api/v0/equity/portfolio":
            self._recompute_portfolio_and_cash()
            return self._json_response(200, self.positions, bucket="portfolio.list")
        if method == "GET" and path.startswith("/api/v0/equity/portfolio/"):
            ticker = path.rsplit("/", 1)[-1]
            self._recompute_portfolio_and_cash()
            for pos in self.positions:
                if pos["ticker"] == ticker:
                    return self._json_response(200, pos, bucket="portfolio.item")
            return self._json_response(404, {"message": f"Position not found: {ticker}"}, bucket="portfolio.item")
        if method == "GET" and path == "/api/v0/equity/orders":
            return self._json_response(200, self.active_orders, bucket="orders.list")
        if method == "GET" and path.startswith("/api/v0/equity/orders/"):
            order_id = int(path.rsplit("/", 1)[-1])
            for order in self.active_orders:
                if order["id"] == order_id:
                    return self._json_response(200, order, bucket="orders.item")
            return self._json_response(404, {"message": f"Order not found: {order_id}"}, bucket="orders.item")
        if method == "DELETE" and path.startswith("/api/v0/equity/orders/"):
            order_id = int(path.rsplit("/", 1)[-1])
            return self._handle_cancel_order(order_id)
        if method == "POST" and path == "/api/v0/equity/orders/market":
            return self._handle_market_order(json_body or {})
        if method == "POST" and path == "/api/v0/equity/orders/limit":
            return self._handle_pending_order("LIMIT", json_body or {})
        if method == "POST" and path == "/api/v0/equity/orders/stop":
            return self._handle_pending_order("STOP", json_body or {})
        if method == "POST" and path == "/api/v0/equity/orders/stop_limit":
            return self._handle_pending_order("STOP_LIMIT", json_body or {})
        if method == "GET" and path == "/api/v0/equity/history/orders":
            return self._json_response(
                200, {"items": self.history_orders, "nextPagePath": None}, bucket="history.orders"
            )
        if method == "GET" and path == "/api/v0/equity/history/dividends":
            return self._json_response(
                200, {"items": self.history_dividends, "nextPagePath": None}, bucket="history.dividends"
            )
        if method == "GET" and path == "/api/v0/equity/history/transactions":
            return self._json_response(
                200,
                {"items": self.history_transactions, "nextPagePath": None},
                bucket="history.transactions",
            )
        return self._json_response(404, {"message": f"Unknown endpoint: {method} {path}"}, bucket="default")

    def _handle_market_order(self, body: Dict[str, Any]) -> HttpResponse:
        ticker = str(body.get("ticker", ""))
        if ticker not in self._instruments_by_ticker:
            return self._json_response(400, {"message": f"Unknown ticker: {ticker}"}, bucket="orders.create")
        qty = to_decimal(body.get("quantity", 0))
        if qty == 0:
            return self._json_response(400, {"message": "Quantity cannot be zero"}, bucket="orders.create")

        inst = self._instruments_by_ticker[ticker]
        currency = inst["currencyCode"]
        fill_price = self.market_prices.get(ticker, Decimal("100.00"))
        fill_cost_gbp = self._to_gbp(abs(qty) * fill_price, currency)
        taxes: List[Dict[str, Any]] = []
        now_iso = format_utc_timestamp(self._now_utc())
        order_id = self._next_order_id
        self._next_order_id += 1

        # Apply UK stamp duty (0.5%) on UK stock buys and 0.15% FX fee on non-GBP/GBX trades
        fee_total_gbp = Decimal("0.00")
        if qty > 0 and inst["type"] == "STOCK" and inst["isin"].startswith("GB"):
            stamp = _q2(fill_cost_gbp * Decimal("0.005"))
            if stamp > 0:
                fee_total_gbp += stamp
                taxes.append(
                    {
                        "fillId": f"fill-{order_id}",
                        "name": "STAMP_DUTY",
                        "quantity": float(-stamp),
                        "timeCharged": now_iso,
                    }
                )
        if currency not in {"GBP", "GBX"}:
            fx_fee = _q2(fill_cost_gbp * Decimal("0.0015"))
            if fx_fee > 0:
                fee_total_gbp += fx_fee
                taxes.append(
                    {
                        "fillId": f"fill-{order_id}",
                        "name": "CURRENCY_CONVERSION_FEE",
                        "quantity": float(-fx_fee),
                        "timeCharged": now_iso,
                    }
                )

        free_cash = to_decimal(self.cash["free"])
        if qty > 0:
            required = fill_cost_gbp + fee_total_gbp
            if required > free_cash:
                return self._json_response(
                    400, {"message": "Insufficient free funds for market buy"}, bucket="orders.create"
                )
            self._apply_buy_position(ticker, qty, fill_price, now_iso)
            self.cash["free"] = float(_q2(free_cash - required))
        else:
            sell_qty = abs(qty)
            pos = self._find_position(ticker)
            if pos is None or to_decimal(pos["quantity"]) < sell_qty:
                return self._json_response(
                    400, {"message": "Insufficient position quantity to sell"}, bucket="orders.create"
                )
            realized_gbp = self._apply_sell_position(ticker, sell_qty, fill_price)
            self.cash["free"] = float(_q2(free_cash + fill_cost_gbp - fee_total_gbp))
            self.cash["result"] = float(_q2(to_decimal(self.cash["result"]) + realized_gbp))

        self.history_orders.append(
            {
                "id": order_id,
                "type": "MARKET",
                "ticker": ticker,
                "orderedQuantity": float(qty),
                "filledQuantity": float(qty),
                "fillPrice": float(fill_price),
                "fillCost": float(fill_cost_gbp),
                "fillCurrency": self.account_info["currencyCode"],
                "status": "FILLED",
                "dateCreated": now_iso,
                "dateExecuted": now_iso,
                "dateModified": now_iso,
                "taxes": taxes,
            }
        )
        self._recompute_portfolio_and_cash()

        order_payload = {
            "id": order_id,
            "strategy": "QUANTITY",
            "type": "MARKET",
            "ticker": ticker,
            "quantity": float(qty),
            "filledQuantity": float(qty),
            "value": None,
            "filledValue": float(fill_cost_gbp),
            "limitPrice": None,
            "stopPrice": None,
            "status": "FILLED",
            "timeValidity": "DAY",
            "creationTime": now_iso,
        }
        return self._json_response(200, order_payload, bucket="orders.create")

    def _handle_pending_order(self, order_type: str, body: Dict[str, Any]) -> HttpResponse:
        ticker = str(body.get("ticker", ""))
        if ticker not in self._instruments_by_ticker:
            return self._json_response(400, {"message": f"Unknown ticker: {ticker}"}, bucket="orders.create")
        qty = to_decimal(body.get("quantity", 0))
        if qty == 0:
            return self._json_response(400, {"message": "Quantity cannot be zero"}, bucket="orders.create")

        inst = self._instruments_by_ticker[ticker]
        currency = inst["currencyCode"]
        limit_price = to_decimal(body["limitPrice"]) if body.get("limitPrice") is not None else None
        stop_price = to_decimal(body["stopPrice"]) if body.get("stopPrice") is not None else None
        ref_price = limit_price or stop_price or self.market_prices.get(ticker, Decimal("100.00"))

        free_cash = to_decimal(self.cash["free"])
        blocked_cash = to_decimal(self.cash["blocked"])
        reserve_gbp = Decimal("0.00")
        if qty > 0:
            reserve_gbp = self._to_gbp(qty * ref_price, currency)
            if reserve_gbp > free_cash:
                return self._json_response(
                    400, {"message": "Insufficient free funds for order reservation"}, bucket="orders.create"
                )
            self.cash["free"] = float(_q2(free_cash - reserve_gbp))
            self.cash["blocked"] = float(_q2(blocked_cash + reserve_gbp))
        else:
            pos = self._find_position(ticker)
            if pos is None or to_decimal(pos["quantity"]) < abs(qty):
                return self._json_response(
                    400, {"message": "Insufficient position quantity to place sell order"}, bucket="orders.create"
                )

        now_iso = format_utc_timestamp(self._now_utc())
        order_id = self._next_order_id
        self._next_order_id += 1
        order_payload = {
            "id": order_id,
            "strategy": "QUANTITY",
            "type": order_type,
            "ticker": ticker,
            "quantity": float(qty),
            "filledQuantity": 0,
            "value": None,
            "filledValue": None,
            "limitPrice": float(limit_price) if limit_price is not None else None,
            "stopPrice": float(stop_price) if stop_price is not None else None,
            "status": "NEW",
            "timeValidity": str(body.get("timeValidity", "DAY")),
            "creationTime": now_iso,
        }
        self.active_orders.append(order_payload)
        self._recompute_portfolio_and_cash()
        return self._json_response(200, order_payload, bucket="orders.create")

    def _handle_cancel_order(self, order_id: int) -> HttpResponse:
        for idx, order in enumerate(self.active_orders):
            if order["id"] == order_id:
                removed = self.active_orders.pop(idx)
                qty = to_decimal(removed["quantity"])
                if qty > 0:
                    inst = self._instruments_by_ticker[removed["ticker"]]
                    ref_price = (
                        to_decimal(removed["limitPrice"])
                        if removed.get("limitPrice") is not None
                        else (
                            to_decimal(removed["stopPrice"])
                            if removed.get("stopPrice") is not None
                            else self.market_prices.get(removed["ticker"], Decimal("0"))
                        )
                    )
                    released_gbp = self._to_gbp(qty * ref_price, inst["currencyCode"])
                    self.cash["blocked"] = float(max(Decimal("0.00"), _q2(to_decimal(self.cash["blocked"]) - released_gbp)))
                    self.cash["free"] = float(_q2(to_decimal(self.cash["free"]) + released_gbp))
                now_iso = format_utc_timestamp(self._now_utc())
                self.history_orders.append(
                    {
                        "id": removed["id"],
                        "type": removed["type"],
                        "ticker": removed["ticker"],
                        "orderedQuantity": removed["quantity"],
                        "filledQuantity": 0,
                        "fillPrice": None,
                        "fillCost": None,
                        "fillCurrency": self.account_info["currencyCode"],
                        "status": "CANCELLED",
                        "dateCreated": removed["creationTime"],
                        "dateExecuted": None,
                        "dateModified": now_iso,
                        "taxes": [],
                    }
                )
                self._recompute_portfolio_and_cash()
                return self._json_response(200, {"id": order_id, "status": "CANCELLED"}, bucket="orders.cancel")
        return self._json_response(404, {"message": f"Order not found: {order_id}"}, bucket="orders.cancel")

    def _find_position(self, ticker: str) -> Optional[Dict[str, Any]]:
        for pos in self.positions:
            if pos["ticker"] == ticker:
                return pos
        return None

    def _apply_buy_position(self, ticker: str, qty: Decimal, fill_price: Decimal, now_iso: str) -> None:
        inst = self._instruments_by_ticker[ticker]
        pos = self._find_position(ticker)
        if pos is None:
            self.positions.append(
                {
                    "ticker": ticker,
                    "quantity": float(qty),
                    "averagePrice": float(fill_price),
                    "currentPrice": float(fill_price),
                    "ppl": 0.0,
                    "fxPpl": 0.0,
                    "initialFillDate": now_iso,
                    "frontend": "API",
                    "maxBuy": float(to_decimal(inst["maxOpenQuantity"]) - qty),
                    "maxSell": float(qty),
                    "pieQuantity": 0,
                }
            )
            return
        old_qty = to_decimal(pos["quantity"])
        old_avg = to_decimal(pos["averagePrice"])
        new_qty = old_qty + qty
        new_avg = ((old_qty * old_avg) + (qty * fill_price)) / new_qty
        pos["quantity"] = float(new_qty)
        pos["averagePrice"] = float(new_avg.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))
        pos["maxSell"] = float(new_qty)
        pos["maxBuy"] = float(max(Decimal("0"), to_decimal(inst["maxOpenQuantity"]) - new_qty))

    def _apply_sell_position(self, ticker: str, sell_qty: Decimal, fill_price: Decimal) -> Decimal:
        inst = self._instruments_by_ticker[ticker]
        pos = self._find_position(ticker)
        assert pos is not None
        old_qty = to_decimal(pos["quantity"])
        avg_price = to_decimal(pos["averagePrice"])
        realized_native = (fill_price - avg_price) * sell_qty
        realized_gbp = self._to_gbp(realized_native, inst["currencyCode"])
        remaining = old_qty - sell_qty
        if remaining <= 0:
            self.positions = [p for p in self.positions if p["ticker"] != ticker]
        else:
            pos["quantity"] = float(remaining)
            pos["maxSell"] = float(remaining)
            pos["maxBuy"] = float(to_decimal(inst["maxOpenQuantity"]) - remaining)
        return realized_gbp

    def _recompute_portfolio_and_cash(self) -> None:
        total_invested = Decimal("0.00")
        total_ppl = Decimal("0.00")
        for pos in self.positions:
            inst = self._instruments_by_ticker[pos["ticker"]]
            currency = inst["currencyCode"]
            qty = to_decimal(pos["quantity"])
            avg_price = to_decimal(pos["averagePrice"])
            cur_price = self.market_prices.get(pos["ticker"], to_decimal(pos["currentPrice"]))
            pos["currentPrice"] = float(cur_price)
            cost_gbp = self._to_gbp(qty * avg_price, currency)
            mkt_gbp = self._to_gbp(qty * cur_price, currency)
            ppl_gbp = _q2(mkt_gbp - cost_gbp)
            pos["ppl"] = float(ppl_gbp)
            total_invested += cost_gbp
            total_ppl += ppl_gbp

        free = to_decimal(self.cash["free"])
        blocked = to_decimal(self.cash["blocked"])
        pie_cash = to_decimal(self.cash.get("pieCash", 0))
        self.cash["invested"] = float(_q2(total_invested))
        self.cash["ppl"] = float(_q2(total_ppl))
        self.cash["total"] = float(_q2(free + total_invested + total_ppl + blocked + pie_cash))
