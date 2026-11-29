from __future__ import annotations

from pathlib import Path
import json
from typing import Dict, Iterable, List, Optional, Tuple

from fca_control_engine.domain.models import (
    ChangeApproval,
    ControlMapping,
    ControlMatrix,
    PolicyVersion,
    StrategyLimits,
    StrategyRecord,
    StrategyStatus,
    canonical_sha256,
    parse_utc,
    quantize_money,
    to_decimal,
    ROUNDING_MODES,
)


class GovernanceError(ValueError):
    """Raised when governance artifacts, policies, or registries fail validation."""


def load_control_matrix(path: Path) -> ControlMatrix:
    raw = json.loads(path.read_text(encoding="utf-8"))
    controls: List[ControlMapping] = []
    seen_ids = set()
    for entry in raw.get("controls", []):
        cid = str(entry["control_id"]).strip()
        if not cid or cid in seen_ids:
            raise GovernanceError(f"Duplicate or empty control_id in matrix: {cid!r}")
        seen_ids.add(cid)
        controls.append(
            ControlMapping(
                control_id=cid,
                theme=str(entry["theme"]),
                title=str(entry["title"]),
                description=str(entry["description"]),
                owner_role=str(entry["owner_role"]),
                enforcement_point=str(entry["enforcement_point"]),
                failure_mode=str(entry["failure_mode"]),
                required_evidence=tuple(str(e) for e in entry.get("required_evidence", [])),
            )
        )
    if not controls:
        raise GovernanceError("Control matrix must define at least one control")
    return ControlMatrix(
        matrix_version=str(raw["matrix_version"]),
        effective_utc=parse_utc(raw["effective_utc"], "effective_utc"),
        reference_source=str(raw["reference_source"]),
        disclaimer=str(raw["disclaimer"]),
        applicability_assumptions=tuple(str(a) for a in raw.get("applicability_assumptions", [])),
        controls=tuple(controls),
    )


def parse_policy_dict(raw: dict) -> PolicyVersion:
    rounding_mode = str(raw.get("rounding_mode", "ROUND_HALF_EVEN"))
    if rounding_mode not in ROUNDING_MODES:
        raise GovernanceError(f"Unsupported rounding_mode: {rounding_mode!r}")

    approval_raw = raw.get("change_approval")
    if not isinstance(approval_raw, dict):
        raise GovernanceError("Policy must include a change_approval block")
    requested_by = str(approval_raw.get("requested_by", "")).strip()
    approved_by = str(approval_raw.get("approved_by", "")).strip()
    ticket_ref = str(approval_raw.get("ticket_ref", "")).strip()
    test_evidence_ref = str(approval_raw.get("test_evidence_ref", "")).strip()
    if not requested_by or not approved_by:
        raise GovernanceError("Policy change_approval requires requested_by and approved_by")
    if requested_by == approved_by:
        raise GovernanceError("Policy change_approval violates dual-control: requested_by must differ from approved_by")
    if not ticket_ref or not test_evidence_ref:
        raise GovernanceError("Policy change_approval requires ticket_ref and test_evidence_ref")

    change_approval = ChangeApproval(
        change_id=str(approval_raw["change_id"]),
        requested_by=requested_by,
        approved_by=approved_by,
        approved_utc=parse_utc(approval_raw["approved_utc"], "change_approval.approved_utc"),
        ticket_ref=ticket_ref,
        test_evidence_ref=test_evidence_ref,
        summary=str(approval_raw.get("summary", "")),
    )

    max_quote_age = int(raw["max_quote_age_seconds"])
    if max_quote_age <= 0:
        raise GovernanceError("max_quote_age_seconds must be positive")
    rate_window = int(raw["rate_limit_window_seconds"])
    if rate_window <= 0:
        raise GovernanceError("rate_limit_window_seconds must be positive")
    global_max_msgs = int(raw["global_max_messages_per_window"])
    if global_max_msgs <= 0:
        raise GovernanceError("global_max_messages_per_window must be positive")

    global_cap = quantize_money(
        to_decimal(raw["global_max_gross_notional_gbp"], "global_max_gross_notional_gbp"),
        rounding_mode,
    )
    if global_cap <= 0:
        raise GovernanceError("global_max_gross_notional_gbp must be positive")

    default_collar = to_decimal(raw["default_price_collar_bps"], "default_price_collar_bps")
    if default_collar <= 0:
        raise GovernanceError("default_price_collar_bps must be positive")

    strategy_limits: Dict[str, StrategyLimits] = {}
    for sid, sraw in raw.get("strategy_limits", {}).items():
        max_qty = to_decimal(sraw["max_order_quantity"], f"{sid}.max_order_quantity")
        max_notional = quantize_money(
            to_decimal(sraw["max_order_notional_gbp"], f"{sid}.max_order_notional_gbp"),
            rounding_mode,
        )
        max_gross = quantize_money(
            to_decimal(sraw["max_gross_notional_gbp"], f"{sid}.max_gross_notional_gbp"),
            rounding_mode,
        )
        collar = to_decimal(sraw.get("price_collar_bps", default_collar), f"{sid}.price_collar_bps")
        max_msgs = int(sraw["max_messages_per_window"])
        if max_qty <= 0 or max_notional <= 0 or max_gross <= 0 or collar <= 0 or max_msgs <= 0:
            raise GovernanceError(f"All numeric limits for strategy {sid!r} must be positive")
        if max_notional > max_gross:
            raise GovernanceError(f"Strategy {sid!r} max_order_notional_gbp exceeds max_gross_notional_gbp")
        if max_gross > global_cap:
            raise GovernanceError(f"Strategy {sid!r} max_gross_notional_gbp exceeds global_max_gross_notional_gbp")
        strategy_limits[str(sid)] = StrategyLimits(
            max_order_quantity=max_qty,
            max_order_notional_gbp=max_notional,
            max_gross_notional_gbp=max_gross,
            price_collar_bps=collar,
            max_messages_per_window=max_msgs,
            allowed_instruments=frozenset(str(i) for i in sraw.get("allowed_instruments", [])),
        )

    checksum_payload = {k: v for k, v in raw.items() if k != "checksum_sha256"}
    checksum = canonical_sha256(checksum_payload)

    return PolicyVersion(
        policy_version=str(raw["policy_version"]),
        effective_utc=parse_utc(raw["effective_utc"], "effective_utc"),
        base_currency=str(raw.get("base_currency", "GBP")).upper(),
        rounding_mode=rounding_mode,
        max_quote_age_seconds=max_quote_age,
        global_max_gross_notional_gbp=global_cap,
        global_max_messages_per_window=global_max_msgs,
        rate_limit_window_seconds=rate_window,
        default_price_collar_bps=default_collar,
        restricted_instruments=frozenset(str(i) for i in raw.get("restricted_instruments", [])),
        strategy_limits=strategy_limits,
        change_approval=change_approval,
        checksum_sha256=checksum,
    )


def load_policy(path: Path) -> PolicyVersion:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return parse_policy_dict(raw)


class PolicyRegistry:
    """Immutable versioned limit policy registry with activation history."""

    def __init__(self, initial_policies: Iterable[PolicyVersion], active_version: Optional[str] = None) -> None:
        self._policies: Dict[str, PolicyVersion] = {}
        self._activation_history: List[Tuple[str, str, str]] = []
        ordered: List[PolicyVersion] = list(initial_policies)
        if not ordered:
            raise GovernanceError("PolicyRegistry requires at least one PolicyVersion")
        for policy in ordered:
            self.register(policy)
        chosen = active_version or ordered[0].policy_version
        if chosen not in self._policies:
            raise GovernanceError(f"Active policy version {chosen!r} not found in registry")
        self._active_version = chosen
        self._activation_history.append(
            (chosen, self._policies[chosen].checksum_sha256, self._policies[chosen].change_approval.change_id)
        )

    def register(self, policy: PolicyVersion) -> None:
        if policy.policy_version in self._policies:
            existing = self._policies[policy.policy_version]
            if existing.checksum_sha256 != policy.checksum_sha256:
                raise GovernanceError(
                    f"Immutable policy violation: version {policy.policy_version!r} already exists with different checksum"
                )
            return
        self._policies[policy.policy_version] = policy

    @property
    def active_policy(self) -> PolicyVersion:
        return self._policies[self._active_version]

    def get(self, version: str) -> PolicyVersion:
        if version not in self._policies:
            raise GovernanceError(f"Unknown policy version: {version!r}")
        return self._policies[version]

    def activate(self, version: str) -> PolicyVersion:
        if version not in self._policies:
            raise GovernanceError(f"Cannot activate unknown policy version: {version!r}")
        self._active_version = version
        policy = self._policies[version]
        self._activation_history.append((version, policy.checksum_sha256, policy.change_approval.change_id))
        return policy

    def list_versions(self) -> List[PolicyVersion]:
        return list(self._policies.values())

    @property
    def activation_history(self) -> List[Dict[str, str]]:
        return [
            {"policy_version": v, "checksum_sha256": c, "change_id": chg}
            for v, c, chg in self._activation_history
        ]


class StrategyRegistry:
    """Versioned strategy approval registry."""

    def __init__(self, registry_version: str, strategies: Iterable[StrategyRecord]) -> None:
        self.registry_version = registry_version
        self._strategies: Dict[str, StrategyRecord] = {}
        for record in strategies:
            if record.strategy_id in self._strategies:
                raise GovernanceError(f"Duplicate strategy_id in registry: {record.strategy_id!r}")
            if record.status == StrategyStatus.APPROVED and (not record.approved_by or record.approved_utc is None):
                raise GovernanceError(f"Approved strategy {record.strategy_id!r} missing approver metadata")
            self._strategies[record.strategy_id] = record

    @classmethod
    def from_file(cls, path: Path) -> "StrategyRegistry":
        raw = json.loads(path.read_text(encoding="utf-8"))
        records: List[StrategyRecord] = []
        for entry in raw.get("strategies", []):
            approved_utc = parse_utc(entry["approved_utc"], "approved_utc") if entry.get("approved_utc") else None
            records.append(
                StrategyRecord(
                    strategy_id=str(entry["strategy_id"]),
                    strategy_version=str(entry["strategy_version"]),
                    name=str(entry["name"]),
                    owner=str(entry["owner"]),
                    status=StrategyStatus(str(entry["status"]).upper()),
                    approved_by=str(entry["approved_by"]) if entry.get("approved_by") else None,
                    approved_utc=approved_utc,
                    change_id=str(entry["change_id"]),
                    test_evidence_ref=str(entry["test_evidence_ref"]),
                )
            )
        return cls(registry_version=str(raw["registry_version"]), strategies=records)

    def get(self, strategy_id: str) -> Optional[StrategyRecord]:
        return self._strategies.get(strategy_id)

    def list_all(self) -> List[StrategyRecord]:
        return list(self._strategies.values())
