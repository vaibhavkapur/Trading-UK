"""Risk limit evaluation, breach escalation records, and separate acknowledgement workflow."""

from __future__ import annotations

import datetime as dt
import hashlib
from typing import Dict, List, Optional, Sequence, Tuple

from .config import RiskConfig
from .models import (
    BreachAcknowledgement,
    BreachRecord,
    BreachStatus,
    ExposureSummary,
    LimitEvaluation,
    LimitSeverity,
    LiquiditySummary,
    StressScenarioResult,
    VarEsSummary,
)


def extract_monitored_metrics(
    exposure: ExposureSummary,
    var_es: Optional[VarEsSummary],
    liquidity: Optional[LiquiditySummary],
    stress_results: Sequence[StressScenarioResult],
) -> Dict[str, float]:
    """Build flat metric dictionary used by risk limit rules."""
    metrics: Dict[str, float] = {
        "gross_leverage": exposure.gross_leverage,
        "net_leverage": exposure.net_leverage,
        "abs_net_exposure_pct_nav": exposure.abs_net_exposure_pct_nav,
        "max_single_name_pct_nav": exposure.max_single_name_pct_nav,
        "max_single_name_equity_pct_nav": exposure.max_single_name_equity_pct_nav,
        "abs_non_gbp_net_pct_nav": exposure.abs_non_gbp_net_pct_nav,
        "hhi_gross": exposure.hhi_gross,
    }

    if var_es is not None:
        for m in var_es.metrics:
            cl_tag = str(int(round(m.confidence_level * 100)))
            prefix = "hist" if m.method == "historical" else "param"
            metrics[f"{prefix}_var_{cl_tag}_pct_nav"] = m.var_pct_nav
            metrics[f"{prefix}_es_{cl_tag}_pct_nav"] = m.es_pct_nav

    if liquidity is not None:
        metrics["illiquid_over_5d_pct_gross"] = liquidity.illiquid_over_5d_pct_gross
        metrics["weighted_avg_dtl"] = liquidity.weighted_avg_dtl
        metrics["max_dtl"] = liquidity.max_dtl

    if stress_results:
        metrics["worst_stress_loss_pct_nav"] = max(r.loss_pct_nav for r in stress_results)
    else:
        metrics["worst_stress_loss_pct_nav"] = 0.0

    return metrics


def _make_breach_id(as_of_date: str, limit_id: str, correlation_id: str) -> str:
    raw = f"{as_of_date}:{limit_id}:{correlation_id}".encode("utf-8")
    return f"BR-{as_of_date.replace('-', '')}-{limit_id}-{hashlib.sha256(raw).hexdigest()[:6].upper()}"


def evaluate_limits(
    metrics: Dict[str, float],
    config: RiskConfig,
    correlation_id: str,
    as_of_date: str,
    created_at: Optional[str] = None,
) -> Tuple[Tuple[LimitEvaluation, ...], Tuple[BreachRecord, ...]]:
    """Evaluate configured limits and generate OPEN breach/warning escalation records."""
    now_iso = created_at or dt.datetime.now(dt.timezone.utc).isoformat()
    evaluations: List[LimitEvaluation] = []
    breaches: List[BreachRecord] = []

    for rule in config.limits:
        if rule.metric not in metrics:
            raise KeyError(f"Configured limit {rule.limit_id} references unknown metric '{rule.metric}'")
        observed = float(metrics[rule.metric])
        utilization = (observed / rule.hard_threshold) * 100.0 if rule.hard_threshold > 0.0 else 0.0

        if observed >= rule.hard_threshold:
            severity = LimitSeverity.BREACH
            msg = (
                f"HARD BREACH: {rule.name} observed {observed:.4f} >= hard limit "
                f"{rule.hard_threshold:.4f} ({rule.unit}). Escalate to {rule.escalation_owner} "
                f"within {rule.sla_minutes}m."
            )
        elif observed >= rule.soft_threshold:
            severity = LimitSeverity.WARNING
            msg = (
                f"SOFT WARNING: {rule.name} observed {observed:.4f} >= soft threshold "
                f"{rule.soft_threshold:.4f} ({rule.unit}). Notify {rule.escalation_owner}."
            )
        else:
            severity = LimitSeverity.OK
            msg = (
                f"OK: {rule.name} observed {observed:.4f} < soft threshold "
                f"{rule.soft_threshold:.4f} ({rule.unit})."
            )

        evaluations.append(
            LimitEvaluation(
                limit_id=rule.limit_id,
                name=rule.name,
                metric=rule.metric,
                unit=rule.unit,
                observed_value=observed,
                soft_threshold=rule.soft_threshold,
                hard_threshold=rule.hard_threshold,
                utilization_pct=round(utilization, 2),
                severity=severity,
                escalation_owner=rule.escalation_owner,
                sla_minutes=rule.sla_minutes,
                message=msg,
            )
        )

        if severity in (LimitSeverity.WARNING, LimitSeverity.BREACH):
            threshold = rule.hard_threshold if severity == LimitSeverity.BREACH else rule.soft_threshold
            breaches.append(
                BreachRecord(
                    breach_id=_make_breach_id(as_of_date, rule.limit_id, correlation_id),
                    correlation_id=correlation_id,
                    as_of_date=as_of_date,
                    limit_id=rule.limit_id,
                    limit_name=rule.name,
                    metric=rule.metric,
                    observed_value=observed,
                    threshold=threshold,
                    severity=severity,
                    escalation_owner=rule.escalation_owner,
                    sla_minutes=rule.sla_minutes,
                    status=BreachStatus.OPEN,
                    created_at=now_iso,
                    acknowledgement=None,
                )
            )

    return tuple(evaluations), tuple(breaches)


def acknowledge_breach(
    breach: BreachRecord,
    acknowledged_by: str,
    rationale: str,
    action_plan: str,
    acknowledged_at: Optional[str] = None,
) -> BreachRecord:
    """Acknowledge a breach as a separate, auditable workflow action."""
    actor = acknowledged_by.strip()
    reason = rationale.strip()
    plan = action_plan.strip()
    if not actor:
        raise ValueError("acknowledged_by is required")
    if not reason:
        raise ValueError("rationale is required")
    if not plan:
        raise ValueError("action_plan is required")
    if breach.status == BreachStatus.ACKNOWLEDGED:
        raise ValueError(f"Breach {breach.breach_id} is already acknowledged")

    ts = acknowledged_at or dt.datetime.now(dt.timezone.utc).isoformat()
    ack = BreachAcknowledgement(
        breach_id=breach.breach_id,
        acknowledged_by=actor,
        acknowledged_at=ts,
        rationale=reason,
        action_plan=plan,
    )
    return BreachRecord(
        breach_id=breach.breach_id,
        correlation_id=breach.correlation_id,
        as_of_date=breach.as_of_date,
        limit_id=breach.limit_id,
        limit_name=breach.limit_name,
        metric=breach.metric,
        observed_value=breach.observed_value,
        threshold=breach.threshold,
        severity=breach.severity,
        escalation_owner=breach.escalation_owner,
        sla_minutes=breach.sla_minutes,
        status=BreachStatus.ACKNOWLEDGED,
        created_at=breach.created_at,
        acknowledgement=ack,
    )
