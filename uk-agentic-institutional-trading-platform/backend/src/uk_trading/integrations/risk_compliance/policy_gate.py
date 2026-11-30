"""Project 27 adapter: deterministic pre-trade policy gate and limit reservations.

Sibling: ``fca-algorithmic-trading-control-engine`` (package ``fca_control_engine``).

The adapter is a stateless translation layer. Durable state (reservations,
kill-switch flag, message counters) lives in the flagship database; on every
call the flagship supplies the current totals and the adapter rebuilds an
in-memory sibling risk store from them, so the *sibling's* control code decides
every outcome:

* ``ControlStateMachine.evaluate_operational_gate``   kill switch / degraded gate
* ``controls.evaluate_stateless_checks``               approval, economics, restricted
                                                       list, quote freshness, size,
                                                       notional and price collar
* ``SQLiteRiskStore.atomic_check_and_reserve``         message rate and gross exposure
                                                       caps with atomic reservation
* ``governance.parse_policy_dict``                     policy validation and checksum

Units: the sibling works in GBP major units (``quantity * limit_price`` rounded
to the penny). Flagship prices quoted in GBX are converted with
``uk_trading.domain.money.to_major`` before they reach the sibling; every
``*_gbp`` amount in this module is pounds, never pence.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Mapping, Optional, Sequence, Union

from fca_control_engine.adapters.sqlite_risk_store import SQLiteRiskStore
from fca_control_engine.domain import controls as sibling_controls
from fca_control_engine.domain.governance import GovernanceError, load_policy, parse_policy_dict
from fca_control_engine.domain.models import (
    CheckResult,
    EngineMode,
    HaltRecord,
    MarketQuote,
    OrderIntent,
    PolicyVersion,
    ReservationStatus,
    RestartAuthorisation,
    StrategyRecord,
    StrategyStatus,
    parse_utc,
)
from fca_control_engine.domain.models import Side as SiblingSide
from fca_control_engine.domain.state_machine import ControlStateMachine
from fca_control_engine.ports.interfaces import RiskStoreUnavailableError

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    StoreUnavailable,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import (
    AdapterEvidence,
    AssetClass,
    DataQuality,
    Instrument,
    Order,
    OrderLeg,
    OrderType,
    Provenance,
    Quote,
    RuleFinding,
    Side,
)
from uk_trading.domain.money import major_currency, to_decimal, to_major
from uk_trading.integrations.base import IntegrationAdapter

OrderLike = Union[OrderLeg, Order]

REASON_NOT_EVALUATED = "NOT_EVALUATED"
REASON_INSTRUMENT_CAP = "INSTRUMENT_GROSS_CAP_EXCEEDED"
REASON_INSTRUMENT_LIMITS_MISSING = "INSTRUMENT_LIMITS_MISSING"

RULE_GATE = "FCA-REL-02/operational_state_gate"
RULE_COLLAR = "FCA-PTC-02/price_collar"
RULE_QUANTITY = "FCA-PTC-01/max_order_quantity"
RULE_NOTIONAL = "FCA-PTC-01/max_order_notional"
RULE_RATE = "FCA-PTC-04/message_rate_limit"
RULE_EXPOSURE = "FCA-PTC-05/aggregate_exposure_cap"
RULE_INSTRUMENT_EXPOSURE = "FCA-PTC-05/instrument_gross_exposure_cap"

# Every reason code this adapter can emit (sibling codes verbatim unless noted).
REASON_CODES: tuple[str, ...] = (
    "OK",
    # FCA-REL-02 / FCA-REL-01 operational gate
    "GLOBAL_KILL_SWITCH_ACTIVE",
    "STRATEGY_KILL_SWITCH_ACTIVE",
    "ENGINE_DEGRADED_FAIL_CLOSED",
    # FCA-GOV-01 strategy approval
    "STRATEGY_UNREGISTERED",
    "STRATEGY_NOT_APPROVED",
    "STRATEGY_MISSING_POLICY_LIMITS",
    # FCA-PTC-01 order economics, size and notional
    "CURRENCY_MISMATCH",
    "INVALID_QUANTITY",
    "INVALID_LIMIT_PRICE",
    "ORDER_SIZE_LIMIT_EXCEEDED",
    "ORDER_NOTIONAL_LIMIT_EXCEEDED",
    # FCA-PTC-03 restricted / permitted universe
    "INSTRUMENT_RESTRICTED",
    "INSTRUMENT_NOT_PERMITTED_FOR_STRATEGY",
    # FCA-REL-01 reference market data
    "MARKET_DATA_MISSING",
    "QUOTE_CURRENCY_MISMATCH",
    "QUOTE_INVALID_PRICES",
    "QUOTE_FUTURE_TIMESTAMP",
    "STALE_MARKET_DATA",
    # FCA-PTC-02 price collar
    "PRICE_COLLAR_BREACHED",
    # FCA-PTC-04 message rate
    "STRATEGY_MESSAGE_RATE_EXCEEDED",
    "GLOBAL_MESSAGE_RATE_EXCEEDED",
    # FCA-PTC-05 gross exposure
    "STRATEGY_GROSS_CAP_EXCEEDED",
    "GLOBAL_GROSS_CAP_EXCEEDED",
    "STRATEGY_LIMITS_MISSING",
    # FCA-AUD-01 idempotency (limit book only)
    "DUPLICATE_IDEMPOTENCY_KEY",
    # adapter-level codes
    REASON_INSTRUMENT_CAP,  # sibling STRATEGY_GROSS_CAP_EXCEEDED evaluated at instrument scope
    REASON_INSTRUMENT_LIMITS_MISSING,  # sibling STRATEGY_LIMITS_MISSING evaluated at instrument scope
    REASON_NOT_EVALUATED,  # the sibling skipped the stage because a prerequisite control failed
)

_REQUIRED_LIMIT_KEYS = (
    "effective_utc",
    "max_order_quantity",
    "max_order_notional_gbp",
    "max_gross_notional_gbp",
    "global_max_gross_notional_gbp",
    "allowed_instruments",
    "max_quote_age_seconds",
    "max_messages_per_window",
    "global_max_messages_per_window",
    "rate_limit_window_seconds",
    "strategy",
    "change_approval",
)
_OPTIONAL_LIMIT_KEYS = (
    "policy_name",
    "base_currency",
    "rounding_mode",
    "price_collar_bps",
    "price_collar_pct",
    "restricted_instruments",
    "instrument_max_gross_notional_gbp",
)
_STRATEGY_KEYS = (
    "strategy_id",
    "strategy_version",
    "name",
    "owner",
    "status",
    "approved_by",
    "approved_utc",
    "change_id",
    "test_evidence_ref",
)
_EXPOSURE_KEYS = (
    "book_gross_notional_gbp",
    "firm_gross_notional_gbp",
    "instrument_gross_notional_gbp",
    "book_messages_in_window",
    "firm_messages_in_window",
)
_KILL_SWITCH_KEYS = (
    "global_halt",
    "book_halt",
    "degraded",
    "reason",
    "incident_ticket",
    "actor",
    "activated_at",
)

_OTHER_BOOKS = "__OTHER_BOOKS__"
_SEED_CAP_GBP = Decimal("999999999999.99")
_SEED_MESSAGE_CAP = 2_000_000_000
_MAX_SEEDED_MESSAGES = 10_000
_PENNY = Decimal("0.01")

ATOMICITY_STATEMENT = (
    "Sibling guarantee: SQLiteRiskStore.atomic_check_and_reserve runs inside one process-level RLock and one "
    "SQLite BEGIN IMMEDIATE transaction that (1) counts and records the message attempt, (2) sums the active "
    "reservations (status RESERVED, COMMITTED or AMBIGUOUS_PENDING_RECONCILIATION) for the strategy and for all "
    "strategies in integer pence, (3) rejects when used_pence + notional_pence > cap_pence (strict '>', so "
    "reaching the cap exactly is allowed; strategy cap is tested before the global cap) and (4) inserts the "
    "RESERVED row; idempotency_key is UNIQUE. notional = quantize(quantity * limit_price_gbp, 0.01, policy "
    "rounding mode). The guarantee covers one sibling SQLite store only. This adapter rebuilds an in-memory "
    "store from flagship totals for each call, so cross-request atomicity must come from the flagship's own "
    "conditional UPDATE (reserved + :notional <= cap) using the same integer-pence comparison."
)

KILL_SWITCH_OUTSTANDING_ORDERS = (
    "The sibling kill switch only gates new submissions: it does not cancel, amend or pull orders that are "
    "already working, and it leaves existing reservations untouched. Cancelling outstanding orders is a "
    "flagship responsibility. Restart needs dual control (distinct authorised requester and approver), an "
    "incident ticket, a reason, confirmed reconciliation and zero AMBIGUOUS_PENDING_RECONCILIATION reservations."
)


def _decimal_gbp(value: Any, field: str, *, allow_zero: bool = True) -> Decimal:
    amount = to_decimal(value, field=field)
    if amount < 0 or (amount == 0 and not allow_zero):
        raise ValidationFailure(f"{field}: must be {'non-negative' if allow_zero else 'positive'}")
    if amount != amount.quantize(_PENNY):
        raise ValidationFailure(f"{field}: GBP amounts must have at most two decimal places")
    return amount.quantize(_PENNY)


def _utc_text(value: Any, field: str) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValidationFailure(f"{field}: naive datetime is not accepted")
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, str) and value.strip():
        try:
            parse_utc(value, field)
        except ValueError as exc:
            raise ValidationFailure(f"{field}: {exc}") from exc
        return value.strip()
    raise ValidationFailure(f"{field}: an ISO-8601 UTC timestamp is required")


def _require_aware(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValidationFailure(f"{field}: a timezone-aware datetime is required")
    return value.astimezone(timezone.utc)


class _Policy:
    """Flagship limits translated into the sibling's policy and registry objects."""

    def __init__(self, limits: Optional[Mapping[str, Any]]) -> None:
        if not limits:
            raise StoreUnavailable("policy limits config is missing; the policy gate fails closed")
        if not isinstance(limits, Mapping):
            raise ValidationFailure("limits must be a mapping")
        unknown = sorted(set(limits) - set(_REQUIRED_LIMIT_KEYS) - set(_OPTIONAL_LIMIT_KEYS))
        if unknown:
            raise ValidationFailure(
                "limits contain keys the sibling controls cannot enforce (refusing to ignore a limit)",
                details={"unknown_keys": unknown},
            )
        missing = [key for key in _REQUIRED_LIMIT_KEYS if limits.get(key) in (None, "", [], {})]
        if missing:
            raise StoreUnavailable(
                "policy limits config is incomplete; the policy gate fails closed",
                details={"missing_keys": missing},
            )
        if ("price_collar_bps" in limits) == ("price_collar_pct" in limits):
            raise StoreUnavailable(
                "policy limits must define exactly one of price_collar_bps or price_collar_pct",
            )
        if "price_collar_bps" in limits:
            collar_bps = to_decimal(limits["price_collar_bps"], field="price_collar_bps")
        else:
            collar_bps = to_decimal(limits["price_collar_pct"], field="price_collar_pct") * Decimal("100")

        base_currency = str(limits.get("base_currency", "GBP")).upper()
        if base_currency != "GBP":
            raise CapabilityUnsupported(
                "the sibling control engine expresses every limit in GBP",
                details={"base_currency": base_currency},
            )

        strategy_raw = limits["strategy"]
        if not isinstance(strategy_raw, Mapping):
            raise ValidationFailure("limits.strategy must be a mapping")
        unknown_strategy = sorted(set(strategy_raw) - set(_STRATEGY_KEYS))
        if unknown_strategy:
            raise ValidationFailure("limits.strategy has unknown keys", details={"unknown_keys": unknown_strategy})
        strategy_id = str(strategy_raw.get("strategy_id") or "").strip()
        if not strategy_id or strategy_id == _OTHER_BOOKS:
            raise StoreUnavailable("limits.strategy.strategy_id is required")
        self.strategy_id = strategy_id
        self.strategy_record = self._strategy_record(strategy_raw)

        allowed = [str(item) for item in limits["allowed_instruments"]]
        restricted = [str(item) for item in limits.get("restricted_instruments", [])]
        instrument_caps_raw = limits.get("instrument_max_gross_notional_gbp")
        self.instrument_caps: Optional[dict[str, Decimal]] = None
        if instrument_caps_raw is not None:
            if not isinstance(instrument_caps_raw, Mapping):
                raise ValidationFailure("instrument_max_gross_notional_gbp must map instrument_id -> GBP cap")
            self.instrument_caps = {
                str(key): _decimal_gbp(value, f"instrument_max_gross_notional_gbp[{key}]", allow_zero=False)
                for key, value in instrument_caps_raw.items()
            }

        approval = limits["change_approval"]
        if not isinstance(approval, Mapping):
            raise ValidationFailure("limits.change_approval must be a mapping")

        self.policy_name = str(limits.get("policy_name", "flagship-pretrade-policy"))
        self.document: dict[str, Any] = {
            "policy_version": self.policy_name,
            "effective_utc": _utc_text(limits["effective_utc"], "effective_utc"),
            "base_currency": base_currency,
            "rounding_mode": str(limits.get("rounding_mode", "ROUND_HALF_EVEN")),
            "max_quote_age_seconds": self._int(limits["max_quote_age_seconds"], "max_quote_age_seconds"),
            "global_max_gross_notional_gbp": str(
                _decimal_gbp(limits["global_max_gross_notional_gbp"], "global_max_gross_notional_gbp")
            ),
            "global_max_messages_per_window": self._int(
                limits["global_max_messages_per_window"], "global_max_messages_per_window"
            ),
            "rate_limit_window_seconds": self._int(limits["rate_limit_window_seconds"], "rate_limit_window_seconds"),
            "default_price_collar_bps": str(collar_bps),
            "restricted_instruments": sorted(restricted),
            "strategy_limits": {
                strategy_id: {
                    "max_order_quantity": str(to_decimal(limits["max_order_quantity"], field="max_order_quantity")),
                    "max_order_notional_gbp": str(
                        _decimal_gbp(limits["max_order_notional_gbp"], "max_order_notional_gbp")
                    ),
                    "max_gross_notional_gbp": str(
                        _decimal_gbp(limits["max_gross_notional_gbp"], "max_gross_notional_gbp")
                    ),
                    "price_collar_bps": str(collar_bps),
                    "max_messages_per_window": self._int(
                        limits["max_messages_per_window"], "max_messages_per_window"
                    ),
                    "allowed_instruments": sorted(allowed),
                }
            },
            "change_approval": {
                str(key): (_utc_text(value, "change_approval.approved_utc") if key == "approved_utc" else str(value))
                for key, value in approval.items()
            },
            # Not interpreted by the sibling parser, but covered by its checksum so that
            # any change to these flagship inputs yields a new policy version.
            "flagship_instrument_gross_caps_gbp": (
                None
                if self.instrument_caps is None
                else {key: str(value) for key, value in sorted(self.instrument_caps.items())}
            ),
            "flagship_strategy_registration": {
                key: (str(strategy_raw[key]) if strategy_raw.get(key) is not None else None) for key in _STRATEGY_KEYS
            },
        }
        try:
            self.policy: PolicyVersion = parse_policy_dict(self.document)
        except (GovernanceError, KeyError, ValueError) as exc:
            raise StoreUnavailable(
                f"policy limits were rejected by sibling governance: {exc}",
                details={"policy_name": self.policy_name},
            ) from exc
        self.version = f"sha256:{self.policy.checksum_sha256}"

    @staticmethod
    def _int(value: Any, field: str) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationFailure(f"{field}: an integer is required")
        return value

    @staticmethod
    def _strategy_record(raw: Mapping[str, Any]) -> Optional[StrategyRecord]:
        """Build the sibling registry record; an incomplete registration is 'unregistered'."""
        required = ("strategy_version", "name", "owner", "status", "change_id", "test_evidence_ref")
        if any(not str(raw.get(key) or "").strip() for key in required):
            return None
        try:
            status = StrategyStatus(str(raw["status"]).upper())
        except ValueError as exc:
            raise ValidationFailure(f"limits.strategy.status: {exc}") from exc
        approved_by = str(raw["approved_by"]).strip() if raw.get("approved_by") else None
        approved_utc = (
            parse_utc(_utc_text(raw["approved_utc"], "strategy.approved_utc"), "strategy.approved_utc")
            if raw.get("approved_utc")
            else None
        )
        if status == StrategyStatus.APPROVED and (not approved_by or approved_utc is None):
            # Same rule as the sibling StrategyRegistry constructor.
            raise StoreUnavailable("approved strategy registration is missing approver metadata")
        return StrategyRecord(
            strategy_id=str(raw["strategy_id"]).strip(),
            strategy_version=str(raw["strategy_version"]),
            name=str(raw["name"]),
            owner=str(raw["owner"]),
            status=status,
            approved_by=approved_by,
            approved_utc=approved_utc,
            change_id=str(raw["change_id"]),
            test_evidence_ref=str(raw["test_evidence_ref"]),
        )

    def seed_policy(self, strategy_ids: Sequence[str]) -> PolicyVersion:
        """Same policy with caps lifted, used only to load existing flagship totals."""
        template = next(iter(self.policy.strategy_limits.values()))
        lifted = replace(
            template,
            max_gross_notional_gbp=_SEED_CAP_GBP,
            max_order_notional_gbp=_SEED_CAP_GBP,
            max_messages_per_window=_SEED_MESSAGE_CAP,
        )
        return replace(
            self.policy,
            global_max_gross_notional_gbp=_SEED_CAP_GBP,
            global_max_messages_per_window=_SEED_MESSAGE_CAP,
            strategy_limits={sid: lifted for sid in strategy_ids},
        )

    def instrument_scope_policy(self, instrument_id: str) -> PolicyVersion:
        """Sibling policy whose 'strategy' scope is one instrument (per-instrument gross cap)."""
        template = self.policy.strategy_limits[self.strategy_id]
        scoped: dict[str, Any] = {}
        global_cap = _SEED_CAP_GBP
        if self.instrument_caps is not None and instrument_id in self.instrument_caps:
            cap = self.instrument_caps[instrument_id]
            scoped[instrument_id] = replace(
                template, max_gross_notional_gbp=cap, max_messages_per_window=_SEED_MESSAGE_CAP
            )
        return replace(
            self.policy,
            global_max_gross_notional_gbp=global_cap,
            global_max_messages_per_window=_SEED_MESSAGE_CAP,
            strategy_limits=scoped,
        )


class _Exposure:
    def __init__(self, exposure: Optional[Mapping[str, Any]], *, needs_instrument: bool) -> None:
        if exposure is None:
            raise StoreUnavailable("exposure/reservation totals are unavailable; the policy gate fails closed")
        if not isinstance(exposure, Mapping):
            raise ValidationFailure("exposure must be a mapping")
        unknown = sorted(set(exposure) - set(_EXPOSURE_KEYS))
        if unknown:
            raise ValidationFailure("exposure has unknown keys", details={"unknown_keys": unknown})
        for key in ("book_gross_notional_gbp", "firm_gross_notional_gbp"):
            if exposure.get(key) is None:
                raise StoreUnavailable(f"exposure.{key} is unavailable; the policy gate fails closed")
        self.book = _decimal_gbp(exposure["book_gross_notional_gbp"], "exposure.book_gross_notional_gbp")
        self.firm = _decimal_gbp(exposure["firm_gross_notional_gbp"], "exposure.firm_gross_notional_gbp")
        if self.firm < self.book:
            raise ValidationFailure("exposure.firm_gross_notional_gbp cannot be below the book total")
        self.instrument: Optional[Decimal] = None
        if needs_instrument:
            if exposure.get("instrument_gross_notional_gbp") is None:
                raise StoreUnavailable(
                    "exposure.instrument_gross_notional_gbp is required when instrument caps are configured",
                )
            self.instrument = _decimal_gbp(
                exposure["instrument_gross_notional_gbp"], "exposure.instrument_gross_notional_gbp"
            )
        self.book_messages = self._count(exposure.get("book_messages_in_window", 0), "book_messages_in_window")
        self.firm_messages = self._count(exposure.get("firm_messages_in_window", 0), "firm_messages_in_window")
        if self.firm_messages < self.book_messages:
            self.firm_messages = self.book_messages

    @staticmethod
    def _count(value: Any, field: str) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValidationFailure(f"exposure.{field}: a non-negative integer is required")
        if value > _MAX_SEEDED_MESSAGES:
            raise ValidationFailure(f"exposure.{field}: at most {_MAX_SEEDED_MESSAGES} messages can be replayed")
        return value


def _finding(check: CheckResult, *, rule_id: Optional[str] = None) -> RuleFinding:
    details = check.details or {}
    observed: Optional[str] = None
    limit: Optional[str] = None
    name = check.check_name
    if name == "operational_state_gate":
        observed = str(details.get("engine_mode", "HALTED" if not check.passed else "RUNNING"))
        limit = "RUNNING"
    elif name == "strategy_approval":
        observed = str(details["status"]) if "status" in details else ("APPROVED" if check.passed else None)
        limit = "APPROVED"
    elif name == "order_economics":
        observed = f"{details['notional_gbp']} GBP" if "notional_gbp" in details else None
    elif name == "restricted_instrument":
        observed = str(details["instrument"]) if "instrument" in details else None
    elif name == "market_data_freshness":
        if "age_seconds" in details:
            observed = f"{details['age_seconds']} s"
        if "max_quote_age_seconds" in details:
            limit = f"{details['max_quote_age_seconds']} s"
    elif name == "max_order_quantity":
        observed, limit = str(details.get("quantity")), str(details.get("limit"))
    elif name == "max_order_notional":
        observed, limit = f"{details.get('notional_gbp')} GBP", f"{details.get('limit_gbp')} GBP"
    elif name == "price_collar":
        observed, limit = f"{details.get('deviation_bps')} bps", f"{details.get('collar_bps')} bps"
    elif name == "message_rate_limit":
        if "strategy_limit" in details:
            observed, limit = str(details.get("strategy_window_count")), str(details.get("strategy_limit"))
        elif "global_limit" in details:
            observed, limit = str(details.get("global_window_count")), str(details.get("global_limit"))
        else:
            observed = (
                f"book={details.get('strategy_window_count')} firm={details.get('global_window_count')}"
            )
    elif name in ("strategy_gross_exposure_cap", "global_gross_exposure_cap"):
        observed, limit = f"{details.get('projected_gbp')} GBP", f"{details.get('cap_gbp')} GBP"
    elif name == "aggregate_exposure_cap" and "projected_strategy_gbp" in details:
        observed = (
            f"book={details.get('projected_strategy_gbp')} GBP firm={details.get('projected_global_gbp')} GBP"
        )
        limit = f"book={details.get('strategy_cap_gbp')} GBP firm={details.get('global_cap_gbp')} GBP"
    return RuleFinding(
        rule_id=rule_id or f"{check.control_id}/{check.check_name}",
        passed=bool(check.passed),
        reason_code=str(check.code),
        message=str(check.message),
        observed=observed,
        limit=limit,
    )


def _not_evaluated(rule_id: str, why: str) -> RuleFinding:
    return RuleFinding(
        rule_id=rule_id,
        passed=False,
        reason_code=REASON_NOT_EVALUATED,
        message=f"Not evaluated by the sibling control engine: {why}. Treated as a failure (fail closed).",
    )


class SiblingLimitBook:
    """In-memory sibling risk stores seeded from flagship totals.

    Two sibling ``SQLiteRiskStore`` instances are used: one at book scope
    (sibling "strategy" plus the global cap) and, when per-instrument caps are
    configured, one whose "strategy" scope is the instrument. Reservation ids
    are derived from the idempotency key so replays are byte-identical (the
    sibling's own ids are random and are not exposed).
    """

    def __init__(self, policy: _Policy, exposure: _Exposure, instrument_id: str, now: datetime) -> None:
        self._policy = policy
        self._instrument_id = instrument_id
        self._now = now
        self._book_store = SQLiteRiskStore(":memory:")
        self._instrument_store: Optional[SQLiteRiskStore] = (
            SQLiteRiskStore(":memory:") if policy.instrument_caps is not None else None
        )
        self._reservations: dict[str, dict[str, Any]] = {}
        seed_time = now - timedelta(days=366)
        seed_policy = policy.seed_policy([policy.strategy_id, _OTHER_BOOKS])
        self._seed(self._book_store, seed_policy, policy.strategy_id, exposure.book, "book", seed_time)
        self._seed(self._book_store, seed_policy, _OTHER_BOOKS, exposure.firm - exposure.book, "firm", seed_time)
        for _ in range(exposure.book_messages):
            self._book_store.record_message_attempt(policy.strategy_id, "seed", seed_policy, now)
        for _ in range(exposure.firm_messages - exposure.book_messages):
            self._book_store.record_message_attempt(_OTHER_BOOKS, "seed", seed_policy, now)
        if self._instrument_store is not None and exposure.instrument is not None:
            instrument_seed = policy.seed_policy([instrument_id])
            self._seed(
                self._instrument_store, instrument_seed, instrument_id, exposure.instrument, "instrument", seed_time
            )

    def _seed(
        self,
        store: SQLiteRiskStore,
        seed_policy: PolicyVersion,
        scope: str,
        amount_gbp: Decimal,
        tag: str,
        seed_time: datetime,
    ) -> None:
        if amount_gbp <= 0:
            return
        intent = OrderIntent(
            intent_id=f"__seed__{tag}",
            idempotency_key=f"__seed__{tag}",
            correlation_id="seed",
            strategy_id=scope,
            instrument=self._instrument_id,
            side=SiblingSide.BUY,
            quantity=Decimal("1"),
            limit_price=amount_gbp,
            currency="GBP",
            timestamp_utc=seed_time,
        )
        ok, _, reservation = store.atomic_check_and_reserve(intent, amount_gbp, seed_policy, seed_time)
        if not ok or reservation is None:
            raise IntegrationFailure("sibling risk store refused to load existing flagship exposure")

    # -- evaluation ---------------------------------------------------------

    def check_and_reserve(
        self, intent: OrderIntent, notional_gbp: Decimal, idempotency_key: str
    ) -> tuple[bool, list[RuleFinding], Optional[str]]:
        """Run the sibling atomic check at book scope, then at instrument scope."""
        scoped_intent = replace(intent, idempotency_key=idempotency_key)
        try:
            ok, checks, reservation = self._book_store.atomic_check_and_reserve(
                scoped_intent, notional_gbp, self._policy.policy, self._now
            )
        except RiskStoreUnavailableError as exc:
            raise StoreUnavailable(f"sibling risk store unavailable: {exc}") from exc
        findings = [_finding(check) for check in checks]
        emitted = {finding.rule_id for finding in findings}
        if not ok and not any(rule.startswith("FCA-PTC-05/") or rule.startswith("FCA-AUD-01/") for rule in emitted):
            findings.append(_not_evaluated(RULE_EXPOSURE, "the message-rate control failed first"))
        book_reservation_id = reservation.reservation_id if reservation is not None else None

        instrument_reservation_id: Optional[str] = None
        if self._instrument_store is not None:
            if not ok:
                findings.append(_not_evaluated(RULE_INSTRUMENT_EXPOSURE, "the book-level reservation was refused"))
            else:
                instrument_intent = replace(scoped_intent, strategy_id=self._instrument_id)
                inst_ok, inst_checks, inst_reservation = self._instrument_store.atomic_check_and_reserve(
                    instrument_intent,
                    notional_gbp,
                    self._policy.instrument_scope_policy(self._instrument_id),
                    self._now,
                )
                findings.append(self._instrument_finding(inst_checks))
                if not inst_ok or inst_reservation is None:
                    ok = False
                    if book_reservation_id is not None:
                        self._book_store.finalize_reservation(
                            book_reservation_id,
                            ReservationStatus.RELEASED,
                            self._now,
                            committed_notional_gbp=Decimal("0.00"),
                            notes="released: instrument cap refused the reservation",
                        )
                        book_reservation_id = None
                else:
                    instrument_reservation_id = inst_reservation.reservation_id

        if not ok or book_reservation_id is None:
            return False, findings, None
        reservation_id = "rsv-" + canonical_hash(
            {
                "idempotency_key": idempotency_key,
                "policy_version": self._policy.version,
                "strategy_id": self._policy.strategy_id,
                "instrument_id": self._instrument_id,
                "notional_gbp": notional_gbp,
            }
        )[:24]
        self._reservations[reservation_id] = {
            "book": book_reservation_id,
            "instrument": instrument_reservation_id,
            "notional_gbp": notional_gbp,
            "idempotency_key": idempotency_key,
            "status": ReservationStatus.RESERVED.value,
        }
        return True, findings, reservation_id

    def _instrument_finding(self, checks: Sequence[CheckResult]) -> RuleFinding:
        exposure_checks = [c for c in checks if c.control_id == "FCA-PTC-05"]
        if not exposure_checks:
            return _not_evaluated(RULE_INSTRUMENT_EXPOSURE, "the sibling returned no exposure result")
        check = exposure_checks[-1]
        details = check.details or {}
        if check.passed:
            return RuleFinding(
                rule_id=RULE_INSTRUMENT_EXPOSURE,
                passed=True,
                reason_code="OK",
                message=f"Instrument {self._instrument_id} gross exposure within its cap.",
                observed=f"{details.get('projected_strategy_gbp')} GBP",
                limit=f"{details.get('strategy_cap_gbp')} GBP",
            )
        if check.code == "STRATEGY_LIMITS_MISSING":
            return RuleFinding(
                rule_id=RULE_INSTRUMENT_EXPOSURE,
                passed=False,
                reason_code=REASON_INSTRUMENT_LIMITS_MISSING,
                message=f"No gross notional cap is configured for instrument {self._instrument_id}; failing closed.",
            )
        return RuleFinding(
            rule_id=RULE_INSTRUMENT_EXPOSURE,
            passed=False,
            reason_code=REASON_INSTRUMENT_CAP,
            message=(
                f"Projected instrument exposure {details.get('projected_gbp')} GBP exceeds cap "
                f"{details.get('cap_gbp')} GBP for {self._instrument_id}."
            ),
            observed=f"{details.get('projected_gbp')} GBP",
            limit=f"{details.get('cap_gbp')} GBP",
        )

    def load_reservation(self, reservation_id: str, notional_gbp: Decimal, idempotency_key: str) -> None:
        """Re-enter an existing flagship reservation as its own sibling row (caps lifted)."""
        seed_time = self._now - timedelta(days=366)
        intent = OrderIntent(
            intent_id=f"reload-{idempotency_key}",
            idempotency_key=f"reload-{idempotency_key}",
            correlation_id="flagship-reload",
            strategy_id=self._policy.strategy_id,
            instrument=self._instrument_id,
            side=SiblingSide.BUY,
            quantity=Decimal("1"),
            limit_price=notional_gbp,
            currency="GBP",
            timestamp_utc=seed_time,
        )
        ok, checks, book_reservation = self._book_store.atomic_check_and_reserve(
            intent, notional_gbp, self._policy.seed_policy([self._policy.strategy_id, _OTHER_BOOKS]), seed_time
        )
        if not ok or book_reservation is None:
            raise IntegrationFailure(
                "sibling risk store refused to reload the reservation",
                details={"codes": [check.code for check in checks]},
            )
        instrument_reservation_id: Optional[str] = None
        if self._instrument_store is not None:
            inst_ok, _, inst_reservation = self._instrument_store.atomic_check_and_reserve(
                replace(intent, strategy_id=self._instrument_id),
                notional_gbp,
                self._policy.seed_policy([self._instrument_id]),
                seed_time,
            )
            if not inst_ok or inst_reservation is None:
                raise IntegrationFailure("sibling risk store refused to reload the instrument reservation")
            instrument_reservation_id = inst_reservation.reservation_id
        self._reservations[reservation_id] = {
            "book": book_reservation.reservation_id,
            "instrument": instrument_reservation_id,
            "notional_gbp": notional_gbp,
            "idempotency_key": idempotency_key,
            "status": ReservationStatus.RESERVED.value,
        }

    # -- lifecycle ----------------------------------------------------------

    def _finalize(self, reservation_id: str, status: ReservationStatus, notional_gbp: Decimal, note: str) -> dict[str, Any]:
        entry = self._reservations.get(reservation_id)
        if entry is None:
            raise ValidationFailure("unknown reservation id for this limit book", details={"id": reservation_id})
        if entry["status"] != ReservationStatus.RESERVED.value:
            raise ValidationFailure(
                "reservation is already finalised", details={"id": reservation_id, "status": entry["status"]}
            )
        self._book_store.finalize_reservation(
            entry["book"], status, self._now, committed_notional_gbp=notional_gbp, notes=note
        )
        if self._instrument_store is not None and entry["instrument"] is not None:
            self._instrument_store.finalize_reservation(
                entry["instrument"], status, self._now, committed_notional_gbp=notional_gbp, notes=note
            )
        entry["status"] = status.value
        return {
            "reservation_id": reservation_id,
            "status": status.value,
            "reserved_notional_gbp": entry["notional_gbp"],
            "held_notional_gbp": notional_gbp,
            "freed_notional_gbp": entry["notional_gbp"] - notional_gbp,
            "totals": self.totals(),
        }

    def release(self, reservation_id: str) -> dict[str, Any]:
        """Sibling ``finalize_reservation(RELEASED, 0)``: the whole reservation stops counting."""
        return self._finalize(reservation_id, ReservationStatus.RELEASED, Decimal("0.00"), "released by flagship")

    def commit(self, reservation_id: str, filled_notional_gbp: Decimal) -> dict[str, Any]:
        """Sibling ``finalize_reservation(COMMITTED, filled)``: the unfilled remainder is freed."""
        filled = _decimal_gbp(filled_notional_gbp, "filled_notional_gbp")
        entry = self._reservations.get(reservation_id)
        if entry is not None and filled > entry["notional_gbp"]:
            raise ValidationFailure("committed notional exceeds the reserved notional")
        return self._finalize(reservation_id, ReservationStatus.COMMITTED, filled, "committed by flagship")

    def totals(self) -> dict[str, Any]:
        summary = self._book_store.get_exposure_summary()
        strategies = summary.get("strategies", {})
        book = Decimal(strategies.get(self._policy.strategy_id, {}).get("gross_notional_gbp", "0.00"))
        out: dict[str, Any] = {
            "book_gross_notional_gbp": book,
            "firm_gross_notional_gbp": Decimal(summary["global_gross_notional_gbp"]),
        }
        if self._instrument_store is not None:
            inst_summary = self._instrument_store.get_exposure_summary()
            out["instrument_gross_notional_gbp"] = Decimal(
                inst_summary.get("strategies", {}).get(self._instrument_id, {}).get("gross_notional_gbp", "0.00")
            )
        return out

    def close(self) -> None:
        self._book_store.close()
        if self._instrument_store is not None:
            self._instrument_store.close()


class PolicyGateAdapter(IntegrationAdapter):
    project_number = 27
    project_dir = "fca-algorithmic-trading-control-engine"
    capability = "PolicyGateAdapter"
    responsibility = "Deterministic pre-trade policy and reservations"
    required_proof = "price collar, atomic limit reservation and kill switch (deterministic pre-trade policy)"
    operations = [
        "evaluate",
        "reserve",
        "release",
        "open_limit_book",
        "policy_version",
        "describe_policy",
        "reservation_semantics",
        "kill_switch_semantics",
    ]
    limitations = [
        "limit orders only: the sibling controls need a limit price, MARKET orders raise CapabilityUnsupported",
        "GBP only: non-GBP settlement currencies fail with CURRENCY_MISMATCH (the sibling has no FX)",
        "gross notional caps only (book, firm and optional per-instrument); share/position limits are not modelled",
        "unit multiplier only; instruments with multiplier != 1 are rejected",
        "per-instrument caps reuse the sibling's exposure-cap check at instrument scope in a second in-memory store",
        "sibling atomicity covers one SQLite store; cross-request atomicity is the flagship's conditional update",
        "the sibling kill switch blocks new submissions only; it does not cancel working orders",
    ]

    # -- translation --------------------------------------------------------

    @staticmethod
    def _validate_order(order: OrderLike, instrument: Instrument) -> None:
        if not isinstance(order, (OrderLeg, Order)):
            raise ValidationFailure("order must be an OrderLeg or Order")
        if not isinstance(instrument, Instrument):
            raise StoreUnavailable("instrument reference data is unavailable; the policy gate fails closed")
        if order.instrument_id != instrument.instrument_id:
            raise ValidationFailure(
                "order and instrument refer to different instruments",
                details={"order": order.instrument_id, "instrument": instrument.instrument_id},
            )
        if order.order_type != OrderType.LIMIT or order.limit_price is None:
            raise CapabilityUnsupported(
                "the sibling pre-trade controls require a limit price; MARKET orders cannot be collar-checked",
                details={"order_type": order.order_type.value},
            )
        if instrument.multiplier != 1:
            raise CapabilityUnsupported(
                "the sibling computes notional as quantity * limit price (unit multiplier only)",
                details={"multiplier": str(instrument.multiplier)},
            )
        if order.quote_unit != instrument.quote_unit or order.settlement_currency != instrument.settlement_currency:
            raise ValidationFailure("order units do not match the instrument's quote unit / settlement currency")

    @staticmethod
    def _order_id(order: OrderLike) -> str:
        return order.order_id if isinstance(order, Order) else order.leg_id

    def _intent(
        self,
        order: OrderLike,
        policy: _Policy,
        now: datetime,
        correlation_id: str,
        risk_reducing: bool,
    ) -> OrderIntent:
        assert order.limit_price is not None
        order_id = self._order_id(order)
        return OrderIntent(
            intent_id=order_id,
            idempotency_key=order_id,
            correlation_id=correlation_id or (order.correlation_id if isinstance(order, Order) else order_id),
            strategy_id=policy.strategy_id,
            instrument=order.instrument_id,
            side=SiblingSide(order.side.value),
            quantity=order.quantity,
            # GBX -> GBP: the sibling's notional and limits are in pounds.
            limit_price=to_major(order.limit_price, order.quote_unit),
            currency=order.settlement_currency,
            timestamp_utc=now,
            risk_reducing=risk_reducing,
        )

    @staticmethod
    def _market_quote(order: OrderLike, quote: Optional[Quote]) -> tuple[Optional[MarketQuote], Optional[str]]:
        if quote is None:
            return None, "no quote supplied"
        if quote.instrument_id != order.instrument_id:
            raise ValidationFailure(
                "quote is for a different instrument",
                details={"quote": quote.instrument_id, "order": order.instrument_id},
            )
        if quote.quote_unit != order.quote_unit:
            raise ValidationFailure(
                "quote unit does not match the order's quote unit",
                details={"quote": quote.quote_unit, "order": order.quote_unit},
            )
        if quote.quality in (DataQuality.MISSING, DataQuality.STALE):
            return None, f"quote.quality={quote.quality.value}"
        if quote.bid is None or quote.ask is None:
            return None, "quote has no two-sided bid/ask"
        bid = to_major(quote.bid, quote.quote_unit)
        ask = to_major(quote.ask, quote.quote_unit)
        return (
            MarketQuote(
                instrument=quote.instrument_id,
                currency=major_currency(quote.quote_unit),
                bid=bid,
                ask=ask,
                mid=(bid + ask) / Decimal("2"),
                timestamp_utc=quote.source_time,
                source=quote.source_id,
            ),
            None,
        )

    @staticmethod
    def _state_machine(
        kill_switch: Union[None, bool, Mapping[str, Any]], strategy_id: str, now: datetime
    ) -> ControlStateMachine:
        if kill_switch is None:
            raise StoreUnavailable("kill-switch state is unavailable; the policy gate fails closed")
        if isinstance(kill_switch, bool):
            state: Mapping[str, Any] = {"global_halt": kill_switch}
        elif isinstance(kill_switch, Mapping):
            state = kill_switch
        else:
            raise ValidationFailure("kill_switch must be a bool or a mapping")
        unknown = sorted(set(state) - set(_KILL_SWITCH_KEYS))
        if unknown:
            raise ValidationFailure("kill_switch has unknown keys", details={"unknown_keys": unknown})
        if not isinstance(state.get("global_halt"), bool):
            raise StoreUnavailable("kill_switch.global_halt must be an explicit boolean; failing closed")
        for key in ("book_halt", "degraded"):
            if not isinstance(state.get(key, False), bool):
                raise ValidationFailure(f"kill_switch.{key} must be a boolean")
        activated = state.get("activated_at") or now
        if not isinstance(activated, datetime) or activated.tzinfo is None:
            raise ValidationFailure("kill_switch.activated_at must be a timezone-aware datetime")
        reason = str(state.get("reason") or "kill switch active")
        ticket = str(state.get("incident_ticket") or "N/A")
        actor = str(state.get("actor") or "flagship")

        def record(scope: str) -> HaltRecord:
            return HaltRecord(
                scope=scope,
                actor=actor,
                reason=reason,
                incident_ticket=ticket,
                correlation_id="flagship-kill-switch",
                halted_utc=activated,
            )

        if state["global_halt"]:
            mode = EngineMode.GLOBAL_HALTED
        elif state.get("degraded", False):
            mode = EngineMode.DEGRADED_FAIL_CLOSED
        else:
            mode = EngineMode.RUNNING
        machine = ControlStateMachine()
        machine.restore_state(
            mode,
            record("GLOBAL") if state["global_halt"] else None,
            {strategy_id: record(strategy_id)} if state.get("book_halt", False) else {},
            reason if state.get("degraded", False) else None,
        )
        return machine

    # -- operations ---------------------------------------------------------

    def policy_version(self, limits: Mapping[str, Any]) -> str:
        """``sha256:<hex>``: the sibling's canonical checksum of the translated limits config."""
        return _Policy(limits).version

    def describe_policy(self, limits: Mapping[str, Any]) -> dict[str, Any]:
        policy = _Policy(limits)
        return {
            "policy_version": policy.version,
            "policy_name": policy.policy_name,
            "strategy_id": policy.strategy_id,
            "sibling_checksum_sha256": policy.policy.checksum_sha256,
            "sibling_policy_document": policy.document,
            "change_id": policy.policy.change_approval.change_id,
        }

    def evaluate(
        self,
        order: OrderLike,
        instrument: Instrument,
        quote: Optional[Quote],
        *,
        limits: Mapping[str, Any],
        exposure: Mapping[str, Any],
        kill_switch: Union[None, bool, Mapping[str, Any]],
        now: datetime,
        correlation_id: str = "",
        risk_reducing: bool = False,
    ) -> list[RuleFinding]:
        """Evaluate one order leg against every sibling pre-trade control (dry run, no state kept).

        Returns one ``RuleFinding`` per sibling control result, in the sibling's
        order, plus an explicit failing ``NOT_EVALUATED`` finding for any stage
        the sibling could not run. The order is acceptable only if every
        finding has ``passed=True``.
        """
        now = _require_aware(now, "now")
        self._validate_order(order, instrument)
        policy = _Policy(limits)
        totals = _Exposure(exposure, needs_instrument=policy.instrument_caps is not None)
        machine = self._state_machine(kill_switch, policy.strategy_id, now)
        intent = self._intent(order, policy, now, correlation_id, risk_reducing)
        market_quote, quote_note = self._market_quote(order, quote)

        findings: list[RuleFinding] = []
        gate = machine.evaluate_operational_gate(policy.strategy_id, risk_reducing=risk_reducing)
        findings.append(_finding(gate))

        try:
            checks, notional = sibling_controls.evaluate_stateless_checks(
                intent=intent,
                strategy_record=policy.strategy_record,
                quote=market_quote,
                policy=policy.policy,
                now_utc=now,
            )
        except (ValueError, ArithmeticError) as exc:
            raise IntegrationFailure(f"sibling pre-trade controls raised: {exc}") from exc
        names = set()
        for check in checks:
            finding = _finding(check)
            if check.check_name == "market_data_freshness" and quote_note and not check.passed:
                finding = finding.model_copy(update={"observed": quote_note})
            findings.append(finding)
            names.add(check.check_name)
        if "max_order_quantity" not in names:
            why = "order economics are invalid or the strategy has no limits"
            findings.append(_not_evaluated(RULE_QUANTITY, why))
            findings.append(_not_evaluated(RULE_NOTIONAL, why))
        if "price_collar" not in names:
            findings.append(
                _not_evaluated(RULE_COLLAR, "no fresh reference quote, or the size/notional stage did not run")
            )

        if notional is None or policy.strategy_id not in policy.policy.strategy_limits:
            why = "the order notional could not be computed"
            findings.append(_not_evaluated(RULE_RATE, why))
            findings.append(_not_evaluated(RULE_EXPOSURE, why))
            if policy.instrument_caps is not None:
                findings.append(_not_evaluated(RULE_INSTRUMENT_EXPOSURE, why))
            return findings

        book = SiblingLimitBook(policy, totals, order.instrument_id, now)
        try:
            _, store_findings, _ = book.check_and_reserve(intent, notional, intent.idempotency_key)
        finally:
            book.close()
        findings.extend(store_findings)
        return findings

    def open_limit_book(
        self,
        instrument: Instrument,
        *,
        limits: Mapping[str, Any],
        exposure: Mapping[str, Any],
        now: datetime,
    ) -> SiblingLimitBook:
        """In-memory sibling limit book loaded with the flagship's current totals."""
        if not isinstance(instrument, Instrument):
            raise StoreUnavailable("instrument reference data is unavailable; the policy gate fails closed")
        policy = _Policy(limits)
        totals = _Exposure(exposure, needs_instrument=policy.instrument_caps is not None)
        return SiblingLimitBook(policy, totals, instrument.instrument_id, _require_aware(now, "now"))

    def reserve(
        self,
        order: OrderLike,
        instrument: Instrument,
        *,
        limits: Mapping[str, Any],
        exposure: Mapping[str, Any],
        now: datetime,
        idempotency_key: Optional[str] = None,
        correlation_id: str = "",
    ) -> dict[str, Any]:
        """Sibling atomic check-and-reserve against the supplied totals.

        ``reserved`` is the sibling's verdict for message rate and gross
        exposure caps only (use ``evaluate`` for the full control set). The
        flagship persists the reservation with its own conditional update;
        ``totals_before``/``totals_after`` are the amounts that update must
        move between.
        """
        now = _require_aware(now, "now")
        self._validate_order(order, instrument)
        policy = _Policy(limits)
        totals = _Exposure(exposure, needs_instrument=policy.instrument_caps is not None)
        intent = self._intent(order, policy, now, correlation_id, False)
        if intent.quantity <= 0 or intent.limit_price <= 0:
            raise ValidationFailure("quantity and limit price must be positive to reserve exposure")
        notional = sibling_controls.compute_order_notional(intent, policy.policy)
        key = idempotency_key or intent.idempotency_key
        book = SiblingLimitBook(policy, totals, order.instrument_id, now)
        try:
            before = book.totals()
            reserved, findings, reservation_id = book.check_and_reserve(intent, notional, key)
            after = book.totals()
        finally:
            book.close()
        return {
            "reserved": reserved,
            "reservation_id": reservation_id,
            "idempotency_key": key,
            "status": ReservationStatus.RESERVED.value if reserved else "REFUSED",
            "order_id": self._order_id(order),
            "instrument_id": order.instrument_id,
            "strategy_id": policy.strategy_id,
            "notional_gbp": notional,
            "policy_version": policy.version,
            "findings": findings,
            "reason_codes": [f.reason_code for f in findings if not f.passed],
            "totals_before": before,
            "totals_after": after,
            "caps": {
                "book_max_gross_notional_gbp": policy.policy.strategy_limits[policy.strategy_id].max_gross_notional_gbp,
                "firm_max_gross_notional_gbp": policy.policy.global_max_gross_notional_gbp,
                "instrument_max_gross_notional_gbp": (
                    None if policy.instrument_caps is None else policy.instrument_caps.get(order.instrument_id)
                ),
            },
            "atomicity": ATOMICITY_STATEMENT,
        }

    def release(
        self,
        reservation: Mapping[str, Any],
        instrument: Instrument,
        *,
        limits: Mapping[str, Any],
        exposure: Mapping[str, Any],
        now: datetime,
        filled_notional_gbp: Optional[Decimal] = None,
    ) -> dict[str, Any]:
        """Release (or commit the filled part of) a reservation previously returned by ``reserve``.

        ``exposure`` is the flagship's current totals *including* the
        reservation. With ``filled_notional_gbp`` the sibling's COMMITTED path
        is used and only the unfilled remainder is freed; without it the whole
        reservation is RELEASED.
        """
        now = _require_aware(now, "now")
        if not isinstance(reservation, Mapping) or not reservation.get("reserved"):
            raise ValidationFailure("release needs a successful reservation result from reserve()")
        if not isinstance(instrument, Instrument) or reservation.get("instrument_id") != instrument.instrument_id:
            raise ValidationFailure("reservation and instrument refer to different instruments")
        notional = _decimal_gbp(reservation.get("notional_gbp"), "reservation.notional_gbp", allow_zero=False)
        policy = _Policy(limits)
        totals = _Exposure(exposure, needs_instrument=policy.instrument_caps is not None)
        if totals.book < notional or (totals.instrument is not None and totals.instrument < notional):
            raise ValidationFailure("supplied totals do not include the reservation being released")
        # Rebuild the book without the reservation, then re-enter it through the sibling
        # under lifted caps so the sibling's own finalize logic performs the release.
        totals.book -= notional
        totals.firm -= notional
        if totals.instrument is not None:
            totals.instrument -= notional
        reservation_id = str(reservation.get("reservation_id"))
        book = SiblingLimitBook(policy, totals, instrument.instrument_id, now)
        try:
            book.load_reservation(reservation_id, notional, str(reservation.get("idempotency_key") or reservation_id))
            before = book.totals()
            if filled_notional_gbp is None:
                result = book.release(reservation_id)
            else:
                result = book.commit(reservation_id, filled_notional_gbp)
        finally:
            book.close()
        result["totals_before"] = before
        result["totals_after"] = result.pop("totals")
        result["policy_version"] = policy.version
        return result

    def reservation_semantics(self) -> dict[str, Any]:
        """How the sibling decides a reservation breach, demonstrated at the cap boundary."""
        limits = _reference_limits()
        instrument = _reference_instrument()
        cap = Decimal(limits["max_gross_notional_gbp"])
        now = _REFERENCE_NOW

        def attempt(existing: Decimal) -> dict[str, Any]:
            order = _reference_leg(quantity="100", limit_price="11500")  # 100 * 115.00 GBP = 11,500.00 GBP
            result = self.reserve(
                order,
                instrument,
                limits=limits,
                exposure={"book_gross_notional_gbp": existing, "firm_gross_notional_gbp": existing},
                now=now,
            )
            return {
                "existing_book_gbp": existing,
                "requested_gbp": result["notional_gbp"],
                "reserved": result["reserved"],
                "reason_codes": result["reason_codes"],
            }

        at_cap = attempt(cap - Decimal("11500.00"))
        over_cap = attempt(cap - Decimal("11499.99"))
        return {
            "formula": "breach iff used_pence + notional_pence > cap_pence (integer pence, strict '>')",
            "notional": "quantize(quantity * limit_price_gbp, 0.01, policy rounding mode); GBX prices / 100 first",
            "counted_statuses": ["RESERVED", "COMMITTED", "AMBIGUOUS_PENDING_RECONCILIATION"],
            "order_of_checks": ["message_rate_limit", "strategy_gross_exposure_cap", "global_gross_exposure_cap"],
            "release": "finalize_reservation(RELEASED, 0.00): the reservation stops counting",
            "commit": "finalize_reservation(COMMITTED, filled_notional): the unfilled remainder is freed",
            "book_cap_gbp": cap,
            "exactly_at_cap": at_cap,
            "one_penny_over_cap": over_cap,
            "atomicity": ATOMICITY_STATEMENT,
        }

    def kill_switch_semantics(self) -> dict[str, Any]:
        """Kill-switch behaviour observed by driving the sibling state machine."""
        when = _REFERENCE_NOW
        book = "BOOK-A"

        def blocked(machine: ControlStateMachine, strategy: str, risk_reducing: bool) -> dict[str, Any]:
            check = machine.evaluate_operational_gate(strategy, risk_reducing=risk_reducing)
            return {"blocked": not check.passed, "reason_code": check.code}

        global_machine = ControlStateMachine()
        global_machine.trigger_global_halt("risk.ops@demo.local", "drill", "INC-DRILL", "corr-drill", when)
        book_machine = ControlStateMachine()
        book_machine.trigger_strategy_halt(book, "risk.ops@demo.local", "drill", "INC-DRILL", "corr-drill", when)
        degraded_machine = ControlStateMachine()
        degraded_machine.enter_degraded_fail_closed("risk store outage", when)

        def restart(requested_by: str, approved_by: str, reconciled: bool, ambiguous: int) -> str:
            machine = ControlStateMachine()
            machine.trigger_global_halt("risk.ops@demo.local", "drill", "INC-DRILL", "corr-drill", when)
            accepted, message = machine.validate_and_apply_restart(
                RestartAuthorisation(
                    requested_by=requested_by,
                    approved_by=approved_by,
                    incident_ticket="INC-DRILL",
                    reconciliation_confirmed=reconciled,
                    reason="drill complete",
                    correlation_id="corr-drill",
                    requested_utc=when,
                ),
                open_ambiguous_count=ambiguous,
            )
            return "ACCEPTED" if accepted else message.split(":", 1)[0]

        return {
            "global_halt": {
                "blocks_risk_increasing": blocked(global_machine, book, False),
                "blocks_risk_reducing": blocked(global_machine, book, True),
            },
            "book_halt": {
                "blocks_halted_book": blocked(book_machine, book, False),
                "blocks_halted_book_risk_reducing": blocked(book_machine, book, True),
                "blocks_other_books": blocked(book_machine, "BOOK-B", False),
            },
            "degraded_fail_closed": {
                "blocks_risk_increasing": blocked(degraded_machine, book, False),
                "blocks_risk_reducing": blocked(degraded_machine, book, True),
            },
            "restart": {
                "self_approved": restart("risk.ops@demo.local", "risk.ops@demo.local", True, 0),
                "reconciliation_not_confirmed": restart("risk.ops@demo.local", "head.risk@demo.local", False, 0),
                "unreconciled_reservations": restart("risk.ops@demo.local", "head.risk@demo.local", True, 1),
                "dual_control": restart("risk.ops@demo.local", "head.risk@demo.local", True, 0),
            },
            "outstanding_orders": KILL_SWITCH_OUTSTANDING_ORDERS,
        }

    # -- self check ---------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        fixture_policy = load_policy(self.fixture_path("configs", "policy_v1.json"))
        limits = _reference_limits()
        instrument = _reference_instrument()
        quote = _reference_quote(instrument)
        now = _REFERENCE_NOW
        idle = {"book_gross_notional_gbp": "0.00", "firm_gross_notional_gbp": "0.00"}

        def codes(findings: Sequence[RuleFinding]) -> list[str]:
            return [f.reason_code for f in findings if not f.passed]

        compliant = self.evaluate(
            _reference_leg(quantity="100", limit_price="11520"),
            instrument, quote, limits=limits, exposure=idle, kill_switch=False, now=now,
        )
        collar = self.evaluate(
            _reference_leg(quantity="100", limit_price="11800"),
            instrument, quote, limits=limits, exposure=idle, kill_switch=False, now=now,
        )
        exposure_breach = self.evaluate(
            _reference_leg(quantity="100", limit_price="11520"),
            instrument, quote, limits=limits,
            exposure={"book_gross_notional_gbp": "110000.00", "firm_gross_notional_gbp": "110000.00"},
            kill_switch=False, now=now,
        )
        halted = self.evaluate(
            _reference_leg(quantity="100", limit_price="11520"),
            instrument, quote, limits=limits, exposure=idle, kill_switch=True, now=now,
        )
        if codes(compliant) or not all(f.passed for f in compliant):
            raise IntegrationFailure("policy gate self-check: compliant order did not pass", details={"codes": codes(compliant)})
        if codes(collar) != ["PRICE_COLLAR_BREACHED"]:
            raise IntegrationFailure("policy gate self-check: collar breach not detected", details={"codes": codes(collar)})
        if "STRATEGY_GROSS_CAP_EXCEEDED" not in codes(exposure_breach):
            raise IntegrationFailure("policy gate self-check: exposure cap not enforced")
        if "GLOBAL_KILL_SWITCH_ACTIVE" not in codes(halted):
            raise IntegrationFailure("policy gate self-check: kill switch not enforced")
        semantics = self.reservation_semantics()
        if not semantics["exactly_at_cap"]["reserved"] or semantics["one_penny_over_cap"]["reserved"]:
            raise IntegrationFailure("policy gate self-check: reservation boundary mismatch")
        summary = {
            "sibling_fixture_policy": {
                "policy_version": fixture_policy.policy_version,
                "checksum_sha256": fixture_policy.checksum_sha256,
            },
            "policy_version": self.policy_version(limits),
            "compliant": {"rules": [f.rule_id for f in compliant], "passed": True},
            "collar_breach": {
                "reason_codes": codes(collar),
                "observed": next(f.observed for f in collar if f.rule_id == RULE_COLLAR),
                "limit": next(f.limit for f in collar if f.rule_id == RULE_COLLAR),
            },
            "exposure_breach": {"reason_codes": codes(exposure_breach)},
            "kill_switch": {"reason_codes": codes(halted)},
            "reservation_boundary": {
                "exactly_at_cap": semantics["exactly_at_cap"]["reserved"],
                "one_penny_over_cap": semantics["one_penny_over_cap"]["reason_codes"],
            },
        }
        return self.evidence(
            invoked=[
                "fca_control_engine.domain.governance.parse_policy_dict",
                "fca_control_engine.domain.governance.load_policy(configs/policy_v1.json)",
                "fca_control_engine.domain.state_machine.ControlStateMachine.evaluate_operational_gate",
                "fca_control_engine.domain.controls.evaluate_stateless_checks",
                "fca_control_engine.adapters.sqlite_risk_store.SQLiteRiskStore.atomic_check_and_reserve",
                "fca_control_engine.adapters.sqlite_risk_store.SQLiteRiskStore.finalize_reservation",
            ],
            summary=summary,
        )


# -- reference scenario used by self_check and the semantics demonstrations ----
# Mirrors the sibling's configs/policy_v1.json strategy UK-EQ-MM-01 and its AZN.L
# fixture quote (mid 115.00 GBP), expressed in flagship units (GBX prices).

_REFERENCE_NOW = datetime(2026, 3, 10, 9, 30, 0, tzinfo=timezone.utc)
_REFERENCE_INSTRUMENT_ID = "EQ-AZN-XLON"


def _reference_limits() -> dict[str, Any]:
    return {
        "policy_name": "flagship-reference-policy",
        "effective_utc": "2026-01-15T08:00:00Z",
        "max_order_quantity": "1000",
        "max_order_notional_gbp": "50000.00",
        "price_collar_bps": "150",
        "max_gross_notional_gbp": "120000.00",
        "global_max_gross_notional_gbp": "250000.00",
        "allowed_instruments": [_REFERENCE_INSTRUMENT_ID],
        "restricted_instruments": [],
        "max_quote_age_seconds": 5,
        "max_messages_per_window": 6,
        "global_max_messages_per_window": 25,
        "rate_limit_window_seconds": 10,
        "strategy": {
            "strategy_id": "UK-EQ-MM-01",
            "strategy_version": "1.4.2",
            "name": "UK Large-Cap Market Making Prototype",
            "owner": "equity.mm.desk@demo.local",
            "status": "APPROVED",
            "approved_by": "governance.committee@demo.local",
            "approved_utc": "2026-01-10T11:00:00Z",
            "change_id": "CHG-STRAT-014",
            "test_evidence_ref": "backtest-and-pretrade-sim-2026-01-09",
        },
        "change_approval": {
            "change_id": "CHG-2026-0001",
            "requested_by": "quant.dev@demo.local",
            "approved_by": "risk.officer@demo.local",
            "approved_utc": "2026-01-14T16:30:00Z",
            "ticket_ref": "CTRL-101",
            "test_evidence_ref": "ci-build-2026-01-14-pass",
            "summary": "Reference limits mirroring the sibling policy_v1 fixture.",
        },
    }


def _reference_instrument() -> Instrument:
    return Instrument(
        instrument_id=_REFERENCE_INSTRUMENT_ID,
        symbol="AZN",
        name="AstraZeneca PLC (synthetic)",
        asset_class=AssetClass.EQUITY,
        venue_ids={"XLON": "AZN.L"},
        quote_unit="GBX",
        settlement_currency="GBP",
        tick_size=Decimal("1"),
        lot_size=Decimal("1"),
        provenance=Provenance(source_id="policy-gate-self-check", synthetic=True),
    )


def _reference_quote(instrument: Instrument) -> Quote:
    stamp = _REFERENCE_NOW - timedelta(seconds=1)
    return Quote(
        instrument_id=instrument.instrument_id,
        bid=Decimal("11490"),
        ask=Decimal("11510"),
        last=Decimal("11500"),
        quote_unit="GBX",
        source_time=stamp,
        received_time=stamp,
        as_of=stamp,
        source_id="policy-gate-self-check",
        executable=True,
    )


def _reference_leg(*, quantity: str, limit_price: str) -> OrderLeg:
    return OrderLeg(
        leg_id="leg-self-check",
        instrument_id=_REFERENCE_INSTRUMENT_ID,
        side=Side.BUY,
        quantity=Decimal(quantity),
        order_type=OrderType.LIMIT,
        limit_price=Decimal(limit_price),
        quote_unit="GBX",
        settlement_currency="GBP",
    )
