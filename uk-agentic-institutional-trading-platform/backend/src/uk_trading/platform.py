"""Composition root: wires settings, storage, adapters and services together.

``Platform`` is the only place that knows how the pieces fit. Tests, the CLI
and the API all build one, so they exercise the same wiring. A new ``Platform``
over an existing database is exactly what a process restart looks like.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from uk_trading import netguard
from uk_trading.agents.provider import ModelProvider
from uk_trading.config import OFFLINE_SIMULATION, Settings, load_settings
from uk_trading.domain.errors import ModeViolation
from uk_trading.integrations.base import CapabilityRegistry
from uk_trading.persistence.db import Database, fetch_one
from uk_trading.persistence.store import OutboxDispatcher, Runtime, append_audit
from uk_trading.services.approvals import ApprovalService, ProposalRepository
from uk_trading.services.controls import KillSwitch, PolicyStore, Reservations, load_policy_file
from uk_trading.services.execution import ExecutionService
from uk_trading.services.ledger import LedgerService
from uk_trading.services.market_data import MarketDataService
from uk_trading.services.oms import OrderManagementSystem
from uk_trading.services.policy import PolicyService
from uk_trading.services.posttrade import RiskService, SurveillanceService, TCAService, register_consumers
from uk_trading.services.proposals import ProposalBuilder
from uk_trading.services.security import AuthService, Principal, execution_service_principal

SYSTEM_CORRELATION = "system-bootstrap"


class Platform:
    def __init__(
        self,
        settings: Optional[Settings] = None,
        *,
        market: Optional[MarketDataService] = None,
        provider: Optional[ModelProvider] = None,
        install_netguard: bool = True,
    ) -> None:
        self.settings = settings or load_settings()
        if self.settings.mode != OFFLINE_SIMULATION:
            raise ModeViolation("only OFFLINE_SIMULATION is supported")
        if install_netguard:
            host = netguard.database_host(self.settings.database_url)
            netguard.install(frozenset({host}) if host else frozenset())
        self.db = Database(self.settings.database_url)
        self.runtime = Runtime(self.settings)
        self.registry = CapabilityRegistry.load(self.settings)
        self.market = market or MarketDataService(self.settings)
        self.auth = AuthService(self.settings.configs / "dev-identities.yaml")
        self.provider = provider

        self.kill_switch = KillSwitch(self.runtime)
        self.policy_store = PolicyStore(self.runtime)
        self.reservations = Reservations(self.runtime)
        self.proposals = ProposalRepository(self.runtime)
        self.approvals = ApprovalService(self.settings, self.runtime, self.proposals)
        self.oms = OrderManagementSystem(self.runtime)
        self.dispatcher = OutboxDispatcher(self.db, self.runtime)

        self.ledger = LedgerService(self.runtime, self.registry.by_capability("PortfolioLedgerAdapter"))
        self.risk = RiskService(self.runtime, self.registry.by_capability("PortfolioRiskAdapter"), self.ledger)
        self.policy = PolicyService(
            self.settings, self.runtime,
            gate=self.registry.by_capability("PolicyGateAdapter"),
            gateway=self.registry.by_capability("BrokerGateway"),
            router=self.registry.by_capability("SmartRouterAdapter"),
            risk=self.registry.by_capability("PortfolioRiskAdapter"),
            ledger=self.ledger, policy_store=self.policy_store, kill_switch=self.kill_switch,
            reservations=self.reservations,
        )
        self.builder = ProposalBuilder(self.settings, self.runtime, registry=self.registry, market=self.market,
                                       proposals=self.proposals, policy=self.policy,
                                       policy_store=self.policy_store)
        self.tca = TCAService(self.runtime, self.registry.by_capability("TCAAdapter"), self.oms, self.market)
        self.surveillance = SurveillanceService(self.runtime, self.registry.by_capability("SurveillanceAdapter"),
                                                self.oms)
        self.execution = ExecutionService(
            self.settings, self.db, self.runtime, registry=self.registry, market=self.market,
            proposals=self.proposals, approvals=self.approvals, policy=self.policy,
            policy_store=self.policy_store, kill_switch=self.kill_switch, reservations=self.reservations,
            oms=self.oms, ledger=self.ledger, dispatcher=self.dispatcher,
        )
        register_consumers(self.dispatcher, runtime=self.runtime, oms=self.oms, ledger=self.ledger,
                           reservations=self.reservations, market=self.market, tca=self.tca,
                           surveillance=self.surveillance)
        # Late imports: these modules depend on the services above.
        from uk_trading.agents.roles import AgentTeam
        from uk_trading.services.research import ResearchJobService
        from uk_trading.workflows.orchestrator import WorkflowOrchestrator

        self.research = ResearchJobService(self)
        self.agents = AgentTeam(self)
        self.workflows = WorkflowOrchestrator(self)

    # -- lifecycle -------------------------------------------------------------

    def bootstrap(self, *, seed_portfolios: bool = True) -> Dict[str, Any]:
        """Migrate, initialise controls, activate the configured policy, seed portfolios. Idempotent."""
        applied = self.db.migrate()
        outcome: Dict[str, Any] = {"migrations_applied": applied, "policy_activated": None, "seeded": {}}
        with self.db.transaction() as conn:
            self.kill_switch.initialise(conn)
            has_policy = fetch_one(conn, "SELECT 1 AS x FROM policy_versions WHERE active = 1")
            if not has_policy:
                policy = load_policy_file(self.settings.policy_file)
                outcome["policy_activated"] = self.policy.activate(conn, policy, principal=None,
                                                                   correlation_id=SYSTEM_CORRELATION)
            if seed_portfolios:
                for path in sorted((self.settings.fixtures / "portfolios").glob("*.json")):
                    portfolio = json.loads(path.read_text(encoding="utf-8"))
                    posted = self.ledger.seed(conn, portfolio, self.market.instruments,
                                              correlation_id=SYSTEM_CORRELATION)
                    outcome["seeded"][portfolio["portfolio_id"]] = posted
                    if posted:
                        append_audit(conn, self.runtime, actor="system", actor_role="system",
                                     action="portfolio.seed", object_type="portfolio",
                                     object_id=portfolio["portfolio_id"], outcome="SEEDED",
                                     correlation_id=SYSTEM_CORRELATION, payload={"entries": posted})
        self.dispatcher.dispatch_pending()
        return outcome

    def close(self) -> None:
        self.research.shutdown()
        self.db.dispose()

    # -- conveniences ------------------------------------------------------------

    def principal(self, user_id: str) -> Principal:
        return self.auth.principal(user_id)

    def execution_principal(self, account_id: str) -> Principal:
        """The in-process execution identity. Never reachable through the API."""
        return execution_service_principal(frozenset({account_id}))

    def portfolios(self) -> List[Dict[str, Any]]:
        out = []
        for path in sorted((self.settings.fixtures / "portfolios").glob("*.json")):
            portfolio = json.loads(path.read_text(encoding="utf-8"))
            out.append(portfolio)
        return out

    def portfolio_fixture(self, portfolio_id: str) -> Dict[str, Any]:
        from uk_trading.domain.errors import NotFound

        for portfolio in self.portfolios():
            if portfolio["portfolio_id"] == portfolio_id:
                return portfolio
        raise NotFound(f"portfolio {portfolio_id!r} not found")

    def health(self) -> Dict[str, Any]:
        """Liveness/readiness and the operational counters called for by the runbook."""
        with self.db.transaction() as conn:
            counts = self.oms.counts(conn)
            reservations = self.reservations.summary(conn)
            kill = self.kill_switch.state(conn)
            rejected = fetch_one(conn, "SELECT COUNT(*) AS n FROM proposals WHERE status IN"
                                       " ('POLICY_REJECTED', 'HUMAN_REJECTED', 'EXPIRED')")
            discrepancies = fetch_one(conn, "SELECT COUNT(*) AS n FROM audit_events WHERE action = 'order.reconcile'"
                                            " AND outcome = 'DISCREPANCY'")
            oldest = fetch_one(conn, "SELECT MIN(created_at) AS t FROM outbox WHERE published_at IS NULL")
            try:
                policy_version: Optional[str] = self.policy.current_version(conn)
            except Exception:
                policy_version = None
            now = self.runtime.now(conn)
        quote_age = max(((now - q.as_of).total_seconds() for q in self.market.snapshot.quotes), default=0.0)
        return {
            "status": "ok" if policy_version and not kill["active"] else "degraded",
            "mode": self.settings.mode,
            "scenario_clock": now.isoformat(),
            "database": self.db.dialect,
            "schema_versions": self.db.schema_versions(),
            "policy_version": policy_version,
            "kill_switch": kill,
            "outbox_queue_depth": self.dispatcher.queue_depth(),
            "outbox_oldest_pending": oldest["t"] if oldest else None,
            "orders": counts,
            "unknown_orders": counts.get("UNKNOWN", 0),
            "reservations": reservations,
            "rejected_proposals": int(rejected["n"]) if rejected else 0,
            "reconciliation_discrepancies": int(discrepancies["n"]) if discrepancies else 0,
            "market_snapshot": {"snapshot_id": self.market.snapshot.snapshot_id,
                                "max_quote_age_seconds": quote_age},
            "egress_guard": {"installed": netguard.is_installed(),
                             "denied_attempts": len(netguard.denied_attempts())},
        }
