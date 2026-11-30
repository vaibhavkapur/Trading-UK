"""Project 11 -- ``oanda-mcp-server``: fixture-backed FX analysis.

The sibling is a TypeScript MCP server for OANDA FX analytics. The adapter
starts its built stdio entry point (``dist/src/index.js``) in ``fixture`` mode,
where ``FixtureTransport`` serves synthetic fixtures; the sibling's practice
HTTP transport is never constructed.

Tool review (``src/mcp/server.ts``, ``src/domain/*.ts``):

* allowlisted, read-only: ``list_instruments``, ``get_prices``,
  ``get_exposure``, ``get_transactions`` and ``calculate_risk``.
  ``calculate_risk`` carries no write marker; its implementation reads the
  account snapshot, instruments and quotes and returns pip value, notional,
  margin and stop risk for a *hypothetical* trade -- it stores nothing and
  creates no proposal;
* excluded: ``create_practice_proposal`` (stores an expiring order proposal),
  ``submit_practice_proposal`` (submits a practice order) and
  ``reconcile_account`` (forces a full ledger/position reconciliation that
  rewrites the server's reconciliation state; not needed for research, so it
  is excluded on the "when in doubt" rule).

Fixture coverage (``fixtures/*.json``): quotes timestamped
``2026-11-26T10:29:58Z`` for GBP_USD, EUR_GBP, EUR_USD, USD_JPY, GBP_JPY,
USD_CHF, AUD_USD and XAU_USD; one GBP practice account (snapshot
``2026-11-26T10:30:00Z``) with four open positions and five transactions.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar, Optional, Sequence

from uk_trading.domain.errors import (
    IntegrationFailure,
    MissingFX,
    MissingMarketData,
    PlatformError,
    StaleData,
    ValidationFailure,
)
from uk_trading.domain.models import AdapterEvidence, ResearchEvidence
from uk_trading.integrations.mcp.base import McpResearchAdapter, McpSession, parse_utc, require_clock


class OandaMCPClient(McpResearchAdapter):
    project_number = 11
    project_dir = "oanda-mcp-server"
    capability = "OandaMCPClient"
    responsibility = "FX research and exposure inspection"
    required_proof = "fixture-backed FX analysis"
    operations = ["list_tools", "call", "fx_prices", "fx_exposure", "fx_risk", "instruments"]
    limitations = [
        "fixture mode only: synthetic OANDA practice fixtures, no OANDA connectivity",
        "fixtures cover GBP_USD, EUR_GBP, EUR_USD, USD_JPY, GBP_JPY, USD_CHF, AUD_USD and XAU_USD, "
        "all quoted at 2026-11-26T10:29:58Z",
        "the server derives quote age, the stale flag and FX market-hours status from its wall clock; those "
        "fields are removed and staleness is restated against the supplied clock in point_in_time",
        "margin uses the fixture's flat per-instrument marginRate; exposure is reported in the GBP account currency",
        "units are signed OANDA units (BUY positive, SELL negative)",
        "sibling-native names are required: instrument.venue_ids['OANDA'] (e.g. GBP_USD for GBP/USD)",
    ]

    server_name = "oanda-mcp-server"
    config_source = ("configs", "practice.example.json")
    config_env_var = "OANDA_MCP_CONFIG"
    fixture_files = (
        "fixtures/account.json",
        "fixtures/instruments.json",
        "fixtures/prices.json",
        "fixtures/transactions.json",
    )
    read_only_tools: ClassVar[frozenset[str]] = frozenset(
        {"list_instruments", "get_prices", "get_exposure", "get_transactions", "calculate_risk"}
    )
    excluded_tools: ClassVar[dict[str, str]] = {
        "create_practice_proposal": "stores an expiring practice order proposal",
        "submit_practice_proposal": "submits a practice order for an approved proposal",
        "reconcile_account": "forces a full ledger/position reconciliation that rewrites server reconciliation state",
    }
    volatile_keys: ClassVar[frozenset[str]] = frozenset(
        {"correlationId", "timestampUtc", "asOf", "marketStatus", "ageMs", "stale", "utcTimestamp"}
    )
    error_code_map: ClassVar[dict[str, type[PlatformError]]] = {
        "INSTRUMENT_NOT_FOUND": MissingMarketData,
        "INVALID_UNIT_SIGN": ValidationFailure,
        "INVALID_UNIT_PRECISION": ValidationFailure,
        "INVALID_PRICE_PRECISION": ValidationFailure,
        "INVALID_ORDER_SIZE": ValidationFailure,
        "FX_CONVERSION_UNAVAILABLE": MissingFX,
        "STALE_QUOTE": StaleData,
    }

    # -- launch ------------------------------------------------------------

    def offline_config(self, raw: dict[str, Any], workdir: Path) -> dict[str, Any]:
        raw["mode"] = "fixture"
        raw["environment"] = "practice"
        raw["fixtureDir"] = str(self.fixture_path("fixtures"))
        return raw

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _data(raw: dict[str, Any], tool: str) -> dict[str, Any]:
        data = raw.get("data")
        if raw.get("tool") != tool or not isinstance(data, dict):
            raise IntegrationFailure(f"oanda-mcp-server:{tool} returned an unexpected envelope")
        return data

    def _quote_fixture_time(self) -> datetime:
        """Latest quote timestamp in the price fixture (what every valuation is marked against)."""
        prices = self.fixture_json("fixtures", "prices.json").get("prices")
        if not isinstance(prices, list) or not prices:
            raise IntegrationFailure("oanda-mcp-server price fixture has no quotes")
        return max(parse_utc(row.get("time"), field="fixtures/prices.json:prices[].time") for row in prices)

    def _snapshot_fixture_time(self) -> datetime:
        return parse_utc(self.fixture_json("fixtures", "account.json").get("asOf"), field="fixtures/account.json:asOf")

    # -- typed research ------------------------------------------------------

    def fx_prices(
        self, instruments: Sequence[str], *, as_of: datetime, session: Optional[McpSession] = None
    ) -> ResearchEvidence:
        """Bid/ask/mid snapshots and spread in pips for OANDA instrument names (``get_prices``)."""
        clock = require_clock(as_of)
        arguments = {"instruments": list(instruments), "useCache": False}
        with self._use(session) as live:
            raw = live.call("get_prices", arguments)
        prices = self._data(raw, "get_prices").get("prices")
        if not isinstance(prices, list) or len(prices) != len(arguments["instruments"]):
            raise IntegrationFailure("oanda-mcp-server:get_prices did not return one quote per instrument")
        if any(row.get("source") != "fixture" for row in prices):
            raise IntegrationFailure("oanda-mcp-server:get_prices did not answer from its fixture transport")
        times = [parse_utc(row.get("time"), field="get_prices:prices[].time") for row in prices]
        claims = [
            f"{row.get('instrument')}: bid {row.get('bid')} / ask {row.get('ask')}, mid {row.get('mid')}, "
            f"spread {row.get('spreadPips')} pips, status {row.get('status')}, quoted at {row.get('time')}"
            for row in prices
        ]
        return self.tool_evidence(
            "get_prices",
            arguments,
            raw,
            as_of=clock,
            effective_time=min(times),
            availability_time=max(times),
            claims=claims,
            limitations=["effective time is the oldest fixture quote time in the result"],
        )

    def fx_exposure(self, *, as_of: datetime, session: Optional[McpSession] = None) -> ResearchEvidence:
        """Per-currency net exposure, NAV and margin reconciled to GBP (``get_exposure``)."""
        clock = require_clock(as_of)
        arguments = {"includePositionBreakdown": True}
        with self._use(session) as live:
            raw = live.call("get_exposure", arguments)
        data = self._data(raw, "get_exposure")
        recon, exposures = data.get("reconciliation"), data.get("currencyExposures")
        if not isinstance(recon, dict) or not isinstance(exposures, list):
            raise IntegrationFailure("oanda-mcp-server:get_exposure returned no reconciliation/exposure objects")
        ccy = data.get("accountCurrency")
        claims = [
            f"account {data.get('accountId')} ({ccy}): balance {recon.get('balanceAccountCcy')}, unrealised P&L "
            f"{recon.get('totalUnrealizedPlAccountCcy')}, NAV {recon.get('navAccountCcy')}",
            f"gross position notional {recon.get('grossPositionNotionalAccountCcy')} {ccy}, margin used "
            f"{recon.get('marginUsedAccountCcy')} {ccy} ({recon.get('marginUtilizationPct')}%), "
            f"reconciled={recon.get('reconciled')} (residual {recon.get('triangulationResidualAccountCcy')})",
        ]
        claims.extend(
            f"net {row.get('currency')} exposure {row.get('netCurrencyAmount')} = "
            f"{row.get('netAccountCcyEquivalent')} {ccy}"
            for row in exposures
        )
        return self.tool_evidence(
            "get_exposure",
            arguments,
            raw,
            as_of=clock,
            effective_time=self._quote_fixture_time(),
            availability_time=self._snapshot_fixture_time(),
            claims=claims,
            limitations=["positions are marked to the fixture quotes; effective time is the fixture quote time"],
        )

    def fx_risk(
        self,
        instrument: str,
        side: str,
        units: str,
        *,
        as_of: datetime,
        stop_loss_price: Optional[str] = None,
        entry_price: Optional[str] = None,
        session: Optional[McpSession] = None,
    ) -> ResearchEvidence:
        """Pip value, notional, margin and stop risk in GBP for a hypothetical trade (``calculate_risk``).

        An analysis only (``kind="interpretation"``): nothing is proposed or stored.
        """
        clock = require_clock(as_of)
        for name, value in (("units", units), ("stop_loss_price", stop_loss_price), ("entry_price", entry_price)):
            if value is not None and not isinstance(value, str):
                raise ValidationFailure(f"{name} must be an exact decimal string")
        arguments: dict[str, Any] = {"instrument": instrument, "side": side, "units": units}
        if stop_loss_price is not None:
            arguments["stopLossPrice"] = stop_loss_price
        if entry_price is not None:
            arguments["entryPrice"] = entry_price
        with self._use(session) as live:
            raw = live.call("calculate_risk", arguments)
        risk = self._data(raw, "calculate_risk").get("risk")
        if not isinstance(risk, dict):
            raise IntegrationFailure("oanda-mcp-server:calculate_risk returned no risk object")
        ccy = risk.get("accountCurrency")
        claims = [
            f"hypothetical {risk.get('side')} {risk.get('units')} {risk.get('instrument')} at "
            f"{risk.get('entryPrice')}: notional {risk.get('notionalAccountCcy')} {ccy}, margin required "
            f"{risk.get('marginRequiredAccountCcy')} {ccy}, pip value {risk.get('pipValueAccountCcy')} {ccy}",
        ]
        if risk.get("stopLossPrice") is not None:
            claims.append(
                f"stop at {risk.get('stopLossPrice')} = {risk.get('stopDistancePips')} pips: risk "
                f"{risk.get('riskAmountAccountCcy')} {ccy} ({risk.get('riskPctOfNav')}% of NAV)"
            )
        return self.tool_evidence(
            "calculate_risk",
            arguments,
            raw,
            as_of=clock,
            effective_time=self._quote_fixture_time(),
            availability_time=self._snapshot_fixture_time(),
            claims=claims,
            limitations=[
                "hypothetical trade analysis only: no proposal, approval or order is created",
                f"rounding: {risk.get('roundingPolicy')}",
            ],
            kind="interpretation",
        )

    def instruments(
        self, *, as_of: datetime, currency: Optional[str] = None, session: Optional[McpSession] = None
    ) -> ResearchEvidence:
        """Instrument precision, pip location, order bounds and margin rates (``list_instruments``)."""
        clock = require_clock(as_of)
        arguments: dict[str, Any] = {}
        if currency is not None:
            arguments["currencyFilter"] = currency
        with self._use(session) as live:
            raw = live.call("list_instruments", arguments)
        rows = self._data(raw, "list_instruments").get("instruments")
        if not isinstance(rows, list):
            raise IntegrationFailure("oanda-mcp-server:list_instruments returned no instrument list")
        if not rows:
            raise MissingMarketData("OANDA fixtures contain no instrument for that filter", details=arguments)
        claims: list[str] = [
            f"{row.get('name')} ({row.get('type')}): pip location {row.get('pipLocation')}, display precision "
            f"{row.get('displayPrecision')}, margin rate {row.get('marginRate')}, "
            f"min trade size {row.get('minimumTradeSize')}"
            for row in rows
        ]
        fixture_time = self._snapshot_fixture_time()
        return self.tool_evidence(
            "list_instruments",
            arguments,
            raw,
            as_of=clock,
            effective_time=fixture_time,
            availability_time=fixture_time,
            claims=claims,
            limitations=["the instrument fixture has no timestamp; the account snapshot time is used"],
        )

    # -- contract ------------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        clock = self.settings.scenario_clock
        with self.session() as session:
            tools = session.describe_tools()
            prices = self.fx_prices(["GBP_USD", "EUR_GBP"], as_of=clock, session=session)
            exposure = self.fx_exposure(as_of=clock, session=session)
            risk = self.fx_risk("GBP_USD", "BUY", "2500", as_of=clock, stop_loss_price="1.26920", session=session)
            deny = self.deny_proof(session)
        recon = exposure.payload["data"]["data"]["reconciliation"]
        risk_data = risk.payload["data"]["data"]["risk"]
        proof = {
            "prices": [
                {key: row.get(key) for key in ("instrument", "time", "bid", "ask", "mid", "spreadPips")}
                for row in prices.payload["data"]["data"]["prices"]
            ],
            "exposure": {
                key: recon.get(key)
                for key in (
                    "navAccountCcy",
                    "grossPositionNotionalAccountCcy",
                    "marginUsedAccountCcy",
                    "marginUtilizationPct",
                    "reconciled",
                )
            },
            "net_currency_exposure_gbp": {
                row["currency"]: row["netAccountCcyEquivalent"]
                for row in exposure.payload["data"]["data"]["currencyExposures"]
            },
            "risk": {
                key: risk_data.get(key)
                for key in (
                    "instrument",
                    "units",
                    "entryPrice",
                    "stopDistancePips",
                    "notionalAccountCcy",
                    "marginRequiredAccountCcy",
                    "riskAmountAccountCcy",
                )
            },
            "evidence": self.evidence_summary((prices, exposure, risk)),
        }
        return self.self_check_evidence(
            tools=tools,
            proof=proof,
            deny=deny,
            invoked_tools=["get_prices", "get_exposure", "calculate_risk"],
        )
