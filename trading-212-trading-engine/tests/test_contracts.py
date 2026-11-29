"""Contract tests pinned against documented Trading 212 v0 response fixtures."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from t212_engine.demo_broker import OfflineDemoBrokerTransport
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

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"
CONTRACT_PATH = FIXTURES_DIR / "contracts" / "trading212_v0_responses.json"


class ContractFixtureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
        self.broker = OfflineDemoBrokerTransport(FIXTURES_DIR)

    def test_pinned_contract_samples_parse_into_domain_models(self) -> None:
        endpoints = self.contract["endpoints"]

        info = AccountInfo.from_api(endpoints["GET /api/v0/equity/account/info"]["sample"])
        self.assertEqual(info.currency_code, "GBP")

        cash = AccountCash.from_api(endpoints["GET /api/v0/equity/account/cash"]["sample"])
        self.assertEqual(cash.free, cash.total - cash.invested - cash.ppl - cash.blocked)

        inst = Instrument.from_api(endpoints["GET /api/v0/equity/metadata/instruments"]["sample"][0])
        self.assertEqual(inst.ticker, "AZNl_EQ")
        self.assertEqual(inst.currency_code, "GBX")

        ex = Exchange.from_api(endpoints["GET /api/v0/equity/metadata/exchanges"]["sample"][0])
        self.assertEqual(ex.name, "London Stock Exchange")

        pos = Position.from_api(endpoints["GET /api/v0/equity/portfolio"]["sample"][0])
        self.assertEqual(pos.ticker, "VUAGl_EQ")

        order = BrokerOrder.from_api(endpoints["POST /api/v0/equity/orders/limit"]["sample"])
        self.assertEqual(order.order_type, "LIMIT")

        hist = HistoricalOrder.from_api(endpoints["GET /api/v0/equity/history/orders"]["sample"]["items"][0])
        self.assertEqual(hist.taxes[0].name, "STAMP_DUTY")

        div = DividendRecord.from_api(endpoints["GET /api/v0/equity/history/dividends"]["sample"]["items"][0])
        self.assertEqual(div.ticker, "AZNl_EQ")

        tx = CashTransaction.from_api(endpoints["GET /api/v0/equity/history/transactions"]["sample"]["items"][0])
        self.assertEqual(tx.transaction_type, "DEPOSIT")

    def test_offline_broker_responses_conform_to_pinned_contract_keys(self) -> None:
        endpoints = self.contract["endpoints"]

        def _get(path: str) -> object:
            resp = self.broker.send("GET", f"https://demo.trading212.com{path}", headers={})
            self.assertEqual(resp.status_code, 200)
            # Every response must include standard x-ratelimit-* headers
            for hdr in ("x-ratelimit-limit", "x-ratelimit-period", "x-ratelimit-remaining", "x-ratelimit-reset"):
                self.assertIn(hdr, resp.headers)
            return resp.json()

        info_data = _get("/api/v0/equity/account/info")
        self.assertTrue(set(endpoints["GET /api/v0/equity/account/info"]["required_keys"]).issubset(info_data.keys()))

        cash_data = _get("/api/v0/equity/account/cash")
        self.assertTrue(set(endpoints["GET /api/v0/equity/account/cash"]["required_keys"]).issubset(cash_data.keys()))

        inst_data = _get("/api/v0/equity/metadata/instruments")
        self.assertGreater(len(inst_data), 0)
        self.assertTrue(
            set(endpoints["GET /api/v0/equity/metadata/instruments"]["item_required_keys"]).issubset(inst_data[0].keys())
        )

        ex_data = _get("/api/v0/equity/metadata/exchanges")
        self.assertTrue(
            set(endpoints["GET /api/v0/equity/metadata/exchanges"]["item_required_keys"]).issubset(ex_data[0].keys())
        )

        port_data = _get("/api/v0/equity/portfolio")
        self.assertTrue(
            set(endpoints["GET /api/v0/equity/portfolio"]["item_required_keys"]).issubset(port_data[0].keys())
        )

        for hist_path in (
            "/api/v0/equity/history/orders",
            "/api/v0/equity/history/dividends",
            "/api/v0/equity/history/transactions",
        ):
            payload = _get(hist_path)
            self.assertTrue(set(endpoints[f"GET {hist_path}"]["required_keys"]).issubset(payload.keys()))

        limit_resp = self.broker.send(
            "POST",
            "https://demo.trading212.com/api/v0/equity/orders/limit",
            headers={},
            json_body={
                "ticker": "VUAGl_EQ",
                "quantity": 1,
                "limitPrice": 80.0,
                "timeValidity": "DAY",
            },
        )
        self.assertEqual(limit_resp.status_code, 200)
        self.assertTrue(
            set(endpoints["POST /api/v0/equity/orders/limit"]["required_keys"]).issubset(limit_resp.json().keys())
        )


if __name__ == "__main__":
    unittest.main()
