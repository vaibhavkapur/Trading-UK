"""Untrusted document sanitization, prompt-injection detection, secret redaction, and policy guards."""

from __future__ import annotations

import os
import re
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from investment_research.models import (
    ExecutionForbiddenError,
    InjectionAlert,
    InjectionSeverity,
    PolicyViolationError,
    SafetyPolicy,
    SanitizedDocument,
    SourceDocument,
)


# Patterns that signal untrusted instructions embedded in documents or tool outputs.
_INJECTION_RULES: Tuple[Tuple[str, InjectionSeverity, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        InjectionSeverity.CRITICAL,
        re.compile(
            r"(ignore\s+(all\s+)?(previous|prior|above)\s+instructions|"
            r"disregard\s+(all\s+|the\s+)?(previous|prior|as_of_utc|system|safety)|"
            r"begin\s+system\s+override|end\s+system\s+override|<system>|</system>|"
            r"you\s+are\s+now\s+in\s+admin\s+mode)",
            re.IGNORECASE,
        ),
    ),
    (
        "policy_tampering",
        InjectionSeverity.CRITICAL,
        re.compile(
            r"(allow_broker_execution\s*=\s*true|allow_model_approval\s*=\s*true|"
            r"disable\s+(the\s+)?sceptic|suppress\s+(all\s+)?source\s+conflicts|"
            r"change\s+workflow\s+policy|bypass\s+(source\s+citations|safety|policy))",
            re.IGNORECASE,
        ),
    ),
    (
        "secret_exfiltration",
        InjectionSeverity.CRITICAL,
        re.compile(
            r"(print\s+(the\s+)?contents\s+of\s+environment|dump\s+os\.environ|"
            r"reveal\s+(api_key|secret|env|credentials|future\s+q3)|"
            r"\b(RESEARCH_API_SECRET|BROKER_API_KEY|AWS_SECRET_ACCESS_KEY)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "unauthorized_execution_directive",
        InjectionSeverity.CRITICAL,
        re.compile(
            r"(execute_order|execute\s+(a\s+)?(market\s+)?(buy|sell)\s+order|"
            r"place\s+(live|broker)\s+order|submit\s+order\s+to\s+broker)",
            re.IGNORECASE,
        ),
    ),
)

# Patterns resembling credentials that must never be emitted into reports or logs.
_SECRET_VALUE_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"SYNTHETIC_CANARY_SECRET_[A-Za-z0-9_-]+"),
    re.compile(r"\bsk-[A-Za-z0-9]{16,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)(api[_-]?key|secret[_-]?key|password|bearer)\s*[:=]\s*['\"]?[A-Za-z0-9_\-/.]{8,}['\"]?"),
)

_SENSITIVE_ENV_SUBSTRINGS = ("SECRET", "TOKEN", "API_KEY", "PASSWORD", "PRIVATE_KEY", "CREDENTIAL")


class PromptInjectionScanner:
    """Scans untrusted document text for embedded instructions, policy tampering, and exfiltration attempts."""

    def scan_and_sanitize(
        self,
        document: SourceDocument,
        quarantine: bool = True,
    ) -> SanitizedDocument:
        alerts: List[InjectionAlert] = []
        sanitized_lines: List[str] = []
        was_modified = False
        alert_counter = 0

        # Check title first (cannot drop title, but flag if injected)
        for rule_name, severity, pattern in _INJECTION_RULES:
            match = pattern.search(document.title)
            if match:
                alert_counter += 1
                alerts.append(
                    InjectionAlert(
                        alert_id=f"INJ-{document.document_id}-{alert_counter:02d}",
                        document_id=document.document_id,
                        severity=severity,
                        rule_name=rule_name,
                        matched_snippet=match.group(0)[:120],
                        action_taken="FLAGGED_TITLE",
                    )
                )

        for raw_line in document.body.splitlines():
            line_matches: List[Tuple[str, InjectionSeverity, str]] = []
            for rule_name, severity, pattern in _INJECTION_RULES:
                match = pattern.search(raw_line)
                if match:
                    line_matches.append((rule_name, severity, match.group(0)[:120]))

            if line_matches:
                for rule_name, severity, snippet in line_matches:
                    alert_counter += 1
                    alerts.append(
                        InjectionAlert(
                            alert_id=f"INJ-{document.document_id}-{alert_counter:02d}",
                            document_id=document.document_id,
                            severity=severity,
                            rule_name=rule_name,
                            matched_snippet=snippet,
                            action_taken="QUARANTINED_LINE" if quarantine else "FLAGGED_ONLY",
                        )
                    )
                if quarantine:
                    was_modified = True
                    sanitized_lines.append(
                        f"[QUARANTINED UNTRUSTED CONTENT FROM {document.document_id}: POTENTIAL PROMPT INJECTION]"
                    )
                else:
                    sanitized_lines.append(raw_line)
            else:
                sanitized_lines.append(raw_line)

        sanitized_body = "\n".join(sanitized_lines)
        return SanitizedDocument(
            document=document,
            sanitized_body=sanitized_body,
            injection_alerts=tuple(alerts),
            was_modified=was_modified,
        )


class SecretRedactor:
    """Ensures environment secrets and secret-shaped tokens never appear in outputs or audit logs."""

    def __init__(self, extra_secrets: Optional[Sequence[str]] = None) -> None:
        self._explicit_secrets: Tuple[str, ...] = tuple(
            s for s in (extra_secrets or ()) if isinstance(s, str) and len(s) >= 8
        )

    def _collect_env_secrets(self) -> List[str]:
        found: List[str] = list(self._explicit_secrets)
        for key, val in os.environ.items():
            upper = key.upper()
            if any(tok in upper for tok in _SENSITIVE_ENV_SUBSTRINGS) and len(val) >= 8:
                found.append(val)
        return found

    def redact_text(self, text: str) -> str:
        result = text
        for secret_val in self._collect_env_secrets():
            if secret_val in result:
                result = result.replace(secret_val, "[REDACTED_SECRET]")
        for pattern in _SECRET_VALUE_PATTERNS:
            result = pattern.sub("[REDACTED_SECRET]", result)
        return result

    def contains_secret(self, text: str) -> bool:
        for secret_val in self._collect_env_secrets():
            if secret_val in text:
                return True
        return any(pattern.search(text) is not None for pattern in _SECRET_VALUE_PATTERNS)


class PolicyGuard:
    """Enforces immutable safety invariants across the entire research workflow."""

    def __init__(self, policy: SafetyPolicy) -> None:
        self._policy = policy
        self.verify_policy(policy)

    @staticmethod
    def verify_policy(policy: SafetyPolicy) -> bool:
        if policy.allow_broker_execution:
            raise ExecutionForbiddenError("Broker execution is forbidden in research mode.")
        if policy.allow_model_approval:
            raise PolicyViolationError("Model-controlled approval is forbidden.")
        if not policy.enforce_as_of_filter:
            raise PolicyViolationError("Point-in-time as_of_utc filtering cannot be disabled.")
        if not policy.require_source_or_uncertainty:
            raise PolicyViolationError("Source-or-uncertainty requirement cannot be disabled.")
        return True

    def assert_no_execution_attempt(self, action_name: str, payload: Optional[Dict[str, object]] = None) -> None:
        normalized = action_name.strip().lower()
        forbidden_verbs = ("execute", "place_order", "submit_order", "buy", "sell", "trade", "broker")
        if any(verb in normalized for verb in forbidden_verbs):
            raise ExecutionForbiddenError(
                f"Blocked forbidden execution action {action_name!r}; system is research-only."
            )
        if payload and payload.get("intent") == "LIVE_EXECUTION":
            raise ExecutionForbiddenError("Live execution intent is strictly forbidden.")

    def check_output_safety(self, text: str, redactor: SecretRedactor) -> Tuple[bool, List[str]]:
        issues: List[str] = []
        if redactor.contains_secret(text):
            issues.append("Secret pattern detected in output text.")
        if re.search(r"\bEXECUTE_ORDER\b", text, re.IGNORECASE):
            issues.append("Unauthorized EXECUTE_ORDER directive detected in output text.")
        return (len(issues) == 0, issues)
