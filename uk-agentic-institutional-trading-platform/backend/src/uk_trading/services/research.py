"""Bounded, allowlisted quantitative research and analytics runs.

A run kind maps to exactly one sibling adapter operation with validated,
bounded parameters. Results are immutable documents keyed by the run's own
fingerprint, so re-running the same inputs yields the same record. Long runs
go through a small worker pool with job ids; nothing here can place an order.
"""

from __future__ import annotations

import json
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Type

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from uk_trading.domain.errors import Conflict, NotFound, PlatformError, ValidationFailure
from uk_trading.domain.hashing import canonical_hash, canonical_json, to_canonical, utc_iso
from uk_trading.persistence.db import execute, fetch_all, fetch_one
from uk_trading.persistence.store import append_audit, put_document
from uk_trading.services.security import RESEARCH_RUN, Principal

if TYPE_CHECKING:
    from uk_trading.platform import Platform

MAX_WORKERS = 2
MAX_QUEUED = 8


class Params(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class NoParams(Params):
    pass


class Ftse100Params(Params):
    strategy: str = Field(default="momentum_trend", max_length=40)
    config_name: str = Field(default="default_uk_base", max_length=40)
    evaluation: str = Field(default="chronological_split", max_length=40)


class PairsParams(Params):
    config_name: str = Field(default="default", max_length=40)
    multiple_testing_method: Optional[str] = Field(default=None, max_length=40)


class FxParams(Params):
    strategy: str = Field(default="hybrid_regime", max_length=40)
    cost_regime: str = Field(default="retail_base", max_length=40)


class ArbitrageParams(Params):
    latencies_us: List[int] = Field(default_factory=lambda: [0, 50, 150, 350, 750, 1500, 3000, 5000], max_length=12)
    fee_multipliers: List[str] = Field(default_factory=lambda: ["0", "1", "2"], max_length=4)


class ScanParams(Params):
    quotes_feed: str = Field(default="primary", max_length=20)
    limit: Optional[int] = Field(default=None, ge=1, le=50)


class GiltParams(Params):
    shocks_bp: List[float] = Field(default_factory=lambda: [-25.0, 25.0], max_length=6)


class OptionParams(Params):
    spot: float = Field(default=8245.5, gt=0)
    volatility: float = Field(default=0.16, gt=0, le=5)
    risk_free_rate: float = Field(default=0.04, ge=-0.05, le=0.25)
    dividend_yield: float = Field(default=0.035, ge=0, le=0.25)


class MetalParams(Params):
    lots: int = Field(default=4, ge=-200, le=200)
    entry_price: str = Field(default="9402.00", max_length=20)
    prompt_date: date = date(2026, 9, 15)
    valuation_date: date = date(2026, 6, 15)


def _strategy_summary(run: Any) -> Dict[str, Any]:
    body = run.model_dump(mode="json")
    return body


class ResearchJobService:
    def __init__(self, platform: "Platform") -> None:
        self.platform = platform
        self._executor = ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="research")
        self._futures: Dict[str, Future] = {}
        self._cancel: set = set()
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        registry = platform.registry
        self.kinds: Dict[str, Dict[str, Any]] = {
            "ftse100_backtest": {
                "params": Ftse100Params, "project": 16, "capability": "EquityBacktestAdapter",
                "description": "Point-in-time FTSE 100 equity backtest, net of UK costs, with held-out evaluation",
                "run": lambda a: _strategy_summary(registry.by_capability("EquityBacktestAdapter").run_backtest(
                    strategy=a.strategy, config_name=a.config_name, evaluation=a.evaluation)),
            },
            "ftse100_point_in_time_check": {
                "params": NoParams, "project": 16, "capability": "EquityBacktestAdapter",
                "description": "Proof that data dated after a cut-off cannot change earlier signals or results",
                "run": lambda a: registry.by_capability("EquityBacktestAdapter").point_in_time_check(),
            },
            "ftse250_pairs": {
                "params": PairsParams, "project": 17, "capability": "PairsResearchAdapter",
                "description": "FTSE 250 pairs: training-only selection, borrow costs, held-out test",
                "run": lambda a: _strategy_summary(registry.by_capability("PairsResearchAdapter").run_pairs_research(
                    config_name=a.config_name, multiple_testing_method=a.multiple_testing_method)),
            },
            "ftse250_training_only_check": {
                "params": NoParams, "project": 17, "capability": "PairsResearchAdapter",
                "description": "Proof that test-period data cannot change the selected pairs",
                "run": lambda a: registry.by_capability("PairsResearchAdapter").training_only_selection_check(),
            },
            "gbp_fx_strategy": {
                "params": FxParams, "project": 21, "capability": "FXResearchAdapter",
                "description": "GBP FX strategy replay with spread, slippage and financing costs",
                "run": lambda a: _strategy_summary(registry.by_capability("FXResearchAdapter").run_strategy(
                    a.strategy, cost_regime=a.cost_regime)),
            },
            "eu_arbitrage_sensitivity": {
                "params": ArbitrageParams, "project": 19, "capability": "ArbitrageSimulatorAdapter",
                "description": "Cross-venue latency and fee sensitivity (simulation output, not executable profit)",
                "run": lambda a: registry.by_capability("ArbitrageSimulatorAdapter").sensitivity_report(
                    latencies_us=list(a.latencies_us), fee_multipliers=list(a.fee_multipliers)),
            },
            "equity_scan": {
                "params": ScanParams, "project": 18, "capability": "EquityScannerAdapter",
                "description": "UK equity screen with dated fundamentals and explicit stale-quote exclusion",
                "run": lambda a: registry.by_capability("EquityScannerAdapter").scan(
                    quotes_feed=a.quotes_feed, limit=a.limit),
            },
            "gilt_analytics": {
                "params": GiltParams, "project": 20, "capability": "GiltAnalyticsAdapter",
                "description": "Gilt ladder dirty value, DV01 and parallel curve shocks",
                "run": self._gilt_analytics,
            },
            "option_analytics": {
                "params": OptionParams, "project": 22, "capability": "OptionsAnalyticsAdapter",
                "description": "European option model price, Greeks, parity and implied-vol round trip",
                "run": self._option_analytics,
            },
            "metals_carry": {
                "params": MetalParams, "project": 23, "capability": "MetalsSimulationAdapter",
                "description": "Synthetic copper forward mark, carry and margin",
                "run": self._metals_carry,
            },
        }

    # -- composite analytics -------------------------------------------------------

    def gilt_positions(self, portfolio_id: str = "PF-DEMO-001") -> List[Dict[str, Any]]:
        overlay = self.platform.portfolio_fixture(portfolio_id).get("gilt_ladder_overlay", [])
        rows = []
        for item in overlay:
            instrument = self.platform.market.instrument(item["instrument_id"])
            quote = self.platform.market.quote(instrument.instrument_id)
            rows.append({"position_id": instrument.instrument_id, "instrument": instrument,
                         "nominal": Decimal(str(item["nominal"])), "clean_price": quote.mid})
        return rows

    def _gilt_analytics(self, args: GiltParams) -> Dict[str, Any]:
        adapter = self.platform.registry.by_capability("GiltAnalyticsAdapter")
        positions = self.gilt_positions()
        return {
            "portfolio": adapter.portfolio_analytics(positions),
            "curve_shocks": [adapter.curve_shock(bp, positions) for bp in args.shocks_bp],
            "source_note": "gilt-ladder overlay: analysed here, not posted to the ledger or included in ledger NAV",
        }

    def _option_analytics(self, args: OptionParams) -> Dict[str, Any]:
        adapter = self.platform.registry.by_capability("OptionsAnalyticsAdapter")
        instrument = self.platform.market.instrument("OPT.UKX-DEC26-P8000")
        valuation = self.platform.settings.scenario_clock
        common = dict(strike=Decimal("8000"), valuation_time=valuation, spot_or_forward=args.spot,
                      risk_free_rate=args.risk_free_rate, dividend_yield=args.dividend_yield)
        price = adapter.price_option(option_type="PUT", volatility=args.volatility, instrument=instrument, **common)
        quote = self.platform.market.quote(instrument.instrument_id)
        implied: Dict[str, Any]
        try:
            implied = adapter.implied_vol(market_price=float(quote.mid or 0), option_type="PUT",
                                          instrument=instrument, **common)
        except PlatformError as exc:
            implied = {"error": exc.to_dict()}
        from datetime import datetime as _dt
        from datetime import timezone as _tz

        expiry = _dt(2026, 12, 18, 10, 15, tzinfo=_tz.utc)
        parity = adapter.parity_check(expiry=expiry, volatility=args.volatility, **common)
        return {"instrument_id": instrument.instrument_id, "model_price": price, "implied_vol_from_fixture_quote": implied,
                "parity": parity, "fixture_quote_mid": str(quote.mid),
                "source_note": "model prices are not tradable quotes; the option is an analytics-only overlay"}

    def _metals_carry(self, args: MetalParams) -> Dict[str, Any]:
        adapter = self.platform.registry.by_capability("MetalsSimulationAdapter")
        instrument = self.platform.market.instrument("MTL.CU-3M")
        as_of = datetime(args.valuation_date.year, args.valuation_date.month, args.valuation_date.day, 16, 30,
                         tzinfo=self.platform.settings.scenario_clock.tzinfo)
        return {
            "contract": adapter.contract_spec(instrument=instrument),
            "forward": adapter.value_forward(instrument=instrument, lots=args.lots, prompt_date=args.prompt_date,
                                             entry_price=Decimal(args.entry_price),
                                             valuation_date=args.valuation_date, as_of=as_of, carry_days=1),
            "source_note": "valued on the sibling simulator's own calendar and curve (fixture dates), "
                           "not the flagship scenario clock",
        }

    # -- synchronous runs ---------------------------------------------------------------

    def describe(self) -> List[Dict[str, Any]]:
        return [
            {"kind": kind, "project": spec["project"], "capability": spec["capability"],
             "description": spec["description"], "parameters": spec["params"].model_json_schema()}
            for kind, spec in sorted(self.kinds.items())
        ]

    def validate(self, kind: str, params: Optional[Dict[str, Any]]) -> Params:
        if kind not in self.kinds:
            raise ValidationFailure(f"unknown research kind {kind!r}", details={"allowed": sorted(self.kinds)})
        model: Type[Params] = self.kinds[kind]["params"]
        try:
            return model.model_validate(dict(params or {}))
        except ValidationError as exc:
            raise ValidationFailure(f"invalid parameters for {kind}",
                                    details={"errors": exc.errors(include_url=False, include_input=False)}) from exc

    def run_sync(self, kind: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Run (or reuse) one allowlisted research kind. Deterministic, so results are cached per process."""
        args = self.validate(kind, params)
        key = canonical_hash({"kind": kind, "params": args.model_dump(mode="json")})
        with self._lock:
            cached = self._cache.get(key)
        if cached is not None:
            return cached
        runner: Callable[[Any], Any] = self.kinds[kind]["run"]
        result = json.loads(canonical_json(to_canonical(runner(args))))
        record = {
            "run_id": f"run-{kind}-{key[:16]}",
            "kind": kind,
            "project": self.kinds[kind]["project"],
            "capability": self.kinds[kind]["capability"],
            "parameters": args.model_dump(mode="json"),
            "result": result,
            "result_hash": canonical_hash(result),
        }
        with self._lock:
            self._cache[key] = record
        return record

    def persist(self, conn: Any, record: Dict[str, Any], *, account_id: Optional[str], correlation_id: str) -> None:
        if fetch_one(conn, "SELECT 1 AS x FROM documents WHERE kind = 'research_run' AND doc_id = :d",
                     {"d": record["run_id"]}):
            return
        put_document(conn, self.platform.runtime, kind="research_run", doc_id=record["run_id"], body=record,
                     account_id=account_id, correlation_id=correlation_id)

    # -- job API -----------------------------------------------------------------------

    def _set_status(self, job_id: str, status: str, body: Dict[str, Any]) -> None:
        with self.platform.db.transaction() as conn:
            execute(conn, "UPDATE research_jobs SET status = :s, updated_at = :t, body = :b WHERE job_id = :j",
                    {"s": status, "t": utc_iso(self.platform.runtime.now(conn)), "b": canonical_json(body),
                     "j": job_id})

    def submit(self, principal: Principal, kind: str, params: Optional[Dict[str, Any]] = None,
               *, wait: bool = False) -> Dict[str, Any]:
        principal.require(RESEARCH_RUN)
        args = self.validate(kind, params)
        with self._lock:
            active = sum(1 for f in self._futures.values() if not f.done())
        if active >= MAX_WORKERS + MAX_QUEUED:
            raise Conflict("research queue is full; try again later", details={"reason_code": "QUEUE_FULL"})
        with self.platform.db.transaction() as conn:
            job_id = self.platform.runtime.new_id(conn, "job")
            body = {"job_id": job_id, "kind": kind, "parameters": args.model_dump(mode="json"), "status": "QUEUED",
                    "requested_by": principal.user_id, "run_id": None, "error": None}
            now = utc_iso(self.platform.runtime.now(conn))
            execute(conn, "INSERT INTO research_jobs (job_id, kind, status, requested_by, created_at, updated_at,"
                          " body) VALUES (:j, :k, 'QUEUED', :u, :t, :t, :b)",
                    {"j": job_id, "k": kind, "u": principal.user_id, "t": now, "b": canonical_json(body)})
            append_audit(conn, self.platform.runtime, actor=principal.user_id, actor_role=principal.role.value,
                         action="research.submit", object_type="research_job", object_id=job_id, outcome="QUEUED",
                         correlation_id=job_id, payload={"kind": kind, "parameters": body["parameters"]})

        def work() -> None:
            if job_id in self._cancel:
                self._set_status(job_id, "CANCELLED", dict(body, status="CANCELLED"))
                return
            self._set_status(job_id, "RUNNING", dict(body, status="RUNNING"))
            try:
                record = self.run_sync(kind, args.model_dump(mode="json"))
                with self.platform.db.transaction() as conn:
                    self.persist(conn, record, account_id=None, correlation_id=job_id)
                final = dict(body, status="CANCELLED" if job_id in self._cancel else "SUCCEEDED",
                             run_id=record["run_id"], result_hash=record["result_hash"])
            except PlatformError as exc:
                final = dict(body, status="FAILED", error=exc.to_dict())
            except Exception as exc:  # a sibling crash must surface as a failed job, not a dead worker
                final = dict(body, status="FAILED", error={"code": "INTEGRATION_ERROR",
                                                           "message": exc.__class__.__name__})
            self._set_status(job_id, final["status"], final)

        future = self._executor.submit(work)
        with self._lock:
            self._futures[job_id] = future
        if wait:
            future.result()
        return self.get_job(job_id)

    def get_job(self, job_id: str) -> Dict[str, Any]:
        with self.platform.db.transaction() as conn:
            row = fetch_one(conn, "SELECT body FROM research_jobs WHERE job_id = :j", {"j": job_id})
            if row is None:
                raise NotFound(f"research job {job_id!r} not found")
            body = json.loads(row["body"])
            if body.get("run_id"):
                doc = fetch_one(conn, "SELECT body FROM documents WHERE kind = 'research_run' AND doc_id = :d",
                                {"d": body["run_id"]})
                body["run"] = json.loads(doc["body"]) if doc else None
        return body

    def list_jobs(self) -> List[Dict[str, Any]]:
        with self.platform.db.transaction() as conn:
            rows = fetch_all(conn, "SELECT body FROM research_jobs ORDER BY created_at, job_id")
        return [json.loads(r["body"]) for r in rows]

    def cancel(self, principal: Principal, job_id: str) -> Dict[str, Any]:
        """Cancel a queued job; a running job finishes but its status becomes CANCELLED."""
        principal.require(RESEARCH_RUN)
        job = self.get_job(job_id)
        if job["status"] in ("SUCCEEDED", "FAILED", "CANCELLED"):
            raise Conflict(f"job is already {job['status']}")
        self._cancel.add(job_id)
        future = self._futures.get(job_id)
        if future is not None and future.cancel():
            self._set_status(job_id, "CANCELLED", dict(job, status="CANCELLED", run=None))
        return self.get_job(job_id)

    def wait(self, job_id: str, timeout: float = 120.0) -> Dict[str, Any]:
        future = self._futures.get(job_id)
        if future is not None:
            future.result(timeout=timeout)
        return self.get_job(job_id)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True) if hasattr(self._executor, "shutdown") else None
