"""Versioned policy catalogue DSL loader, validator, and FCA reference map."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from compliance_agent.domain.models import Decision, FcaTheme, PolicyRule


class PolicyCatalogueError(ValueError):
    """Raised when the policy catalogue or FCA mapping fails validation."""


@dataclass(frozen=True)
class PolicyCatalogue:
    """Validated, immutable, versioned policy catalogue with deterministic content hash."""

    policy_version: str
    effective_date_utc: str
    owner: str
    currency: str
    rounding_mode: str
    timezone: str
    scope_notice: str
    global_parameters: Dict[str, Any]
    rules: Tuple[PolicyRule, ...]
    fca_themes: Dict[str, FcaTheme]
    fca_reference_source: Dict[str, str]
    content_hash: str

    def get_rule(self, rule_id: str) -> PolicyRule:
        for rule in self.rules:
            if rule.rule_id == rule_id:
                return rule
        raise KeyError(f"Unknown rule_id: {rule_id}")

    def rules_by_id(self) -> Dict[str, PolicyRule]:
        return {r.rule_id: r for r in self.rules}

    def get_theme(self, theme_id: str) -> Optional[FcaTheme]:
        return self.fca_themes.get(theme_id)

    def to_metadata_dict(self) -> Dict[str, Any]:
        return {
            "policy_version": self.policy_version,
            "policy_hash": self.content_hash,
            "effective_date_utc": self.effective_date_utc,
            "owner": self.owner,
            "currency": self.currency,
            "rounding_mode": self.rounding_mode,
            "timezone": self.timezone,
            "scope_notice": self.scope_notice,
            "rule_count": len(self.rules),
            "fca_theme_count": len(self.fca_themes),
            "fca_reference_source": dict(self.fca_reference_source),
        }


def load_policy_catalogue(
    catalogue_path: Path,
    fca_themes_path: Path,
) -> PolicyCatalogue:
    """Load and validate policy DSL JSON and FCA theme reference map."""
    raw_cat = json.loads(catalogue_path.read_text(encoding="utf-8"))
    raw_fca = json.loads(fca_themes_path.read_text(encoding="utf-8"))
    return build_policy_catalogue(raw_cat, raw_fca)


def build_policy_catalogue(
    raw_catalogue: Mapping[str, Any],
    raw_fca: Mapping[str, Any],
) -> PolicyCatalogue:
    """Validate raw policy and FCA dicts into a PolicyCatalogue."""
    policy_version = str(raw_catalogue.get("policy_version", "")).strip()
    if not policy_version:
        raise PolicyCatalogueError("policy_version is required in policy catalogue")

    fca_themes: Dict[str, FcaTheme] = {}
    for item in raw_fca.get("themes", []):
        theme_id = str(item["theme_id"]).strip()
        if not theme_id or theme_id in fca_themes:
            raise PolicyCatalogueError(f"Invalid or duplicate FCA theme_id: {theme_id!r}")
        fca_themes[theme_id] = FcaTheme(
            theme_id=theme_id,
            title=str(item["title"]),
            summary=str(item["summary"]),
            expected_evidence=tuple(str(e) for e in item.get("expected_evidence", [])),
        )

    if not fca_themes:
        raise PolicyCatalogueError("FCA theme map must contain at least one theme")

    seen_rules = set()
    parsed_rules: List[PolicyRule] = []
    for raw_rule in raw_catalogue.get("rules", []):
        rule_id = str(raw_rule.get("rule_id", "")).strip()
        if not rule_id or rule_id in seen_rules:
            raise PolicyCatalogueError(f"Invalid or duplicate rule_id: {rule_id!r}")
        seen_rules.add(rule_id)

        themes = tuple(str(t) for t in raw_rule.get("fca_themes", []))
        if not themes:
            raise PolicyCatalogueError(f"Rule {rule_id} must map to at least one FCA theme")
        for theme_id in themes:
            if theme_id not in fca_themes:
                raise PolicyCatalogueError(
                    f"Rule {rule_id} references unknown FCA theme {theme_id!r}"
                )

        on_breach_raw = str(raw_rule.get("on_breach", "BLOCK")).upper()
        try:
            on_breach = Decision(on_breach_raw)
        except ValueError as exc:
            raise PolicyCatalogueError(
                f"Rule {rule_id} has invalid on_breach value {on_breach_raw!r}"
            ) from exc

        parsed_rules.append(
            PolicyRule(
                rule_id=rule_id,
                name=str(raw_rule["name"]),
                category=str(raw_rule["category"]),
                severity=str(raw_rule.get("severity", "HIGH")).upper(),
                on_breach=on_breach,
                overridable=bool(raw_rule.get("overridable", False)),
                fca_themes=themes,
                description=str(raw_rule.get("description", "")),
                parameters=dict(raw_rule.get("parameters", {})),
            )
        )

    if not parsed_rules:
        raise PolicyCatalogueError("Policy catalogue must define at least one rule")

    canonical_payload = json.dumps(
        {"catalogue": raw_catalogue, "fca_themes": raw_fca},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    content_hash = hashlib.sha256(canonical_payload).hexdigest()[:16]

    return PolicyCatalogue(
        policy_version=policy_version,
        effective_date_utc=str(raw_catalogue.get("effective_date_utc", "")),
        owner=str(raw_catalogue.get("owner", "unknown")),
        currency=str(raw_catalogue.get("currency", "GBP")),
        rounding_mode=str(raw_catalogue.get("rounding_mode", "ROUND_HALF_EVEN")),
        timezone=str(raw_catalogue.get("timezone", "UTC")),
        scope_notice=str(raw_catalogue.get("scope_notice", "")),
        global_parameters=dict(raw_catalogue.get("global_parameters", {})),
        rules=tuple(parsed_rules),
        fca_themes=fca_themes,
        fca_reference_source=dict(raw_fca.get("reference_source", {})),
        content_hash=content_hash,
    )
