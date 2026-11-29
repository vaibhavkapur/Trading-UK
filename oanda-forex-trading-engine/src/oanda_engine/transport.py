"""OANDA v20 practice REST and HTTP NDJSON streaming transports (fixture + practice HTTP)."""

from __future__ import annotations

import asyncio
import json
from abc import ABC, abstractmethod
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, AsyncIterator, Iterable, Mapping, Optional, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from oanda_engine.config import EngineConfig, validate_practice_url
from oanda_engine.conversion import FXConverter
from oanda_engine.instruments import InstrumentCatalog
from oanda_engine.models import AccountSnapshot, OrderIntent, PriceQuote, TransactionEvent
from oanda_engine.types import (
    AccountMode,
    StreamDisconnectedError,
    TransportError,
    format_rfc3339,
    parse_rfc3339,
    round_money,
    to_decimal,
)


class OandaTransport(ABC):
    """Abstract transport separating FX domain logic from OANDA v20 HTTP/fixture I/O."""

    @abstractmethod
    async def get_account_snapshot(self) -> AccountSnapshot:
        """Fetch GET /v3/accounts/{accountID}."""

    @abstractmethod
    async def get_instruments(self) -> dict[str, Any]:
        """Fetch GET /v3/accounts/{accountID}/instruments."""

    @abstractmethod
    async def get_transactions_since_id(self, since_id: str) -> tuple[list[dict[str, Any]], str]:
        """Fetch GET /v3/accounts/{accountID}/transactions/sinceid?id=<since_id>."""

    @abstractmethod
    async def create_order(self, intent: OrderIntent, *, now: Optional[datetime] = None) -> dict[str, Any]:
        """Submit POST /v3/accounts/{accountID}/orders."""

    @abstractmethod
    def stream_pricing(self, instruments: Sequence[str]) -> AsyncIterator[dict[str, Any]]:
        """Stream newline-delimited JSON from /v3/accounts/{accountID}/pricing/stream."""

    @abstractmethod
    def stream_transactions(self) -> AsyncIterator[dict[str, Any]]:
        """Stream newline-delimited JSON from /v3/accounts/{accountID}/transactions/stream."""


class FixtureTransport(OandaTransport):
    """Deterministic offline OANDA v20 practice simulator backed by local JSON/NDJSON fixtures.

    Simulates:
    - Instrument discovery
    - Account snapshot state (balance, open trades, lastTransactionID)
    - Pricing and transaction HTTP NDJSON streams (with optional fault/disconnect injection)
    - Market/limit/stop order execution against latest fixture quotes
    - Catch-up retrieval via `transactions/sinceid`
    """

    def __init__(
        self,
        config: EngineConfig,
        *,
        fixtures_dir: Optional[Path] = None,
    ) -> None:
        self._config = config
        self._fixtures_dir = Path(fixtures_dir or config.fixtures_dir)
        self._instruments_payload: dict[str, Any] = self._load_json("instruments.json")
        self._catalog = InstrumentCatalog.from_v20_payload(self._instruments_payload)
        raw_snapshot = self._load_json("account_snapshot.json")
        acct = dict(raw_snapshot["account"])
        acct["id"] = config.account_id
        acct["currency"] = config.home_currency
        acct["hedgingEnabled"] = config.account_mode == AccountMode.HEDGING
        self._account_state: dict[str, Any] = acct
        self._last_tx_id: int = int(raw_snapshot.get("lastTransactionID", acct.get("lastTransactionID", "100")))
        self._transactions: list[dict[str, Any]] = []
        self._quotes: dict[str, PriceQuote] = {}
        self._open_trades: dict[str, dict[str, Any]] = {}
        self._pricing_chunks: list[dict[str, Any]] = self._load_ndjson("pricing_stream.ndjson")
        self._tx_chunks: list[dict[str, Any]] = self._load_ndjson("transaction_stream.ndjson")
        self._disconnect_pricing_after: Optional[int] = None
        self._disconnect_tx_after: Optional[int] = None
        self._prime_initial_quotes()

    def _load_json(self, filename: str) -> dict[str, Any]:
        path = self._fixtures_dir / filename
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)

    def _load_ndjson(self, filename: str) -> list[dict[str, Any]]:
        path = self._fixtures_dir / filename
        if not path.exists():
            return []
        rows: list[dict[str, Any]] = []
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                stripped = line.strip()
                if stripped:
                    rows.append(json.loads(stripped))
        return rows

    def _prime_initial_quotes(self) -> None:
        for chunk in self._pricing_chunks:
            if chunk.get("type") == "PRICE":
                q = PriceQuote.from_v20(chunk)
                self._quotes.setdefault(q.instrument, q)

    def configure_stream_faults(
        self,
        *,
        disconnect_pricing_after: Optional[int] = None,
        disconnect_tx_after: Optional[int] = None,
    ) -> None:
        """Inject deterministic stream disconnect faults for reliability & replay testing."""
        self._disconnect_pricing_after = disconnect_pricing_after
        self._disconnect_tx_after = disconnect_tx_after

    def set_pricing_stream_chunks(self, chunks: Iterable[dict[str, Any]]) -> None:
        self._pricing_chunks = [dict(c) for c in chunks]

    def set_transaction_stream_chunks(self, chunks: Iterable[dict[str, Any]]) -> None:
        self._tx_chunks = [dict(c) for c in chunks]

    def publish_quote(self, raw_quote: Mapping[str, Any]) -> PriceQuote:
        quote = PriceQuote.from_v20(raw_quote)
        self._quotes[quote.instrument] = quote
        return quote

    def inject_broker_transaction(self, raw_tx: Mapping[str, Any]) -> dict[str, Any]:
        """Record a broker-side transaction (e.g., occurring during a stream outage)."""
        tx = dict(raw_tx)
        tx["accountID"] = self._config.account_id
        tx_id = int(tx["id"])
        existing_ids = {int(t["id"]) for t in self._transactions}
        if tx_id not in existing_ids:
            self._transactions.append(tx)
            self._transactions.sort(key=lambda item: int(item["id"]))
        if tx_id > self._last_tx_id:
            self._last_tx_id = tx_id
        self._account_state["lastTransactionID"] = str(self._last_tx_id)
        if tx.get("accountBalance") is not None:
            self._account_state["balance"] = str(tx["accountBalance"])
        if tx.get("type") == "ORDER_FILL":
            pl = to_decimal(tx.get("pl", "0"))
            self._account_state["pl"] = str(round_money(to_decimal(self._account_state["pl"]) + pl))
        if tx.get("type") == "DAILY_FINANCING":
            fin = to_decimal(tx.get("financing", "0"))
            self._account_state["financing"] = str(
                round_money(to_decimal(self._account_state["financing"]) + fin)
            )
        return tx

    async def get_account_snapshot(self) -> AccountSnapshot:
        payload = {
            "account": dict(self._account_state),
            "lastTransactionID": str(self._last_tx_id),
        }
        return AccountSnapshot.from_v20(payload)

    async def get_instruments(self) -> dict[str, Any]:
        return {
            "instruments": list(self._instruments_payload["instruments"]),
            "lastTransactionID": str(self._last_tx_id),
        }

    async def get_transactions_since_id(self, since_id: str) -> tuple[list[dict[str, Any]], str]:
        cursor = int(since_id)
        missed = [dict(t) for t in self._transactions if int(t["id"]) > cursor]
        return missed, str(self._last_tx_id)

    async def create_order(
        self,
        intent: OrderIntent,
        *,
        now: Optional[datetime] = None,
    ) -> dict[str, Any]:
        inst = self._catalog.get(intent.instrument)
        quote = self._quotes.get(inst.name)
        if quote is None:
            raise TransportError(f"No fixture quote available for {inst.name}")
        exec_time = now or quote.time
        fill_price = quote.ask if intent.units > 0 else quote.bid
        if intent.price_bound is not None:
            if intent.units > 0 and fill_price > intent.price_bound:
                raise TransportError(
                    f"Ask price {fill_price} breached BUY priceBound {intent.price_bound}"
                )
            if intent.units < 0 and fill_price < intent.price_bound:
                raise TransportError(
                    f"Bid price {fill_price} breached SELL priceBound {intent.price_bound}"
                )

        order_tx_id = self._next_tx_id()
        fill_tx_id = self._next_tx_id()
        client_ext = {}
        if intent.client_order_id:
            client_ext["id"] = intent.client_order_id
        if intent.comment:
            client_ext["comment"] = intent.comment

        order_tx: dict[str, Any] = {
            "id": str(order_tx_id),
            "time": format_rfc3339(exec_time),
            "accountID": self._config.account_id,
            "type": f"{intent.order_type.value}_ORDER",
            "instrument": inst.name,
            "units": str(intent.units),
            "timeInForce": intent.time_in_force.value,
            "positionFill": "DEFAULT",
            "reason": "CLIENT_ORDER",
            "clientExtensions": client_ext,
        }

        # Compute broker-side realised P&L for the simulated fill so broker snapshot stays aligned
        realised_pl_home = self._apply_simulated_fill_to_broker_book(
            fill_tx_id=str(fill_tx_id),
            instrument_name=inst.name,
            units=intent.units,
            fill_price=fill_price,
            close_trade_id=intent.close_trade_id,
        )
        new_balance = round_money(to_decimal(self._account_state["balance"]) + realised_pl_home)
        self._account_state["balance"] = str(new_balance)
        self._account_state["pl"] = str(
            round_money(to_decimal(self._account_state["pl"]) + realised_pl_home)
        )
        self._account_state["lastTransactionID"] = str(fill_tx_id)

        fill_tx: dict[str, Any] = {
            "id": str(fill_tx_id),
            "time": format_rfc3339(exec_time),
            "accountID": self._config.account_id,
            "type": "ORDER_FILL",
            "orderID": str(order_tx_id),
            "instrument": inst.name,
            "units": str(intent.units),
            "price": str(fill_price),
            "pl": str(realised_pl_home),
            "financing": "0.0000",
            "commission": "0.0000",
            "accountBalance": str(new_balance),
            "reason": f"{intent.order_type.value}_ORDER",
            "clientExtensions": client_ext,
        }
        if intent.close_trade_id:
            fill_tx["tradesClosed"] = [
                {
                    "tradeID": intent.close_trade_id,
                    "units": str(intent.units),
                    "price": str(fill_price),
                    "realizedPL": str(realised_pl_home),
                }
            ]

        self._transactions.append(order_tx)
        self._transactions.append(fill_tx)
        return {
            "orderCreateTransaction": order_tx,
            "orderFillTransaction": fill_tx,
            "relatedTransactionIDs": [str(order_tx_id), str(fill_tx_id)],
            "lastTransactionID": str(fill_tx_id),
        }

    def sync_broker_book_from_transaction(self, raw_tx: Mapping[str, Any]) -> None:
        """Keep the fixture broker's simulated book aligned with replayed fixture stream events."""
        tx = TransactionEvent.from_v20(raw_tx)
        self.inject_broker_transaction(raw_tx)
        if tx.tx_type == "ORDER_FILL" and tx.instrument and tx.price is not None:
            close_id = None
            closed = raw_tx.get("tradesClosed") or []
            if closed:
                close_id = str(closed[0].get("tradeID", "")) or None
            self._apply_simulated_fill_to_broker_book(
                fill_tx_id=tx.transaction_id,
                instrument_name=tx.instrument,
                units=tx.units,
                fill_price=tx.price,
                close_trade_id=close_id,
            )

    def _apply_simulated_fill_to_broker_book(
        self,
        *,
        fill_tx_id: str,
        instrument_name: str,
        units: Decimal,
        fill_price: Decimal,
        close_trade_id: Optional[str] = None,
    ) -> Decimal:
        inst = self._catalog.get(instrument_name)
        converter = FXConverter(self._quotes)
        realised_quote = Decimal("0")

        if self._config.account_mode == AccountMode.HEDGING:
            if close_trade_id and close_trade_id in self._open_trades:
                trade = self._open_trades[close_trade_id]
                open_units = to_decimal(trade["units"])
                open_price = to_decimal(trade["price"])
                if (open_units > 0 and units < 0) or (open_units < 0 and units > 0):
                    close_abs = min(abs(open_units), abs(units))
                    if open_units > 0:
                        realised_quote += close_abs * (fill_price - open_price)
                        remaining_open = open_units - close_abs
                    else:
                        realised_quote += close_abs * (open_price - fill_price)
                        remaining_open = open_units + close_abs
                    if remaining_open == 0:
                        del self._open_trades[close_trade_id]
                    else:
                        trade["units"] = str(remaining_open)
                    pnl_home, _ = converter.convert_pnl(
                        realised_quote,
                        inst.quote_currency,
                        self._config.home_currency,
                        override_pair_price=(inst.name, fill_price),
                    )
                    return pnl_home
            self._open_trades[fill_tx_id] = {
                "id": fill_tx_id,
                "instrument": inst.name,
                "units": str(units),
                "price": str(fill_price),
            }
            return Decimal("0.0000")

        # Netting mode: FIFO / average reduction against open trades for the same instrument
        remaining = units
        same_inst_ids = [
            tid for tid, t in list(self._open_trades.items()) if t["instrument"] == inst.name
        ]
        for tid in same_inst_ids:
            if remaining == 0:
                break
            trade = self._open_trades[tid]
            open_units = to_decimal(trade["units"])
            open_price = to_decimal(trade["price"])
            if (open_units > 0 and remaining < 0) or (open_units < 0 and remaining > 0):
                close_abs = min(abs(open_units), abs(remaining))
                if open_units > 0:
                    realised_quote += close_abs * (fill_price - open_price)
                    new_open = open_units - close_abs
                    remaining += close_abs
                else:
                    realised_quote += close_abs * (open_price - fill_price)
                    new_open = open_units + close_abs
                    remaining -= close_abs
                if new_open == 0:
                    del self._open_trades[tid]
                else:
                    trade["units"] = str(new_open)

        if remaining != 0:
            self._open_trades[fill_tx_id] = {
                "id": fill_tx_id,
                "instrument": inst.name,
                "units": str(remaining),
                "price": str(fill_price),
            }

        if realised_quote == 0:
            return Decimal("0.0000")
        pnl_home, _ = converter.convert_pnl(
            realised_quote,
            inst.quote_currency,
            self._config.home_currency,
            override_pair_price=(inst.name, fill_price),
        )
        return pnl_home

    def _next_tx_id(self) -> int:
        self._last_tx_id += 1
        return self._last_tx_id

    async def stream_pricing(self, instruments: Sequence[str]) -> AsyncIterator[dict[str, Any]]:
        allowed = {i.upper() for i in instruments}
        emitted = 0
        for chunk in list(self._pricing_chunks):
            if self._disconnect_pricing_after is not None and emitted >= self._disconnect_pricing_after:
                raise StreamDisconnectedError("Simulated pricing HTTP stream disconnect")
            if chunk.get("type") == "PRICE":
                inst = str(chunk.get("instrument", "")).upper()
                if allowed and inst not in allowed:
                    continue
                self.publish_quote(chunk)
            emitted += 1
            await asyncio.sleep(0)
            yield dict(chunk)

    async def stream_transactions(self) -> AsyncIterator[dict[str, Any]]:
        emitted = 0
        for chunk in list(self._tx_chunks):
            if self._disconnect_tx_after is not None and emitted >= self._disconnect_tx_after:
                raise StreamDisconnectedError("Simulated transaction HTTP stream disconnect")
            if chunk.get("type") != "HEARTBEAT" and chunk.get("id") is not None:
                # Only update broker state once per unique transaction ID
                tx_id = int(chunk["id"])
                if tx_id not in {int(t["id"]) for t in self._transactions}:
                    self.sync_broker_book_from_transaction(chunk)
            emitted += 1
            await asyncio.sleep(0)
            yield dict(chunk)


class V20PracticeHttpTransport(OandaTransport):
    """OANDA v20 PRACTICE REST and HTTP chunked NDJSON streaming transport (NOT WebSocket).

    Uses `httpx` asynchronously when installed, and falls back to stdlib `urllib` via
    `asyncio.to_thread` when running without optional third-party HTTP dependencies.
    Never permits live OANDA endpoints and never exposes the Bearer token in logs/repr.
    """

    def __init__(self, config: EngineConfig, *, timeout_seconds: float = 15.0) -> None:
        self._config = config
        self._rest_base = validate_practice_url(config.rest_base_url, stream=False)
        self._stream_base = validate_practice_url(config.stream_base_url, stream=True)
        self._timeout = timeout_seconds

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._config.api_token.reveal()}",
            "Content-Type": "application/json",
            "Accept-Datetime-Format": "RFC3339",
        }

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Mapping[str, str]] = None,
        body: Optional[Mapping[str, Any]] = None,
    ) -> dict[str, Any]:
        url = f"{self._rest_base}{path}"
        if params:
            url = f"{url}?{urlencode(params)}"
        validate_practice_url(url, stream=False)

        try:
            import httpx  # type: ignore

            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.request(
                    method,
                    url,
                    headers=self._headers(),
                    json=dict(body) if body is not None else None,
                )
                resp.raise_for_status()
                return resp.json()
        except ImportError:
            return await asyncio.to_thread(self._urllib_json, method, url, body)
        except Exception as exc:  # pragma: no cover - live network path
            raise TransportError(f"OANDA practice REST {method} {path} failed: {exc}") from exc

    def _urllib_json(
        self,
        method: str,
        url: str,
        body: Optional[Mapping[str, Any]],
    ) -> dict[str, Any]:
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        req = Request(url, data=payload, headers=self._headers(), method=method)
        try:
            with urlopen(req, timeout=self._timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (HTTPError, URLError) as exc:
            raise TransportError(f"OANDA practice REST {method} {url} failed: {exc}") from exc

    async def get_account_snapshot(self) -> AccountSnapshot:
        data = await self._request_json("GET", f"/v3/accounts/{self._config.account_id}")
        return AccountSnapshot.from_v20(data)

    async def get_instruments(self) -> dict[str, Any]:
        return await self._request_json("GET", f"/v3/accounts/{self._config.account_id}/instruments")

    async def get_transactions_since_id(self, since_id: str) -> tuple[list[dict[str, Any]], str]:
        data = await self._request_json(
            "GET",
            f"/v3/accounts/{self._config.account_id}/transactions/sinceid",
            params={"id": str(since_id)},
        )
        return list(data.get("transactions", [])), str(data.get("lastTransactionID", since_id))

    async def create_order(
        self,
        intent: OrderIntent,
        *,
        now: Optional[datetime] = None,
    ) -> dict[str, Any]:
        order_body: dict[str, Any] = {
            "type": intent.order_type.value,
            "instrument": intent.instrument,
            "units": str(intent.units),
            "timeInForce": intent.time_in_force.value,
            "positionFill": "DEFAULT",
        }
        if intent.price is not None:
            order_body["price"] = str(intent.price)
        if intent.price_bound is not None:
            order_body["priceBound"] = str(intent.price_bound)
        if intent.client_order_id or intent.comment:
            order_body["clientExtensions"] = {
                k: v
                for k, v in (
                    ("id", intent.client_order_id),
                    ("comment", intent.comment),
                )
                if v
            }
        return await self._request_json(
            "POST",
            f"/v3/accounts/{self._config.account_id}/orders",
            body={"order": order_body},
        )

    async def stream_pricing(self, instruments: Sequence[str]) -> AsyncIterator[dict[str, Any]]:
        url = (
            f"{self._stream_base}/v3/accounts/{self._config.account_id}/pricing/stream"
            f"?{urlencode({'instruments': ','.join(i.upper() for i in instruments)})}"
        )
        async for chunk in self._stream_ndjson(url):
            yield chunk

    async def stream_transactions(self) -> AsyncIterator[dict[str, Any]]:
        url = f"{self._stream_base}/v3/accounts/{self._config.account_id}/transactions/stream"
        async for chunk in self._stream_ndjson(url):
            yield chunk

    async def _stream_ndjson(self, url: str) -> AsyncIterator[dict[str, Any]]:
        validate_practice_url(url, stream=True)
        try:
            import httpx  # type: ignore

            async with httpx.AsyncClient(timeout=None) as client:
                async with client.stream("GET", url, headers=self._headers()) as resp:
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        stripped = line.strip()
                        if stripped:
                            yield json.loads(stripped)
            return
        except ImportError:
            pass
        except Exception as exc:  # pragma: no cover - live network path
            raise StreamDisconnectedError(f"HTTP stream interrupted: {exc}") from exc

        # Stdlib fallback for chunked HTTP NDJSON streaming
        req = Request(url, headers=self._headers(), method="GET")
        try:
            resp = await asyncio.to_thread(urlopen, req, self._timeout)
        except (HTTPError, URLError) as exc:
            raise StreamDisconnectedError(f"HTTP stream failed to open: {exc}") from exc
        try:
            while True:
                raw_line = await asyncio.to_thread(resp.readline)
                if not raw_line:
                    break
                stripped = raw_line.decode("utf-8").strip()
                if stripped:
                    yield json.loads(stripped)
        finally:
            resp.close()


def create_transport(config: EngineConfig) -> OandaTransport:
    """Instantiate the configured practice transport (fixture by default)."""
    if config.transport == "fixture":
        return FixtureTransport(config)
    return V20PracticeHttpTransport(config)
