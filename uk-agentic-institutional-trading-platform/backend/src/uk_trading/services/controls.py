"""Kill switch, versioned policy store and atomic limit reservations.

Fail-closed rules implemented here:

* no active policy, an unreadable policy or a simulated store outage raises
  ``StoreUnavailable`` -- callers must deny, never fall back to a cached copy;
* a missing or malformed kill-switch record is treated as *active*;
* a reservation is a single conditional ``UPDATE`` so concurrent requests can
  never jointly exceed a cap (no read-then-write gap).
"""

from __future__ import annotations

import json
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from sqlalchemy.engine import Connection

from uk_trading.domain.errors import PolicyDenied, StoreUnavailable, ValidationFailure
from uk_trading.domain.hashing import canonical_hash, canonical_json, utc_iso
from uk_trading.persistence.db import execute, fetch_all, fetch_one
from uk_trading.persistence.store import Runtime, append_audit
from uk_trading.services.security import KILL_SWITCH, POLICY_UPDATE, Principal

KILL_SWITCH_CONTROL = "kill_switch"

RESERVATION_HELD = "HELD"
RESERVATION_CONSUMED = "CONSUMED"
RESERVATION_RELEASED = "RELEASED"


def to_minor(amount: Decimal) -> int:
    """GBP amount -> pence, rounded up so a reservation never under-reserves."""
    if amount < 0:
        raise ValidationFailure("reservation amounts must be non-negative")
    return int((amount * 100).to_integral_value(rounding=ROUND_CEILING))


def from_minor(minor: int) -> Decimal:
    return Decimal(minor) / Decimal(100)


# -- kill switch --------------------------------------------------------------


class KillSwitch:
    """Paper halt/resume. Blocks new submissions at the final boundary.

    Semantics (also in ``docs/runbook.md``): activating the switch blocks every
    new submission and pre-submission recheck. Orders already working in the
    simulator are left working and must be cancelled explicitly; nothing is
    cancelled automatically.
    """

    def __init__(self, runtime: Runtime) -> None:
        self.runtime = runtime

    def state(self, conn: Connection) -> Dict[str, Any]:
        row = fetch_one(conn, "SELECT value, version, updated_at, updated_by FROM controls WHERE name = :n",
                        {"n": KILL_SWITCH_CONTROL})
        if row is None:
            return {"active": True, "reason": "kill switch state missing (fail closed)", "version": 0,
                    "updated_by": "system", "updated_at": None}
        try:
            value = json.loads(row["value"])
            active = value["active"]
            if not isinstance(active, bool):
                raise ValueError("active is not a boolean")
        except (ValueError, KeyError, TypeError):
            return {"active": True, "reason": "kill switch state unreadable (fail closed)",
                    "version": row["version"], "updated_by": row["updated_by"], "updated_at": row["updated_at"]}
        return {"active": active, "reason": value.get("reason", ""), "version": row["version"],
                "updated_by": row["updated_by"], "updated_at": row["updated_at"]}

    def is_active(self, conn: Connection) -> bool:
        return bool(self.state(conn)["active"])

    def initialise(self, conn: Connection) -> None:
        if fetch_one(conn, "SELECT 1 AS x FROM controls WHERE name = :n", {"n": KILL_SWITCH_CONTROL}) is None:
            execute(
                conn,
                "INSERT INTO controls (name, value, version, updated_at, updated_by) VALUES (:n, :v, 1, :t, :u)",
                {"n": KILL_SWITCH_CONTROL, "v": canonical_json({"active": False, "reason": "initial state"}),
                 "t": utc_iso(self.runtime.now(conn)), "u": "system"},
            )

    def set(self, conn: Connection, principal: Principal, *, active: bool, reason: str,
            correlation_id: str) -> Dict[str, Any]:
        principal.require(KILL_SWITCH)
        if not reason or not reason.strip():
            raise ValidationFailure("a reason is required to change the kill switch")
        self.initialise(conn)
        execute(
            conn,
            "UPDATE controls SET value = :v, version = version + 1, updated_at = :t, updated_by = :u WHERE name = :n",
            {"n": KILL_SWITCH_CONTROL, "v": canonical_json({"active": bool(active), "reason": reason.strip()}),
             "t": utc_iso(self.runtime.now(conn)), "u": principal.user_id},
        )
        state = self.state(conn)
        append_audit(
            conn, self.runtime, actor=principal.user_id, actor_role=principal.role.value,
            action="kill_switch.activate" if active else "kill_switch.resume",
            object_type="control", object_id=KILL_SWITCH_CONTROL, object_version=int(state["version"]),
            outcome="ACTIVE" if active else "INACTIVE", correlation_id=correlation_id,
            payload={"reason": reason.strip()},
        )
        return state


# -- policy store -------------------------------------------------------------


def load_policy_file(path: Path) -> Dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return validate_policy(data)


_REQUIRED_PRETRADE = (
    "max_order_quantity",
    "max_order_notional_gbp",
    "max_gross_notional_gbp",
    "global_max_gross_notional_gbp",
    "max_quote_age_seconds",
    "allowed_instruments",
    "strategy",
    "change_approval",
)
_REQUIRED_PORTFOLIO = ("max_single_name_weight_pct", "min_cash_buffer_gbp", "min_risk_model_coverage_pct")


def _non_negative(section: Dict[str, Any], key: str, where: str) -> None:
    try:
        value = Decimal(str(section[key]))
    except Exception as exc:
        raise ValidationFailure(f"policy {where}.{key} is not numeric") from exc
    if not value.is_finite() or value < 0:
        raise ValidationFailure(f"policy {where}.{key} must be a non-negative number")


def validate_policy(data: Any) -> Dict[str, Any]:
    """Structural validation of a policy document.

    ``pretrade_controls`` is additionally validated by the sibling control
    engine (project 27) when the policy is activated through ``PolicyService``.
    """
    if not isinstance(data, dict):
        raise ValidationFailure("policy must be a mapping")
    pretrade = data.get("pretrade_controls")
    portfolio = data.get("portfolio_limits")
    if not isinstance(pretrade, dict) or not isinstance(portfolio, dict):
        raise ValidationFailure("policy needs 'pretrade_controls' and 'portfolio_limits' sections")
    for key in _REQUIRED_PRETRADE:
        if pretrade.get(key) in (None, "", [], {}):
            raise ValidationFailure(f"policy pretrade_controls.{key} is required")
    for key in ("max_order_quantity", "max_order_notional_gbp", "max_gross_notional_gbp",
                "global_max_gross_notional_gbp", "max_quote_age_seconds"):
        _non_negative(pretrade, key, "pretrade_controls")
    if ("price_collar_pct" in pretrade) == ("price_collar_bps" in pretrade):
        raise ValidationFailure("policy needs exactly one of price_collar_pct / price_collar_bps")
    for key in _REQUIRED_PORTFOLIO:
        if key not in portfolio:
            raise ValidationFailure(f"policy portfolio_limits.{key} is required")
        _non_negative(portfolio, key, "portfolio_limits")
    normalised = json.loads(canonical_json(data))
    normalised.setdefault("execution", {})
    execution = normalised["execution"]
    execution.setdefault("allowed_asset_classes", ["EQUITY", "ETF"])
    execution.setdefault("allowed_order_types", ["LIMIT"])
    execution.setdefault("allowed_settlement_currencies", ["GBP"])
    execution.setdefault("cost_buffer_pct", "25")
    return normalised


def policy_version_of(policy: Dict[str, Any]) -> str:
    return "pol-" + canonical_hash(policy)[:16]


class PolicyStore:
    def __init__(self, runtime: Runtime) -> None:
        self.runtime = runtime
        self._outage = False

    def simulate_outage(self, down: bool) -> None:
        """Fault injection for fail-closed tests and drills."""
        self._outage = bool(down)

    def activate(self, conn: Connection, policy: Dict[str, Any], *, principal: Optional[Principal],
                 correlation_id: str) -> str:
        if principal is not None:
            principal.require(POLICY_UPDATE)
        validated = validate_policy(policy)
        version = policy_version_of(validated)
        execute(conn, "UPDATE policy_versions SET active = 0 WHERE active = 1")
        existing = fetch_one(conn, "SELECT 1 AS x FROM policy_versions WHERE policy_version = :v", {"v": version})
        actor = principal.user_id if principal else "system"
        if existing:
            execute(conn, "UPDATE policy_versions SET active = 1, activated_at = :t, activated_by = :u"
                          " WHERE policy_version = :v",
                    {"v": version, "t": utc_iso(self.runtime.now(conn)), "u": actor})
        else:
            execute(
                conn,
                "INSERT INTO policy_versions (policy_version, activated_at, activated_by, active, body)"
                " VALUES (:v, :t, :u, 1, :b)",
                {"v": version, "t": utc_iso(self.runtime.now(conn)), "u": actor, "b": canonical_json(validated)},
            )
        append_audit(
            conn, self.runtime, actor=actor, actor_role=principal.role.value if principal else "system",
            action="policy.activate", object_type="policy", object_id=version, outcome="ACTIVE",
            correlation_id=correlation_id,
            payload={"policy_name": validated.get("policy_name"),
                     "portfolio_limits": validated["portfolio_limits"],
                     "max_order_notional_gbp": validated["pretrade_controls"]["max_order_notional_gbp"]},
        )
        return version

    def active(self, conn: Connection) -> Dict[str, Any]:
        """The active policy, or ``StoreUnavailable``. Never a cached copy."""
        if self._outage:
            raise StoreUnavailable("policy store unavailable")
        rows = fetch_all(conn, "SELECT policy_version, body FROM policy_versions WHERE active = 1")
        if len(rows) != 1:
            raise StoreUnavailable("no single active policy version", details={"active_versions": len(rows)})
        try:
            policy = validate_policy(json.loads(rows[0]["body"]))
        except (ValueError, ValidationFailure) as exc:
            raise StoreUnavailable("active policy is unreadable") from exc
        if policy_version_of(policy) != rows[0]["policy_version"]:
            raise StoreUnavailable("active policy does not match its version hash")
        return {"policy_version": rows[0]["policy_version"], "policy": policy}

    def history(self, conn: Connection) -> List[Dict[str, Any]]:
        return fetch_all(conn, "SELECT policy_version, activated_at, activated_by, active FROM policy_versions"
                               " ORDER BY activated_at")


# -- atomic reservations --------------------------------------------------------


class Reservations:
    """Exposure/cash reservations backed by ``limit_buckets``.

    ``cumulative`` buckets (for example the daily notional cap) move reserved
    amounts into ``used`` when a fill is verified. ``balance`` buckets (cash)
    simply drop the reservation on a verified fill because the ledger balance
    itself has moved.
    """

    def __init__(self, runtime: Runtime) -> None:
        self.runtime = runtime

    def ensure_bucket(self, conn: Connection, bucket: str, cap_minor: int, policy_version: str) -> None:
        if cap_minor < 0:
            cap_minor = 0
        execute(
            conn,
            "INSERT INTO limit_buckets (bucket, cap_minor, reserved_minor, used_minor, policy_version)"
            " VALUES (:b, :c, 0, 0, :p)"
            " ON CONFLICT (bucket) DO UPDATE SET cap_minor = :c, policy_version = :p",
            {"b": bucket, "c": int(cap_minor), "p": policy_version},
        )

    def bucket(self, conn: Connection, bucket: str) -> Optional[Dict[str, Any]]:
        return fetch_one(conn, "SELECT * FROM limit_buckets WHERE bucket = :b", {"b": bucket})

    def reserve(self, conn: Connection, *, bucket: str, order_ref: str, amount_minor: int) -> str:
        """Atomically reserve ``amount_minor`` or raise ``PolicyDenied``.

        Idempotent per ``(bucket, order_ref)``: a retry returns the existing
        reservation instead of reserving twice.
        """
        if amount_minor < 0:
            raise ValidationFailure("reservation amount must be non-negative")
        existing = fetch_one(
            conn, "SELECT reservation_id FROM reservations WHERE bucket = :b AND order_ref = :o",
            {"b": bucket, "o": order_ref},
        )
        if existing:
            return str(existing["reservation_id"])
        updated = execute(
            conn,
            "UPDATE limit_buckets SET reserved_minor = reserved_minor + :a"
            " WHERE bucket = :b AND reserved_minor + used_minor + :a <= cap_minor",
            {"a": int(amount_minor), "b": bucket},
        )
        if updated != 1:
            row = self.bucket(conn, bucket)
            if row is None:
                raise StoreUnavailable(f"limit bucket {bucket!r} is not configured")
            raise PolicyDenied(
                "limit reservation would exceed the configured cap",
                details={
                    "reason_code": "LIMIT_RESERVATION_EXCEEDED",
                    "bucket": bucket,
                    "requested": str(from_minor(amount_minor)),
                    "cap": str(from_minor(int(row["cap_minor"]))),
                    "reserved": str(from_minor(int(row["reserved_minor"]))),
                    "used": str(from_minor(int(row["used_minor"]))),
                },
            )
        reservation_id = self.runtime.new_id(conn, "res")
        now = utc_iso(self.runtime.now(conn))
        execute(
            conn,
            "INSERT INTO reservations (reservation_id, bucket, order_ref, amount_minor, consumed_minor, status,"
            " created_at, updated_at) VALUES (:r, :b, :o, :a, 0, :s, :t, :t)",
            {"r": reservation_id, "b": bucket, "o": order_ref, "a": int(amount_minor), "s": RESERVATION_HELD, "t": now},
        )
        return reservation_id

    def for_order(self, conn: Connection, order_ref: str) -> List[Dict[str, Any]]:
        return fetch_all(conn, "SELECT * FROM reservations WHERE order_ref = :o ORDER BY bucket", {"o": order_ref})

    def consume(self, conn: Connection, *, order_ref: str, bucket: str, amount_minor: int) -> None:
        """Convert part of a reservation into verified usage (on a verified fill)."""
        row = fetch_one(conn, "SELECT * FROM reservations WHERE bucket = :b AND order_ref = :o",
                        {"b": bucket, "o": order_ref})
        if row is None or row["status"] != RESERVATION_HELD:
            return
        outstanding = int(row["amount_minor"]) - int(row["consumed_minor"])
        take = max(0, min(int(amount_minor), outstanding))
        if take == 0:
            return
        cumulative = bucket.startswith("notional:")
        execute(
            conn,
            "UPDATE limit_buckets SET reserved_minor = reserved_minor - :a, used_minor = used_minor + :u"
            " WHERE bucket = :b",
            {"a": take, "u": take if cumulative else 0, "b": bucket},
        )
        execute(
            conn,
            "UPDATE reservations SET consumed_minor = consumed_minor + :a, updated_at = :t"
            " WHERE reservation_id = :r",
            {"a": take, "t": utc_iso(self.runtime.now(conn)), "r": row["reservation_id"]},
        )

    def release(self, conn: Connection, *, order_ref: str) -> int:
        """Release what is still held for an order after a *verified* outcome."""
        released = 0
        for row in self.for_order(conn, order_ref):
            if row["status"] != RESERVATION_HELD:
                continue
            outstanding = int(row["amount_minor"]) - int(row["consumed_minor"])
            if outstanding > 0:
                execute(conn, "UPDATE limit_buckets SET reserved_minor = reserved_minor - :a WHERE bucket = :b",
                        {"a": outstanding, "b": row["bucket"]})
            status = RESERVATION_CONSUMED if int(row["consumed_minor"]) > 0 else RESERVATION_RELEASED
            execute(conn, "UPDATE reservations SET status = :s, updated_at = :t WHERE reservation_id = :r",
                    {"s": status, "t": utc_iso(self.runtime.now(conn)), "r": row["reservation_id"]})
            released += outstanding
        return released

    def summary(self, conn: Connection) -> Dict[str, Any]:
        buckets = fetch_all(conn, "SELECT * FROM limit_buckets ORDER BY bucket")
        held = fetch_one(conn, "SELECT COUNT(*) AS n, COALESCE(SUM(amount_minor - consumed_minor), 0) AS amt"
                               " FROM reservations WHERE status = :s", {"s": RESERVATION_HELD})
        return {
            "buckets": [
                {
                    "bucket": b["bucket"],
                    "cap": str(from_minor(int(b["cap_minor"]))),
                    "reserved": str(from_minor(int(b["reserved_minor"]))),
                    "used": str(from_minor(int(b["used_minor"]))),
                    "policy_version": b["policy_version"],
                }
                for b in buckets
            ],
            "held_reservations": int(held["n"]) if held else 0,
            "held_amount": str(from_minor(int(held["amt"]))) if held else "0",
        }
