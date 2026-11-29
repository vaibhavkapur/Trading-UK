from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from fca_control_engine.cli import bootstrap_engine
from fca_control_engine.domain.models import (
    DecisionStatus,
    EngineMode,
    ExecutionStatus,
    OrderIntent,
    ReservationStatus,
    RestartAuthorisation,
    Side,
    parse_utc,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BASE_TS = parse_utc("2026-03-10T09:30:00Z")


def make_order(intent_id: str, strategy_id: str = "UK-EQ-MM-01", instrument: str = "AZN.L", price: str = "115.00") -> OrderIntent:
    return OrderIntent(
        intent_id=intent_id,
        idempotency_key=f"IDEMP-{intent_id}",
        correlation_id=f"CORR-{intent_id}",
        strategy_id=strategy_id,
        instrument=instrument,
        side=Side.BUY,
        quantity=Decimal("50"),
        limit_price=Decimal(price),
        currency="GBP",
        timestamp_utc=BASE_TS,
    )


class TestPhase3ReliabilityAndKillSwitch(unittest.TestCase):
    def test_stale_price_and_market_data_outage_block_risk_increasing_intents(self) -> None:
        engine, market_data, store = bootstrap_engine(PROJECT_ROOT)
        try:
            # BARC.L quote in fixture is 20s old (> max_quote_age_seconds=5)
            d_stale = engine.submit_intent(make_order("STALE-1", instrument="BARC.L", price="2.50"))
            self.assertEqual(d_stale.status, DecisionStatus.BLOCKED_FAIL_CLOSED)
            self.assertIn("STALE_MARKET_DATA", {c.code for c in d_stale.checks if not c.passed})
            self.assertEqual(engine.execution_simulator.submitted_intent_ids(), [])

            # Inject full market data outage
            market_data.set_outage(True)
            d_outage = engine.submit_intent(make_order("OUTAGE-1", instrument="AZN.L", price="115.00"))
            self.assertEqual(d_outage.status, DecisionStatus.BLOCKED_FAIL_CLOSED)
            self.assertIn("MARKET_DATA_FEED_UNAVAILABLE", {c.code for c in d_outage.checks if not c.passed})
            self.assertEqual(engine.execution_simulator.submitted_intent_ids(), [])
        finally:
            store.close()

    def test_unavailable_risk_store_fails_closed_and_requires_authorised_restart(self) -> None:
        engine, _, store = bootstrap_engine(PROJECT_ROOT)
        try:
            store.set_fault_mode(unavailable=True)
            d_fail = engine.submit_intent(make_order("STORE-DOWN-1"))
            self.assertEqual(d_fail.status, DecisionStatus.BLOCKED_FAIL_CLOSED)
            self.assertEqual(engine.state_machine.mode, EngineMode.DEGRADED_FAIL_CLOSED)
            self.assertEqual(engine.execution_simulator.submitted_intent_ids(), [])

            # Attempting restart while store is still unhealthy must fail
            ok_down, msg_down = engine.request_restart(
                RestartAuthorisation(
                    requested_by="risk.ops@demo.local",
                    approved_by="head.risk@demo.local",
                    incident_ticket="INC-STORE-01",
                    reconciliation_confirmed=True,
                    reason="Premature restart while store down",
                    correlation_id="CORR-RST-FAIL",
                    requested_utc=BASE_TS + timedelta(seconds=10),
                )
            )
            self.assertFalse(ok_down)
            self.assertIn("UNHEALTHY", msg_down)

            # Even after store recovers, engine stays DEGRADED_FAIL_CLOSED until authorised restart
            store.set_fault_mode(unavailable=False)
            d_still_blocked = engine.submit_intent(make_order("STORE-RECOV-BLOCKED"))
            self.assertEqual(d_still_blocked.status, DecisionStatus.BLOCKED_FAIL_CLOSED)

            # Authorised dual-control restart restores RUNNING
            ok_up, _ = engine.request_restart(
                RestartAuthorisation(
                    requested_by="risk.ops@demo.local",
                    approved_by="head.risk@demo.local",
                    incident_ticket="INC-STORE-01",
                    reconciliation_confirmed=True,
                    reason="Risk store restored and verified",
                    correlation_id="CORR-RST-OK",
                    requested_utc=BASE_TS + timedelta(seconds=20),
                )
            )
            self.assertTrue(ok_up)
            self.assertEqual(engine.state_machine.mode, EngineMode.RUNNING)

            d_after = engine.submit_intent(make_order("STORE-RECOV-OK"))
            self.assertEqual(d_after.status, DecisionStatus.APPROVED)
        finally:
            store.close()

    def test_strategy_and_global_kill_switch_persistence_and_restart_controls(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "kill_switch.sqlite3")
            engine, _, store = bootstrap_engine(PROJECT_ROOT, db_path=db_path)
            try:
                # 1. Halt only UK-EQ-MM-01
                engine.halt_strategy(
                    strategy_id="UK-EQ-MM-01",
                    actor="risk.ops@demo.local",
                    reason="Anomaly detected",
                    incident_ticket="INC-KS-01",
                    correlation_id="CORR-KS-01",
                    timestamp_utc=BASE_TS,
                )
                d_mm = engine.submit_intent(make_order("KS-MM-1", strategy_id="UK-EQ-MM-01"))
                self.assertEqual(d_mm.status, DecisionStatus.BLOCKED_FAIL_CLOSED)
                self.assertIn("STRATEGY_KILL_SWITCH_ACTIVE", {c.code for c in d_mm.checks if not c.passed})

                # Other approved strategy remains active
                d_vw = engine.submit_intent(
                    make_order("KS-VW-1", strategy_id="UK-EQ-VWAP-02", instrument="SHEL.L", price="26.50")
                )
                self.assertEqual(d_vw.status, DecisionStatus.APPROVED)

                # 2. Trigger global kill switch
                engine.halt_global(
                    actor="head.ops@demo.local",
                    reason="Global emergency halt",
                    incident_ticket="INC-KS-01",
                    correlation_id="CORR-KS-02",
                    timestamp_utc=BASE_TS + timedelta(seconds=1),
                )
                d_vw_blocked = engine.submit_intent(
                    make_order("KS-VW-2", strategy_id="UK-EQ-VWAP-02", instrument="SHEL.L", price="26.50")
                )
                self.assertEqual(d_vw_blocked.status, DecisionStatus.BLOCKED_FAIL_CLOSED)
                self.assertIn("GLOBAL_KILL_SWITCH_ACTIVE", {c.code for c in d_vw_blocked.checks if not c.passed})
            finally:
                store.close()

            # 3. Re-instantiate engine from persisted SQLite store -> kill switch MUST persist!
            engine2, _, store2 = bootstrap_engine(PROJECT_ROOT, db_path=db_path)
            try:
                self.assertEqual(engine2.state_machine.mode, EngineMode.GLOBAL_HALTED)
                self.assertIn("UK-EQ-MM-01", engine2.state_machine.strategy_halts)

                # Unauthorised restart attempts must all be denied
                bad_cases = [
                    # Self-approval
                    RestartAuthorisation(
                        requested_by="risk.ops@demo.local",
                        approved_by="risk.ops@demo.local",
                        incident_ticket="INC-KS-01",
                        reconciliation_confirmed=True,
                        reason="Self-approved",
                        correlation_id="CORR-BAD-1",
                        requested_utc=BASE_TS,
                    ),
                    # Unauthorised approver role
                    RestartAuthorisation(
                        requested_by="risk.ops@demo.local",
                        approved_by="intern@demo.local",
                        incident_ticket="INC-KS-01",
                        reconciliation_confirmed=True,
                        reason="Unauthorised approver",
                        correlation_id="CORR-BAD-2",
                        requested_utc=BASE_TS,
                    ),
                    # Missing reconciliation confirmation
                    RestartAuthorisation(
                        requested_by="risk.ops@demo.local",
                        approved_by="head.risk@demo.local",
                        incident_ticket="INC-KS-01",
                        reconciliation_confirmed=False,
                        reason="Skipped reconciliation",
                        correlation_id="CORR-BAD-3",
                        requested_utc=BASE_TS,
                    ),
                ]
                for bad in bad_cases:
                    accepted, _ = engine2.request_restart(bad)
                    self.assertFalse(accepted)
                self.assertEqual(engine2.state_machine.mode, EngineMode.GLOBAL_HALTED)

                # Authorised global restart succeeds
                ok_global, _ = engine2.request_restart(
                    RestartAuthorisation(
                        requested_by="risk.ops@demo.local",
                        approved_by="head.risk@demo.local",
                        incident_ticket="INC-KS-01",
                        reconciliation_confirmed=True,
                        reason="Global incident resolved",
                        correlation_id="CORR-OK-GLOBAL",
                        requested_utc=BASE_TS,
                    )
                )
                self.assertTrue(ok_global)
                self.assertEqual(engine2.state_machine.mode, EngineMode.RUNNING)

                # UK-EQ-MM-01 is still individually halted until explicitly restarted
                d_still_halted = engine2.submit_intent(make_order("KS-MM-2", strategy_id="UK-EQ-MM-01"))
                self.assertEqual(d_still_halted.status, DecisionStatus.BLOCKED_FAIL_CLOSED)

                ok_strat, _ = engine2.request_restart(
                    RestartAuthorisation(
                        requested_by="risk.ops@demo.local",
                        approved_by="head.risk@demo.local",
                        incident_ticket="INC-KS-01",
                        reconciliation_confirmed=True,
                        reason="Strategy patched and cleared",
                        correlation_id="CORR-OK-STRAT",
                        requested_utc=BASE_TS,
                        strategy_id="UK-EQ-MM-01",
                    )
                )
                self.assertTrue(ok_strat)
                d_resumed = engine2.submit_intent(make_order("KS-MM-3", strategy_id="UK-EQ-MM-01"))
                self.assertEqual(d_resumed.status, DecisionStatus.APPROVED)
            finally:
                store2.close()

    def test_restart_blocked_while_ambiguous_reservation_unreconciled(self) -> None:
        engine, _, store = bootstrap_engine(PROJECT_ROOT)
        try:
            engine.execution_simulator.set_intent_outcome("AMB-HALT", ExecutionStatus.AMBIGUOUS_TIMEOUT)
            d_amb = engine.submit_intent(make_order("AMB-HALT"))
            self.assertEqual(d_amb.status, DecisionStatus.RECONCILIATION_REQUIRED)

            engine.halt_global(
                actor="head.ops@demo.local",
                reason="Halt following ambiguous timeout",
                incident_ticket="INC-AMB-01",
                correlation_id="CORR-AMB-HALT",
                timestamp_utc=BASE_TS,
            )

            # Even with valid dual-control auth, restart is blocked while ambiguous reservation exists
            ok_blocked, msg = engine.request_restart(
                RestartAuthorisation(
                    requested_by="risk.ops@demo.local",
                    approved_by="head.risk@demo.local",
                    incident_ticket="INC-AMB-01",
                    reconciliation_confirmed=True,
                    reason="Trying restart before resolving ambiguous reservation",
                    correlation_id="CORR-AMB-RST-1",
                    requested_utc=BASE_TS,
                )
            )
            self.assertFalse(ok_blocked)
            self.assertIn("UNRECONCILED", msg)

            # Resolve ambiguous reservation, then restart succeeds
            engine.reconcile_reservation(
                reservation_id=d_amb.reservation_id,
                final_status=ReservationStatus.COMMITTED,
                actor="risk.ops@demo.local",
                notes="Confirmed filled on drop-copy",
                correlation_id="CORR-AMB-REC",
            )
            ok_now, _ = engine.request_restart(
                RestartAuthorisation(
                    requested_by="risk.ops@demo.local",
                    approved_by="head.risk@demo.local",
                    incident_ticket="INC-AMB-01",
                    reconciliation_confirmed=True,
                    reason="Reconciled open reservation",
                    correlation_id="CORR-AMB-RST-2",
                    requested_utc=BASE_TS,
                )
            )
            self.assertTrue(ok_now)
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
