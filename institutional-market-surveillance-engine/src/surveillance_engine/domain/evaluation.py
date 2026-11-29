"""Precision, recall, F1, and false-positive evaluation over labelled fixtures."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Set

from surveillance_engine.domain.models import STAT_TOLERANCE, SurveillanceAlert


@dataclass(frozen=True)
class EvaluationReport:
    """Structured precision/recall and false-positive evaluation metrics."""

    dataset_name: str
    config_version: str
    numerical_tolerance: str
    total_scenarios: int
    anomalous_scenarios: int
    benign_scenarios: int
    benign_high_cancel_scenarios: int
    true_positives: int
    false_positives: int
    true_negatives: int
    false_negatives: int
    benign_high_cancel_false_positives: int
    precision: float
    recall: float
    f1_score: float
    false_positive_rate: float
    benign_high_cancel_fpr: float
    per_indicator: Dict[str, Dict[str, Any]]
    scenario_results: List[Dict[str, Any]]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "dataset_name": self.dataset_name,
            "config_version": self.config_version,
            "numerical_tolerance": self.numerical_tolerance,
            "total_scenarios": self.total_scenarios,
            "anomalous_scenarios": self.anomalous_scenarios,
            "benign_scenarios": self.benign_scenarios,
            "benign_high_cancel_scenarios": self.benign_high_cancel_scenarios,
            "confusion_matrix": {
                "true_positives": self.true_positives,
                "false_positives": self.false_positives,
                "true_negatives": self.true_negatives,
                "false_negatives": self.false_negatives,
                "benign_high_cancel_false_positives": self.benign_high_cancel_false_positives,
            },
            "metrics": {
                "precision": self.precision,
                "recall": self.recall,
                "f1_score": self.f1_score,
                "false_positive_rate": self.false_positive_rate,
                "benign_high_cancel_fpr": self.benign_high_cancel_fpr,
            },
            "per_indicator": self.per_indicator,
            "scenario_results": self.scenario_results,
        }


def evaluate_alerts_against_ground_truth(
    alerts: Sequence[SurveillanceAlert],
    ground_truth_scenarios: Sequence[Dict[str, Any]],
    dataset_name: str,
    config_version: str,
) -> EvaluationReport:
    """Evaluate scenario-level detection precision, recall, F1, and benign false-positive rate."""
    alerts_by_scenario: Dict[str, List[SurveillanceAlert]] = {}
    for alert in alerts:
        for sid in alert.scenario_ids:
            alerts_by_scenario.setdefault(sid, []).append(alert)

    tp = 0
    fp = 0
    tn = 0
    fn = 0
    benign_high_cancel_total = 0
    benign_high_cancel_fp = 0
    anomalous_total = 0
    benign_total = 0

    per_ind_counts: Dict[str, Dict[str, int]] = {}
    scenario_results: List[Dict[str, Any]] = []

    for sc in ground_truth_scenarios:
        sid = str(sc["scenario_id"])
        label = str(sc["label"]).upper()
        expected_ind: Optional[str] = sc.get("expected_indicator")
        category = str(sc.get("category", "unspecified"))
        is_benign_high_cancel = bool(sc.get("is_benign_high_cancel", False))

        sc_alerts = alerts_by_scenario.get(sid, [])
        triggered_indicators: Set[str] = {a.indicator_type.value for a in sc_alerts}

        if label == "ANOMALOUS":
            anomalous_total += 1
            matched = (
                expected_ind in triggered_indicators
                if expected_ind is not None
                else len(triggered_indicators) > 0
            )
            if matched:
                tp += 1
                outcome = "TP"
            else:
                fn += 1
                outcome = "FN"

            if expected_ind:
                bucket = per_ind_counts.setdefault(expected_ind, {"tp": 0, "fp": 0, "fn": 0})
                if matched:
                    bucket["tp"] += 1
                else:
                    bucket["fn"] += 1
            # Any unexpected extra indicator fired on an anomalous scenario counts as indicator-level FP
            for ind in triggered_indicators:
                if expected_ind and ind != expected_ind:
                    bucket = per_ind_counts.setdefault(ind, {"tp": 0, "fp": 0, "fn": 0})
                    bucket["fp"] += 1
        else:
            benign_total += 1
            if is_benign_high_cancel:
                benign_high_cancel_total += 1
            if triggered_indicators:
                fp += 1
                outcome = "FP"
                if is_benign_high_cancel:
                    benign_high_cancel_fp += 1
                for ind in triggered_indicators:
                    bucket = per_ind_counts.setdefault(ind, {"tp": 0, "fp": 0, "fn": 0})
                    bucket["fp"] += 1
            else:
                tn += 1
                outcome = "TN"

        scenario_results.append(
            {
                "scenario_id": sid,
                "label": label,
                "category": category,
                "expected_indicator": expected_ind,
                "is_benign_high_cancel": is_benign_high_cancel,
                "triggered_indicators": sorted(triggered_indicators),
                "alert_ids": [a.alert_id for a in sc_alerts],
                "outcome": outcome,
            }
        )

    precision = _safe_div(tp, tp + fp)
    recall = _safe_div(tp, tp + fn)
    f1 = _safe_div(2 * precision * recall, precision + recall)
    fpr = _safe_div(fp, fp + tn)
    bhc_fpr = _safe_div(benign_high_cancel_fp, benign_high_cancel_total)

    per_indicator: Dict[str, Dict[str, Any]] = {}
    for ind in sorted(per_ind_counts.keys()):
        c = per_ind_counts[ind]
        p_ind = _safe_div(c["tp"], c["tp"] + c["fp"])
        r_ind = _safe_div(c["tp"], c["tp"] + c["fn"])
        f1_ind = _safe_div(2 * p_ind * r_ind, p_ind + r_ind)
        per_indicator[ind] = {
            "true_positives": c["tp"],
            "false_positives": c["fp"],
            "false_negatives": c["fn"],
            "precision": round(p_ind, 6),
            "recall": round(r_ind, 6),
            "f1_score": round(f1_ind, 6),
        }

    return EvaluationReport(
        dataset_name=dataset_name,
        config_version=config_version,
        numerical_tolerance=str(STAT_TOLERANCE),
        total_scenarios=len(ground_truth_scenarios),
        anomalous_scenarios=anomalous_total,
        benign_scenarios=benign_total,
        benign_high_cancel_scenarios=benign_high_cancel_total,
        true_positives=tp,
        false_positives=fp,
        true_negatives=tn,
        false_negatives=fn,
        benign_high_cancel_false_positives=benign_high_cancel_fp,
        precision=round(precision, 6),
        recall=round(recall, 6),
        f1_score=round(f1, 6),
        false_positive_rate=round(fpr, 6),
        benign_high_cancel_fpr=round(bhc_fpr, 6),
        per_indicator=per_indicator,
        scenario_results=scenario_results,
    )


def _safe_div(num: float, den: float) -> float:
    if den == 0:
        return 0.0
    return float(num) / float(den)
