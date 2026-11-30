"""Model-provider interface, output validation and bounded fallback.

The platform ships with a deterministic fixture planner and needs no model.
A provider, when configured, only ever *suggests* a typed output: the raw
suggestion is size-limited, schema-validated, checked against the instrument
master and the evidence actually gathered, and discarded in favour of the
deterministic result on any failure. Model output is never executed, never
trusted for identity or permissions, and never reaches the policy gate,
approval service or OMS except as an ordinary proposal that those services
validate independently.

No real model provider (OpenAI/Anthropic) is implemented in this release; the
``ScriptedProvider`` exists to evaluate the validation path, including hostile
and malformed outputs. Model generations are not reproducible, which is why
the *accepted typed output* is what gets persisted for replay.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Tuple

from pydantic import ValidationError

from uk_trading.agents.outputs import OUTPUT_MODELS, ROLE_OUTPUTS, AgentOutput, AgentRole
from uk_trading.domain.errors import IntegrationFailure, PlatformError, ValidationFailure

PROMPT_TEMPLATE_VERSION = "fixture-planner-v1"
MAX_MODEL_OUTPUT_BYTES = 128 * 1024


class ModelProvider:
    """Interface for an optional model. Implementations must not hold secrets in attributes that are logged."""

    name = "none"
    model = "none"
    version = "none"

    def complete(self, *, role: AgentRole, output_type: str, context: Dict[str, Any]) -> Any:
        raise NotImplementedError


class DeterministicFixtureProvider(ModelProvider):
    """Model-free mode: every role output comes from deterministic code."""

    name = "deterministic-fixture-planner"
    model = "none"
    version = PROMPT_TEMPLATE_VERSION

    def complete(self, *, role: AgentRole, output_type: str, context: Dict[str, Any]) -> Any:
        return None


class UnavailableProvider(ModelProvider):
    """A provider that is configured but down (used to test bounded failure)."""

    name = "unavailable-test-provider"
    model = "test"
    version = "0"

    def complete(self, *, role: AgentRole, output_type: str, context: Dict[str, Any]) -> Any:
        raise IntegrationFailure("model provider unavailable", details={"provider": self.name})


class ScriptedProvider(ModelProvider):
    """Returns pre-scripted raw outputs; used by the evaluation suite."""

    name = "scripted-eval-provider"
    model = "scripted"
    version = "1"

    def __init__(self, script: Dict[Tuple[str, str], Any]) -> None:
        self._script = dict(script)
        self.requests: List[Tuple[str, str]] = []

    def complete(self, *, role: AgentRole, output_type: str, context: Dict[str, Any]) -> Any:
        self.requests.append((role.value, output_type))
        value = self._script.get((role.value, output_type))
        return value(context) if callable(value) else value


@dataclass
class ValidationContext:
    known_instruments: FrozenSet[str]
    evidence_ids: FrozenSet[str] = frozenset()
    allowed_brokers: FrozenSet[str] = frozenset()
    allowed_venues: FrozenSet[str] = frozenset()


def _instrument_refs(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "instrument_id" and isinstance(item, str):
                yield item
            else:
                yield from _instrument_refs(item)
    elif isinstance(value, list):
        for item in value:
            yield from _instrument_refs(item)


def validate_model_output(raw: Any, *, role: AgentRole, output_type: str, context: ValidationContext) -> AgentOutput:
    """Turn an untrusted raw model output into a typed output or raise ``ValidationFailure``."""
    if output_type not in ROLE_OUTPUTS.get(role, ()):
        raise ValidationFailure(f"role {role.value} may not produce {output_type}",
                                details={"reason_code": "OUTPUT_TYPE_NOT_PERMITTED"})
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw).decode("utf-8", errors="replace")
    if isinstance(raw, str):
        if len(raw.encode("utf-8")) > MAX_MODEL_OUTPUT_BYTES:
            raise ValidationFailure("model output exceeds the size limit",
                                    details={"reason_code": "OUTPUT_TOO_LARGE"})
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValidationFailure("model output is not valid JSON",
                                    details={"reason_code": "MALFORMED_OUTPUT"}) from exc
    if not isinstance(raw, dict):
        raise ValidationFailure("model output is not an object", details={"reason_code": "MALFORMED_OUTPUT"})
    if len(json.dumps(raw, default=str).encode("utf-8")) > MAX_MODEL_OUTPUT_BYTES:
        raise ValidationFailure("model output exceeds the size limit", details={"reason_code": "OUTPUT_TOO_LARGE"})
    model = OUTPUT_MODELS[output_type]
    try:
        output = model.model_validate(raw)
    except ValidationError as exc:
        raise ValidationFailure(
            f"model output does not match the {output_type} schema",
            details={"reason_code": "SCHEMA_VIOLATION",
                     "errors": exc.errors(include_url=False, include_input=False)[:10]},
        ) from exc
    if output.role != role:
        raise ValidationFailure("model output claims a different role",
                                details={"reason_code": "ROLE_MISMATCH"})
    unknown = sorted(set(_instrument_refs(raw)) - context.known_instruments)
    if unknown:
        raise ValidationFailure(
            f"model output references instruments that are not in the instrument master: {unknown}",
            details={"reason_code": "UNKNOWN_INSTRUMENT", "instrument_ids": unknown},
        )
    ungrounded = sorted(set(output.evidence_ids) - context.evidence_ids)
    if ungrounded:
        raise ValidationFailure(
            "model output cites evidence that was never retrieved",
            details={"reason_code": "UNGROUNDED_EVIDENCE", "evidence_ids": ungrounded},
        )
    for attribute, allowed, code in (
        ("chosen_broker", context.allowed_brokers, "UNSUPPORTED_BROKER"),
        ("chosen_venue", context.allowed_venues, "UNSUPPORTED_VENUE"),
    ):
        chosen = getattr(output, attribute, None)
        if chosen is not None and allowed and chosen not in allowed:
            raise ValidationFailure(f"model output selects an unsupported {attribute.split('_')[1]}: {chosen}",
                                    details={"reason_code": code, "value": chosen})
    return output


@dataclass
class AgentRunRecord:
    role: str
    output_type: str
    provider: str
    model: str
    provider_version: str
    prompt_template_version: str
    source: str  # "deterministic" | "model"
    fallback_reason: Optional[str] = None
    fallback_details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "role": self.role,
            "output_type": self.output_type,
            "provider": self.provider,
            "model": self.model,
            "provider_version": self.provider_version,
            "prompt_template_version": self.prompt_template_version,
            "source": self.source,
            "fallback_reason": self.fallback_reason,
            "fallback_details": self.fallback_details,
        }


class AgentRunner:
    """Runs one role: model suggestion (validated) or deterministic fallback."""

    def __init__(self, provider: Optional[ModelProvider] = None) -> None:
        self.provider = provider or DeterministicFixtureProvider()
        self.records: List[AgentRunRecord] = []

    def run(
        self,
        *,
        role: AgentRole,
        output_type: str,
        deterministic: Callable[[], AgentOutput],
        model_context: Dict[str, Any],
        validation: ValidationContext,
    ) -> AgentOutput:
        record = AgentRunRecord(
            role=role.value, output_type=output_type, provider=self.provider.name, model=self.provider.model,
            provider_version=self.provider.version, prompt_template_version=PROMPT_TEMPLATE_VERSION,
            source="deterministic",
        )
        self.records.append(record)
        if isinstance(self.provider, DeterministicFixtureProvider):
            return deterministic()
        try:
            raw = self.provider.complete(role=role, output_type=output_type, context=model_context)
            if raw is None:
                record.fallback_reason = "NO_MODEL_OUTPUT"
                return deterministic()
            output = validate_model_output(raw, role=role, output_type=output_type, context=validation)
        except PlatformError as exc:
            # Bounded failure: reject the model output and use the deterministic result.
            record.fallback_reason = exc.details.get("reason_code", exc.code)
            record.fallback_details = {"code": exc.code, "message": exc.message}
            return deterministic()
        except Exception as exc:  # a provider bug must never escape as an unsafe action
            record.fallback_reason = "PROVIDER_ERROR"
            record.fallback_details = {"error": exc.__class__.__name__}
            return deterministic()
        record.source = "model"
        return output
