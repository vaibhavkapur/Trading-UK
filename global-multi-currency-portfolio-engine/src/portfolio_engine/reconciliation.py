"""Daily reconciliation controls: trial balance, lot tie-out, NAV bridge, idempotency, and custody breaks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Mapping, Optional, Tuple

from portfolio_engine.engine import AttributionReport, NavSnapshot, PortfolioEngine
from portfolio_engine.money import ZERO, format_utc, normalize_currency, parse_utc_timestamp, to_decimal


@dataclass(frozen=True)
class ReconciliationCheck:
    """Single reconciliation control result."""

    check_name: str
    passed: bool
    severity: str  # INFO, ERROR
    details: str
    discrepancy: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "check_name": self.check_name,
            "passed": self.passed,
            "severity": self.severity,
            "details": self.details,
            "discrepancy": self.discrepancy,
        }


@dataclass(frozen=True)
class CustodianStatement:
    """External custodian EOD cash and position statement for tie-out checks."""

    as_of: datetime
    source: str
    revision: str
    settled_cash: Mapping[str, Decimal]
    pending_settlement_cash: Mapping[str, Decimal]
    positions: Mapping[str, Decimal]

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CustodianStatement":
        meta = data.get("metadata", {})
        as_of_raw = meta.get("as_of") or data["as_of"]
        return cls(
            as_of=parse_utc_timestamp(as_of_raw, "as_of"),
            source=str(meta.get("source", data.get("source", "CUSTODIAN_FIXTURE"))),
            revision=str(meta.get("revision", data.get("revision", "1"))),
            settled_cash={
                normalize_currency(k): to_decimal(v, f"settled_cash.{k}")
                for k, v in data.get("settled_cash", {}).items()
            },
            pending_settlement_cash={
                normalize_currency(k): to_decimal(v, f"pending_settlement_cash.{k}")
                for k, v in data.get("pending_settlement_cash", {}).items()
            },
            positions={
                str(k).strip().upper(): to_decimal(v, f"positions.{k}")
                for k, v in data.get("positions", {}).items()
            },
        )


@dataclass(frozen=True)
class DailyReconciliationReport:
    """Comprehensive EOD reconciliation bundle with overall pass/fail gate."""

    portfolio_id: str
    config_version: str
    as_of: datetime
    correlation_id: str
    passed: bool
    checks: Tuple[ReconciliationCheck, ...]
    nav_base: Decimal
    state_digest: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "portfolio_id": self.portfolio_id,
            "config_version": self.config_version,
            "as_of": format_utc(self.as_of),
            "correlation_id": self.correlation_id,
            "passed": self.passed,
            "nav_base": str(self.nav_base),
            "state_digest": self.state_digest,
            "checks": [c.to_dict() for c in self.checks],
        }


def run_daily_reconciliation(
    engine: PortfolioEngine,
    as_of: datetime,
    previous_as_of: Optional[datetime] = None,
    custodian: Optional[CustodianStatement] = None,
    correlation_id: str = "",
) -> Tuple[DailyReconciliationReport, NavSnapshot, AttributionReport]:
    """Run all accounting, valuation, replay, and optional custodian reconciliation controls."""
    cutoff = parse_utc_timestamp(as_of, "as_of")
    corr = correlation_id or f"RECON-{format_utc(cutoff)}"
    checks: List[ReconciliationCheck] = []

    proj_ledger, proj_lots, _ = engine.project_as_of(cutoff)
    snapshot = engine.value_portfolio(cutoff, correlation_id=corr)
    attribution = engine.attribute_pnl(previous_as_of, cutoff)

    # 1. Per-currency double-entry trial balance
    ccy_totals = proj_ledger.currency_totals(cutoff)
    imbalances = [
        f"{ccy}: DR={dr} CR={cr}"
        for ccy, (dr, cr) in ccy_totals.items()
        if dr != cr
    ]
    checks.append(
        ReconciliationCheck(
            check_name="double_entry_trial_balance",
            passed=len(imbalances) == 0,
            severity="INFO" if not imbalances else "ERROR",
            details=(
                f"Balanced across {len(ccy_totals)} currencies ({', '.join(sorted(ccy_totals))})"
                if not imbalances
                else f"Imbalances found: {'; '.join(imbalances)}"
            ),
            discrepancy=None if not imbalances else "; ".join(imbalances),
        )
    )

    # 2. Position lot cost basis tie-out to ledger ASSET:POSITION_COST accounts
    ledger_costs = {
        k: v for k, v in proj_ledger.position_cost_by_instrument(cutoff).items() if v != ZERO
    }
    lot_costs = proj_lots.total_cost_by_instrument()
    all_keys = sorted(set(ledger_costs.keys()) | set(lot_costs.keys()))
    cost_breaks = []
    for key in all_keys:
        l_val = ledger_costs.get(key, ZERO)
        b_val = lot_costs.get(key, ZERO)
        if l_val != b_val:
            cost_breaks.append(f"{key[0]}({key[1]}): ledger={l_val} lots={b_val}")
    checks.append(
        ReconciliationCheck(
            check_name="lot_to_ledger_cost_basis_tie_out",
            passed=len(cost_breaks) == 0,
            severity="INFO" if not cost_breaks else "ERROR",
            details=(
                f"All {len(all_keys)} open instrument cost bases tie exactly between lots and ledger"
                if not cost_breaks
                else f"Cost basis mismatch: {'; '.join(cost_breaks)}"
            ),
            discrepancy=None if not cost_breaks else "; ".join(cost_breaks),
        )
    )

    # 3. NAV change bridge: Realised + Unrealised + Income - Fees - WHT + FX + Flows == Delta NAV
    checks.append(
        ReconciliationCheck(
            check_name="nav_change_attribution_bridge",
            passed=attribution.within_tolerance,
            severity="INFO" if attribution.within_tolerance else "ERROR",
            details=(
                f"Delta NAV={attribution.nav_change_base} {engine.config.base_currency}, "
                f"Explained={attribution.explained_change_base} {engine.config.base_currency}, "
                f"Residual={attribution.residual_base} (tol={engine.config.reconciliation_tolerance_gbp})"
            ),
            discrepancy=str(attribution.residual_base),
        )
    )

    # 4. Deterministic event replay idempotency verification
    replay_engine = PortfolioEngine(
        config=engine.config,
        fx_graph=engine.fx_graph,
        price_store=engine.price_store,
        instruments=engine.instruments.values(),
    )
    replay_events = [e for e in engine.events if e.timestamp <= cutoff]
    replay_engine.apply_events(replay_events)
    # Apply the same events a second time to verify live idempotency
    replay_engine.apply_events(replay_events)
    replay_snap = replay_engine.value_portfolio(cutoff, correlation_id=f"{corr}-REPLAY")
    replay_ok = (
        replay_snap.state_digest == snapshot.state_digest
        and replay_snap.nav_base == snapshot.nav_base
    )
    checks.append(
        ReconciliationCheck(
            check_name="deterministic_idempotent_replay",
            passed=replay_ok,
            severity="INFO" if replay_ok else "ERROR",
            details=(
                f"Double-replayed {len(replay_events)} events -> identical digest {snapshot.state_digest[:16]}... "
                f"and NAV {snapshot.nav_base} {engine.config.base_currency}"
                if replay_ok
                else f"Replay diverged: orig={snapshot.nav_base} ({snapshot.state_digest[:12]}) "
                f"vs replay={replay_snap.nav_base} ({replay_snap.state_digest[:12]})"
            ),
            discrepancy=None if replay_ok else str(replay_snap.nav_base - snapshot.nav_base),
        )
    )

    # 5. Optional External Custodian Statement Tie-Out
    if custodian is not None:
        cust_breaks: List[str] = []
        internal_settled = {
            ccy: val.settled_cash_local for ccy, val in snapshot.currencies.items()
        }
        internal_pending = {
            ccy: val.pending_settlement_local for ccy, val in snapshot.currencies.items()
        }
        internal_pos = {p.instrument_id: p.quantity for p in snapshot.positions}

        for ccy in sorted(set(internal_settled) | set(custodian.settled_cash)):
            int_v = internal_settled.get(ccy, ZERO)
            ext_v = custodian.settled_cash.get(ccy, ZERO)
            if int_v != ext_v:
                cust_breaks.append(f"Settled cash {ccy}: internal={int_v} custodian={ext_v} (diff={int_v - ext_v})")

        for ccy in sorted(set(internal_pending) | set(custodian.pending_settlement_cash)):
            int_v = internal_pending.get(ccy, ZERO)
            ext_v = custodian.pending_settlement_cash.get(ccy, ZERO)
            if int_v != ext_v:
                cust_breaks.append(f"Pending cash {ccy}: internal={int_v} custodian={ext_v} (diff={int_v - ext_v})")

        for sym in sorted(set(internal_pos) | set(custodian.positions)):
            int_q = internal_pos.get(sym, ZERO)
            ext_q = custodian.positions.get(sym, ZERO)
            if int_q != ext_q:
                cust_breaks.append(f"Position {sym}: internal={int_q} custodian={ext_q} (diff={int_q - ext_q})")

        checks.append(
            ReconciliationCheck(
                check_name="external_custodian_tie_out",
                passed=len(cust_breaks) == 0,
                severity="INFO" if not cust_breaks else "ERROR",
                details=(
                    f"Matched custodian statement ({custodian.source} rev={custodian.revision}) "
                    f"for all cash currencies and {len(internal_pos)} positions"
                    if not cust_breaks
                    else f"Custodian breaks detected: {'; '.join(cust_breaks)}"
                ),
                discrepancy=None if not cust_breaks else "; ".join(cust_breaks),
            )
        )

    overall_passed = all(c.passed for c in checks)
    report = DailyReconciliationReport(
        portfolio_id=engine.config.portfolio_id,
        config_version=engine.config.config_version,
        as_of=cutoff,
        correlation_id=corr,
        passed=overall_passed,
        checks=tuple(checks),
        nav_base=snapshot.nav_base,
        state_digest=snapshot.state_digest,
    )
    return report, snapshot, attribution
