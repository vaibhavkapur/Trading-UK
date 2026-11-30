"""Runtime configuration.

The platform has exactly one execution mode: ``OFFLINE_SIMULATION``. There is
deliberately no live-mode switch; any other configured mode fails closed.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

from uk_trading.domain.errors import ModeViolation, ValidationFailure

OFFLINE_SIMULATION = "OFFLINE_SIMULATION"
SUPPORTED_MODES = frozenset({OFFLINE_SIMULATION})

# backend/src/uk_trading/config.py -> platform root is three levels above ``src``.
PLATFORM_ROOT = Path(__file__).resolve().parents[3]

SIBLING_MARKERS = ("unified-uk-broker-gateway", "global-multi-currency-portfolio-engine")


def _looks_like_trading_uk(path: Path) -> bool:
    return all((path / marker).is_dir() for marker in SIBLING_MARKERS)


def resolve_sibling_root(explicit: Optional[str] = None) -> Path:
    """Locate the Trading-UK checkout that holds the 30 sibling projects.

    Order: explicit argument, ``TRADING_UK_ROOT`` env var, the gitignored
    ``.trading-uk-root`` file written by ``make setup``, then the parent
    directory (the layout the plan targets: flagship as a sibling directory).
    """
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    env = os.environ.get("TRADING_UK_ROOT")
    if env:
        candidates.append(Path(env))
    pointer = PLATFORM_ROOT / ".trading-uk-root"
    if pointer.is_file():
        text = pointer.read_text(encoding="utf-8").strip()
        if text:
            candidates.append(Path(text))
    candidates.append(PLATFORM_ROOT.parent)
    for candidate in candidates:
        resolved = candidate.expanduser().resolve()
        if _looks_like_trading_uk(resolved):
            return resolved
    raise ValidationFailure(
        "Trading-UK sibling projects not found; set TRADING_UK_ROOT or run "
        "`make setup TRADING_UK_ROOT=/path/to/Trading-UK`",
        details={"checked": [str(c) for c in candidates]},
    )


@dataclass(frozen=True)
class Settings:
    mode: str = OFFLINE_SIMULATION
    platform_root: Path = PLATFORM_ROOT
    sibling_root: Optional[Path] = None
    database_url: str = ""
    scenario_id: str = "golden-2026-11-30"
    scenario_clock: datetime = datetime(2026, 11, 30, 9, 30, 0, tzinfo=timezone.utc)
    seed: int = 31
    base_currency: str = "GBP"
    quote_max_age_seconds: int = 300
    approval_ttl_seconds: int = 900
    proposal_ttl_seconds: int = 1800
    subprocess_timeout_seconds: float = 60.0
    subprocess_max_output_bytes: int = 8 * 1024 * 1024
    policy_path: Optional[Path] = None
    extra: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.mode not in SUPPORTED_MODES:
            raise ModeViolation(
                f"unsupported execution mode {self.mode!r}; only {OFFLINE_SIMULATION} exists",
                details={"mode": self.mode},
            )

    @property
    def siblings(self) -> Path:
        if self.sibling_root is None:
            raise ValidationFailure("sibling root is not configured")
        return self.sibling_root

    def sibling(self, project_dir: str) -> Path:
        path = (self.siblings / project_dir).resolve()
        if path.parent != self.siblings or not path.is_dir():
            raise ValidationFailure(f"unknown sibling project {project_dir!r}")
        return path

    @property
    def fixtures(self) -> Path:
        return self.platform_root / "fixtures"

    @property
    def configs(self) -> Path:
        return self.platform_root / "configs"

    @property
    def reports(self) -> Path:
        return self.platform_root / "reports"

    @property
    def policy_file(self) -> Path:
        return self.policy_path or (self.configs / "policy.example.yaml")


def load_settings(
    *,
    database_url: Optional[str] = None,
    sibling_root: Optional[str] = None,
    config_file: Optional[Path] = None,
    require_siblings: bool = True,
    **overrides: Any,
) -> Settings:
    """Build settings from ``configs/offline.yaml`` plus environment overrides."""
    path = config_file or (PLATFORM_ROOT / "configs" / "offline.yaml")
    raw: Dict[str, Any] = {}
    if path.is_file():
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    mode = os.environ.get("UKT_MODE", raw.get("mode", OFFLINE_SIMULATION))
    db_url = (
        database_url
        or os.environ.get("UKT_DATABASE_URL")
        or raw.get("database_url")
        or f"sqlite:///{PLATFORM_ROOT / 'var' / 'uk_trading.sqlite3'}"
    )
    clock = raw.get("scenario_clock")
    kwargs: Dict[str, Any] = {"mode": mode, "database_url": db_url}
    if clock:
        parsed = datetime.fromisoformat(str(clock).replace("Z", "+00:00"))
        kwargs["scenario_clock"] = parsed.astimezone(timezone.utc)
    for key in (
        "scenario_id",
        "seed",
        "base_currency",
        "quote_max_age_seconds",
        "approval_ttl_seconds",
        "proposal_ttl_seconds",
        "subprocess_timeout_seconds",
        "subprocess_max_output_bytes",
    ):
        if key in raw:
            kwargs[key] = raw[key]
    try:
        kwargs["sibling_root"] = resolve_sibling_root(sibling_root)
    except ValidationFailure:
        if require_siblings:
            raise
        kwargs["sibling_root"] = None
    kwargs.update(overrides)
    return Settings(**kwargs)


@lru_cache(maxsize=1)
def default_settings() -> Settings:
    return load_settings()
