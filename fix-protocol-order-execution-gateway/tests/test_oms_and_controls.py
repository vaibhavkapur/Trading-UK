"""Unit tests for OMS state machine, ExecID dedupe, out-of-order handling, and pre-trade controls."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import sys
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from fix_gateway.observability.metrics import GatewayMetrics
from fix_gateway.oms.controls import PreTradeControlGate
from fix_gateway.oms.models import (
    ControlConfig,
    MarketReferenceSnapshot,
    NewOrderRequest,
    OrderCancelInput,
)
from fix_gateway.oms.state_machine import OmsStateMachine
from fix_gateway.protocol.constants import (
    CxlRejReason,
    CxlRejResponseTo,
    ExecType,
    MsgType,
    OrdStatus,
    OrdType,
    Side,
    Tag,
)
from fix_gateway.protocol.message import FixMessage
from fix_gateway.storage.sqlite_store import SqliteGatewayStore


class TestOmsAndControls(unittest.TestCase):
    def setUp(self) -> None:
        self.store = SqliteGatewayStore(":memory:")
        self.metrics = GatewayMetrics()
        self.oms = OmsStateMachine(
            oms_store=self.store,
            audit_store=self.store,
            session_id="FIX.4.4:INIT->ACC",
            config_version="1.0.0-test",
            metrics=self.metrics,
        )
        self.now_utc = datetime(2026, 11, 28, 12, 0, 30, tzinfo=timezone.utc)
        self.market_ref = MarketReferenceSnapshot.from_json_file(
            PROJECT_ROOT / "fixtures" / "market_reference.json",
            as_of_override=self.now_utc - timedelta(seconds=10),
        )
        self.controls = PreTradeControlGate(
            config=ControlConfig(config_version="1.0.0-test"),
            market_ref=self.market_ref,
            oms_store=self.store,
        )

    def tearDown(self) -> None:
        self.store.close()

    def _exec_msg(
        self,
        cl_ord_id: str,
        exec_id: str,
        exec_type: str,
        ord_status: str,
        last_qty: str = "0",
        last_px: str = "0",
        cum_qty: str = "0",
        leaves_qty: str = "100",
        avg_px: str = "0",
        orig_cl_ord_id: str | None = None,
        poss_dup: bool = False,
    ) -> FixMessage:
        m = FixMessage()
        m.set(Tag.MSG_TYPE, MsgType.EXECUTION_REPORT)
        m.set(Tag.ORDER_ID, "V-1001")
        m.set(Tag.CL_ORD_ID, cl_ord_id)
        if orig_cl_ord_id:
            m.set(Tag.ORIG_CL_ORD_ID, orig_cl_ord_id)
        m.set(Tag.EXEC_ID, exec_id)
        m.set(Tag.EXEC_TYPE, exec_type)
        m.set(Tag.ORD_STATUS, ord_status)
        m.set(Tag.SYMBOL, "AZN.L")
        m.set(Tag.SIDE, Side.BUY)
        m.set(Tag.LAST_QTY, last_qty)
        m.set(Tag.LAST_PX, last_px)
        m.set(Tag.CUM_QTY, cum_qty)
        m.set(Tag.LEAVES_QTY, leaves_qty)
        m.set(Tag.AVG_PX, avg_px)
        if poss_dup:
            m.set(Tag.POSS_DUP_FLAG, "Y")
        return m

    def test_duplicate_execution_report_does_not_double_count_fills(self) -> None:
        self.oms.register_new_order(
            NewOrderRequest(
                cl_ord_id="ORD-DUP-1",
                symbol="AZN.L",
                side=Side.BUY,
                ord_type=OrdType.LIMIT,
                order_qty=Decimal("1000"),
                price=Decimal("112.50"),
                currency="GBP",
            )
        )
        fill1 = self._exec_msg(
            cl_ord_id="ORD-DUP-1",
            exec_id="EXEC-001",
            exec_type=ExecType.TRADE,
            ord_status=OrdStatus.PARTIALLY_FILLED,
            last_qty="400",
            last_px="112.40",
            cum_qty="400",
            leaves_qty="600",
            avg_px="112.40",
        )
        r1 = self.oms.apply_execution_report(fill1)
        self.assertTrue(r1.applied)
        self.assertFalse(r1.duplicate)

        # Replay identical ExecID both as PossDup=Y and as fresh message
        r2 = self.oms.apply_execution_report(fill1)
        self.assertFalse(r2.applied)
        self.assertTrue(r2.duplicate)
        self.assertEqual(r2.order.cum_qty, Decimal("400"))
        self.assertEqual(r2.order.leaves_qty, Decimal("600"))
        self.assertEqual(r2.order.avg_px, Decimal("112.400000"))
        self.assertEqual(self.metrics.get("oms.duplicate_exec_id_suppressed"), 1)

    def test_out_of_order_events_and_cancel_reject_preserve_valid_state(self) -> None:
        self.oms.register_new_order(
            NewOrderRequest(
                cl_ord_id="ORD-OOO-1",
                symbol="AZN.L",
                side=Side.BUY,
                ord_type=OrdType.LIMIT,
                order_qty=Decimal("1000"),
                price=Decimal("112.50"),
                currency="GBP",
            )
        )
        # 1. Partial fill arrives BEFORE New ack (out-of-order)
        self.oms.apply_execution_report(
            self._exec_msg(
                "ORD-OOO-1", "EX-PF-1", ExecType.TRADE, OrdStatus.PARTIALLY_FILLED,
                last_qty="300", last_px="112.40", cum_qty="300", leaves_qty="700", avg_px="112.40"
            )
        )
        # 2. Late New ack arrives -> must NOT regress status from PARTIALLY_FILLED back to NEW
        late_new = self.oms.apply_execution_report(
            self._exec_msg("ORD-OOO-1", "EX-NEW-LATE", ExecType.NEW, OrdStatus.NEW, leaves_qty="1000")
        )
        self.assertTrue(late_new.ignored_out_of_order)
        self.assertEqual(late_new.order.ord_status, OrdStatus.PARTIALLY_FILLED)
        self.assertEqual(late_new.order.cum_qty, Decimal("300"))

        # 3. Submit cancel -> order becomes PENDING_CANCEL
        self.oms.register_cancel_request(
            OrderCancelInput(
                cl_ord_id="CXL-OOO-1",
                orig_cl_ord_id="ORD-OOO-1",
                symbol="AZN.L",
                side=Side.BUY,
                order_qty=Decimal("1000"),
            )
        )
        self.assertEqual(self.store.get_order_by_cl_ord_id("ORD-OOO-1").ord_status, OrdStatus.PENDING_CANCEL)

        # 4. Another partial fill arrives while PENDING_CANCEL (300 + 200 = 500)
        self.oms.apply_execution_report(
            self._exec_msg(
                "ORD-OOO-1", "EX-PF-2", ExecType.TRADE, OrdStatus.PARTIALLY_FILLED,
                last_qty="200", last_px="112.60", cum_qty="500", leaves_qty="500", avg_px="112.48"
            )
        )
        st = self.store.get_order_by_cl_ord_id("ORD-OOO-1")
        self.assertEqual(st.ord_status, OrdStatus.PENDING_CANCEL)
        self.assertEqual(st.cum_qty, Decimal("500"))
        self.assertEqual(st.avg_px, Decimal("112.480000"))

        # 5. Cancel reject arrives -> restores active state to PARTIALLY_FILLED (not NEW!)
        cr = FixMessage()
        cr.set(Tag.MSG_TYPE, MsgType.ORDER_CANCEL_REJECT)
        cr.set(Tag.ORDER_ID, "V-1001")
        cr.set(Tag.CL_ORD_ID, "CXL-OOO-1")
        cr.set(Tag.ORIG_CL_ORD_ID, "ORD-OOO-1")
        cr.set(Tag.ORD_STATUS, OrdStatus.PARTIALLY_FILLED)
        cr.set(Tag.CXL_REJ_RESPONSE_TO, CxlRejResponseTo.ORDER_CANCEL_REQUEST)
        cr.set(Tag.CXL_REJ_REASON, str(int(CxlRejReason.BROKER_OPTION)))
        cr.set(Tag.TEXT, "Cancel rejected in auction")
        cxl_res = self.oms.apply_cancel_reject(cr)
        self.assertEqual(cxl_res.order.ord_status, OrdStatus.PARTIALLY_FILLED)
        self.assertEqual(cxl_res.order.leaves_qty, Decimal("500"))

        # 6. Final fill completes order -> FILLED; late Canceled must be ignored
        self.oms.apply_execution_report(
            self._exec_msg(
                "ORD-OOO-1", "EX-FILL-3", ExecType.TRADE, OrdStatus.FILLED,
                last_qty="500", last_px="112.50", cum_qty="1000", leaves_qty="0", avg_px="112.49"
            )
        )
        late_cxl = self.oms.apply_execution_report(
            self._exec_msg(
                "CXL-OOO-1", "EX-CXL-LATE", ExecType.CANCELED, OrdStatus.CANCELED,
                orig_cl_ord_id="ORD-OOO-1", cum_qty="1000", leaves_qty="0", avg_px="112.49"
            )
        )
        self.assertTrue(late_cxl.ignored_out_of_order)
        final_order = self.store.get_order_by_cl_ord_id("ORD-OOO-1")
        self.assertEqual(final_order.ord_status, OrdStatus.FILLED)
        self.assertEqual(final_order.avg_px, Decimal("112.490000"))

    def test_pre_trade_controls_enforce_stale_data_limits_and_dedupe(self) -> None:
        valid_req = NewOrderRequest(
            cl_ord_id="ORD-CTRL-1",
            symbol="AZN.L",
            side=Side.BUY,
            ord_type=OrdType.LIMIT,
            order_qty=Decimal("100"),
            price=Decimal("112.50"),
            currency="GBP",
        )
        self.assertTrue(self.controls.evaluate_new_order(valid_req, now_utc=self.now_utc).approved)

        # Stale market data check (> 300s old)
        stale_decision = self.controls.evaluate_new_order(
            valid_req, now_utc=self.now_utc + timedelta(seconds=600)
        )
        self.assertFalse(stale_decision.approved)
        self.assertEqual(stale_decision.code, "STALE_MARKET_DATA")

        # Price collar breach
        collar_req = NewOrderRequest(
            cl_ord_id="ORD-CTRL-2",
            symbol="AZN.L",
            side=Side.BUY,
            ord_type=OrdType.LIMIT,
            order_qty=Decimal("100"),
            price=Decimal("140.00"),
            currency="GBP",
        )
        self.assertEqual(
            self.controls.evaluate_new_order(collar_req, now_utc=self.now_utc).code,
            "PRICE_COLLAR_BREACH",
        )

        # Notional breach
        big_req = NewOrderRequest(
            cl_ord_id="ORD-CTRL-3",
            symbol="AZN.L",
            side=Side.BUY,
            ord_type=OrdType.LIMIT,
            order_qty=Decimal("60000"),
            price=Decimal("112.50"),
            currency="GBP",
        )
        self.assertEqual(
            self.controls.evaluate_new_order(big_req, now_utc=self.now_utc).code,
            "MAX_NOTIONAL_EXCEEDED",
        )

        # Duplicate ClOrdID blocked before dispatch
        self.oms.register_new_order(valid_req)
        dup_decision = self.controls.evaluate_new_order(valid_req, now_utc=self.now_utc)
        self.assertFalse(dup_decision.approved)
        self.assertEqual(dup_decision.code, "DUPLICATE_CL_ORD_ID")


if __name__ == "__main__":
    unittest.main()
