"""Optional discovery and safe demo-only bridge registry for sibling broker engines (Projects 1-5).

Projects 1-5 are strictly optional dependencies. The gateway runs completely offline using its
five self-contained fixture adapters by default and never enables live broker connections.
"""

from __future__ import annotations

from dataclasses import dataclass
import importlib.util
from typing import Dict, List

from ..domain.models import BrokerId


@dataclass(frozen=True)
class SiblingEngineProbe:
    broker: BrokerId
    module_name: str
    repository: str
    importable: bool
    recommended_mode: str

    def to_dict(self) -> Dict[str, object]:
        return {
            "broker": self.broker.value,
            "module_name": self.module_name,
            "repository": self.repository,
            "importable": self.importable,
            "recommended_mode": self.recommended_mode,
        }


SIBLING_ENGINE_MODULES: Dict[BrokerId, tuple[str, str]] = {
    BrokerId.IBKR: ("ib_engine", "interactive-brokers-trading-engine"),
    BrokerId.TRADING212: ("trading212_engine", "trading-212-trading-engine"),
    BrokerId.IG: ("ig_engine", "ig-algorithmic-trading-engine"),
    BrokerId.SAXO: ("saxo_engine", "saxo-multi-asset-trading-engine"),
    BrokerId.OANDA: ("oanda_engine", "oanda-forex-trading-engine"),
}


def discover_optional_sibling_engines() -> List[SiblingEngineProbe]:
    """Inspect whether optional sibling broker engine packages are importable in sys.path."""
    probes: List[SiblingEngineProbe] = []
    for broker, (mod_name, repo) in SIBLING_ENGINE_MODULES.items():
        found = importlib.util.find_spec(mod_name) is not None
        probes.append(
            SiblingEngineProbe(
                broker=broker,
                module_name=mod_name,
                repository=repo,
                importable=found,
                recommended_mode="demo_bridge" if found else "fixture",
            )
        )
    return probes
