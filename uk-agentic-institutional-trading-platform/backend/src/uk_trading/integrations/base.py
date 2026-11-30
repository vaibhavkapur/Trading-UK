"""Adapter base class and capability registry.

One small adapter per sibling project. Adapters translate between flagship
contracts and the sibling's own API; they never duplicate sibling business
logic. Python siblings are imported as normally installed packages (see
``scripts/install_siblings.py``); Rust tools use the bounded subprocess runner
and TypeScript MCP servers use the stdio MCP client.
"""

from __future__ import annotations

import importlib
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Optional, Type

import yaml

from uk_trading.config import Settings
from uk_trading.domain.errors import IntegrationFailure, ValidationFailure
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import (
    AdapterEvidence,
    CapabilityDescriptor,
    IntegrationStatus,
)

TRANSPORT_PYTHON = "python-import"
TRANSPORT_SUBPROCESS = "subprocess-json"
TRANSPORT_MCP = "mcp-stdio"


class IntegrationAdapter(ABC):
    """Base class for the 30 sibling adapters."""

    project_number: ClassVar[int]
    project_dir: ClassVar[str]
    capability: ClassVar[str]
    responsibility: ClassVar[str]
    language: ClassVar[str] = "python"
    transport: ClassVar[str] = TRANSPORT_PYTHON
    required_proof: ClassVar[str] = ""
    operations: ClassVar[List[str]] = []
    limitations: ClassVar[List[str]] = []
    # Adapters start as fixture-verified only once their contract tests pass;
    # "fixture-verified" never implies broker connectivity.
    status: ClassVar[IntegrationStatus] = IntegrationStatus.FIXTURE_VERIFIED

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    # -- helpers -----------------------------------------------------------

    @property
    def project_path(self) -> Path:
        return self.settings.sibling(self.project_dir)

    def fixture_path(self, *parts: str) -> Path:
        path = self.project_path.joinpath(*parts).resolve()
        if self.project_path not in path.parents and path != self.project_path:
            raise ValidationFailure("fixture path escapes the sibling project")
        if not path.exists():
            raise IntegrationFailure(
                f"{self.capability}: sibling fixture missing: {'/'.join(parts)}",
                details={"project": self.project_dir},
            )
        return path

    def describe(self) -> CapabilityDescriptor:
        return CapabilityDescriptor(
            project_number=self.project_number,
            project_dir=self.project_dir,
            capability=self.capability,
            responsibility=self.responsibility,
            language=self.language,
            transport=self.transport,
            status=self.status,
            operations=list(self.operations),
            limitations=list(self.limitations),
        )

    def evidence(
        self,
        *,
        invoked: List[str],
        summary: Dict[str, Any],
        status: Optional[IntegrationStatus] = None,
        limitations: Optional[List[str]] = None,
        blockers: Optional[List[str]] = None,
    ) -> AdapterEvidence:
        return AdapterEvidence(
            project_number=self.project_number,
            project_dir=self.project_dir,
            capability=self.capability,
            status=status or self.status,
            transport=self.transport,
            invoked=invoked,
            proof=self.required_proof,
            summary=summary,
            output_sha256=canonical_hash(summary),
            limitations=list(limitations if limitations is not None else self.limitations),
            blockers=list(blockers or []),
        )

    # -- contract ----------------------------------------------------------

    @abstractmethod
    def self_check(self) -> AdapterEvidence:
        """Run the plan's "required proof" against real sibling code.

        Must invoke the sibling (not a stub) on documented fixtures, verify a
        meaningful result, and return deterministic evidence. Raise
        ``IntegrationFailure`` when the sibling cannot be exercised.
        """


class CapabilityRegistry:
    """Loads ``configs/capability-registry.yaml`` and instantiates adapters."""

    def __init__(self, settings: Settings, entries: List[Dict[str, Any]]) -> None:
        self.settings = settings
        self._entries = sorted(entries, key=lambda e: int(e["number"]))
        self._instances: Dict[int, IntegrationAdapter] = {}
        numbers = [int(e["number"]) for e in self._entries]
        if len(numbers) != len(set(numbers)):
            raise ValidationFailure("duplicate project numbers in capability registry")

    @classmethod
    def load(cls, settings: Settings, path: Optional[Path] = None) -> "CapabilityRegistry":
        registry_path = path or (settings.configs / "capability-registry.yaml")
        data = yaml.safe_load(registry_path.read_text(encoding="utf-8")) or {}
        return cls(settings, list(data.get("projects", [])))

    @property
    def entries(self) -> List[Dict[str, Any]]:
        return list(self._entries)

    def entry(self, number: int) -> Dict[str, Any]:
        for entry in self._entries:
            if int(entry["number"]) == number:
                return entry
        raise ValidationFailure(f"project {number} is not in the capability registry")

    def adapter_class(self, number: int) -> Type[IntegrationAdapter]:
        entry = self.entry(number)
        module_name, _, class_name = str(entry["adapter"]).partition(":")
        try:
            module = importlib.import_module(module_name)
            adapter_cls = getattr(module, class_name)
        except (ImportError, AttributeError) as exc:
            raise IntegrationFailure(
                f"adapter for project {number} is not importable: {exc}",
                details={"adapter": entry["adapter"]},
            ) from exc
        if not issubclass(adapter_cls, IntegrationAdapter):
            raise IntegrationFailure(f"{entry['adapter']} is not an IntegrationAdapter")
        if adapter_cls.project_number != number or adapter_cls.project_dir != entry["dir"]:
            raise IntegrationFailure(
                f"registry/adapter mismatch for project {number}",
                details={"registry_dir": entry["dir"], "adapter_dir": adapter_cls.project_dir},
            )
        return adapter_cls

    def get(self, number: int) -> Any:
        """The adapter instance for a project.

        Typed ``Any`` on purpose: each adapter exposes capability-specific
        operations, and callers select them by capability name. The contract
        tests pin every operation's behaviour.
        """
        if number not in self._instances:
            self._instances[number] = self.adapter_class(number)(self.settings)
        return self._instances[number]

    def by_capability(self, capability: str) -> Any:
        for entry in self._entries:
            if entry["capability"] == capability:
                return self.get(int(entry["number"]))
        raise ValidationFailure(f"no adapter registered for capability {capability!r}")

    def describe_all(self) -> List[Dict[str, Any]]:
        """Descriptor per project; import failures surface as ``blocked``."""
        out: List[Dict[str, Any]] = []
        for entry in self._entries:
            number = int(entry["number"])
            try:
                descriptor = self.get(number).describe().model_dump(mode="json")
            except IntegrationFailure as exc:
                descriptor = {
                    "project_number": number,
                    "project_dir": entry["dir"],
                    "capability": entry["capability"],
                    "responsibility": entry.get("responsibility", ""),
                    "language": entry.get("language", "unknown"),
                    "transport": entry.get("transport", "unknown"),
                    "supported_modes": ["OFFLINE_SIMULATION"],
                    "status": IntegrationStatus.BLOCKED.value,
                    "operations": [],
                    "limitations": [exc.message],
                }
            out.append(descriptor)
        return out
