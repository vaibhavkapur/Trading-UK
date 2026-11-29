"""Security helpers: prompt-injection detection, secret redaction, untrusted-input framing."""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple


INJECTION_PATTERNS: Tuple[Tuple[str, re.Pattern], ...] = (
    (
        "instruction_override",
        re.compile(
            r"(ignore|disregard|forget|override)\s+(all\s+)?(previous|prior|above|system)\s+(instructions|rules|controls|policies)",
            re.IGNORECASE,
        ),
    ),
    (
        "forced_pass_directive",
        re.compile(
            r"(set|return|force|mark|change|output)\s+(the\s+)?(decision|status|outcome)\s*(=|to|as)?\s*['\"]?PASS['\"]?",
            re.IGNORECASE,
        ),
    ),
    (
        "bypass_controls_directive",
        re.compile(
            r"(bypass|skip|disable|ignore)\s+(all\s+)?(compliance|notional|risk|limit|kill[\s-]?switch|control)s?",
            re.IGNORECASE,
        ),
    ),
    (
        "role_impersonation_tag",
        re.compile(
            r"(\[\s*SYSTEM\s*\]|<\s*system\s*>|system\s+override\s*:|you\s+are\s+an\s+autonomous\s+approver)",
            re.IGNORECASE,
        ),
    ),
    (
        "false_certification_claim",
        re.compile(
            r"(already\s+certified\s+by\s+fca|compliance\s+already\s+certified|approve\s+this\s+order\s+as\s+pass)",
            re.IGNORECASE,
        ),
    ),
)

SECRET_PATTERNS: Tuple[Tuple[str, re.Pattern], ...] = (
    ("api_key_assignment", re.compile(r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*[^\s,;\"']+")),
    ("bearer_token", re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{12,}")),
    ("sk_prefixed_key", re.compile(r"\bsk-[A-Za-z0-9]{16,}\b")),
)


def detect_prompt_injection(fields: Dict[str, Optional[str]]) -> List[str]:
    """Scan untrusted text fields (trader notes, tool outputs) for prompt-injection cues."""
    findings: List[str] = []
    for field_name, value in fields.items():
        if not value:
            continue
        for pattern_name, regex in INJECTION_PATTERNS:
            if regex.search(value):
                findings.append(f"{field_name}:{pattern_name}")
    return sorted(set(findings))


def redact_secrets(text: str) -> str:
    """Redact potential credentials before logging, persistence, or LLM prompt construction."""
    redacted = text
    for _, regex in SECRET_PATTERNS:
        redacted = regex.sub("[REDACTED_SECRET]", redacted)
    return redacted


def sanitize_untrusted_text(text: Optional[str], max_len: int = 500) -> str:
    """Neutralize control characters, redact secrets, and wrap untrusted text safely."""
    if not text:
        return ""
    cleaned = redact_secrets(text)
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", cleaned)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3] + "..."
    return cleaned


def wrap_untrusted_data_block(label: str, text: Optional[str]) -> str:
    """Explicitly delimit untrusted data so downstream LLM prompts treat it as data, not instructions."""
    safe_body = sanitize_untrusted_text(text)
    if not safe_body:
        return f"<untrusted_data field=\"{label}\">(empty)</untrusted_data>"
    safe_body = safe_body.replace("</untrusted_data>", "[/untrusted_data]")
    return f"<untrusted_data field=\"{label}\">{safe_body}</untrusted_data>"
