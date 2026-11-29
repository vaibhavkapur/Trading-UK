"""Safe configuration loading and safety-constraint validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


BLOCKED_LIVE_PORTS = frozenset({7496, 4001})
DEFAULT_PAPER_PORTS = frozenset({7497, 4002})


class ConfigurationError(ValueError):
    """Raised when engine configuration violates safety or schema constraints."""


@dataclass(frozen=True)
class SessionConfig:
    client_id: int = 101
    account_id: str = "DU000001"
    starting_order_id: int = 1000
    reconnect_max_attempts: int = 5
    reconnect_base_delay_seconds: float = 0.1
    reconnect_max_delay_seconds: float = 2.0


@dataclass(frozen=True)
class PacingConfig:
    max_messages_per_second: int = 45
    burst_capacity: int = 45
    max_market_data_lines: int = 100


@dataclass(frozen=True)
class MarketDataConfig:
    max_quote_age_seconds: float = 5.0
    max_spread_bps: Decimal = Decimal("250")
    require_entitlement: bool = True


@dataclass(frozen=True)
class RiskConfig:
    max_order_quantity: Decimal = Decimal("10000")
    max_order_notional_gbp: Decimal = Decimal("25000.00")
    max_position_notional_gbp: Decimal = Decimal("50000.00")
    max_open_orders: int = 20
    max_price_collar_bps: Decimal = Decimal("500")
    allow_short_selling: bool = False
    kill_switch_enabled: bool = False


@dataclass(frozen=True)
class FeeConfig:
    commission_rate_bps: Decimal = Decimal("5.0")
    min_commission_gbp: Decimal = Decimal("3.00")
    uk_stamp_duty_rate: Decimal = Decimal("0.005")


@dataclass(frozen=True)
class TwsPaperConfig:
    host: str = "127.0.0.1"
    port: int = 7497
    client_id: int = 101
    paper_only: bool = True
    allowed_ports: Tuple[int, ...] = (7497, 4002)
    account_prefix: str = "DU"


@dataclass(frozen=True)
class EngineConfig:
    config_version: str = "1.0.0-offline-sim"
    mode: str = "simulator"  # "simulator" | "tws_paper"
    base_currency: str = "GBP"
    initial_cash: Dict[str, Decimal] = field(
        default_factory=lambda: {
            "GBP": Decimal("100000.00"),
            "USD": Decimal("25000.00"),
            "EUR": Decimal("20000.00"),
        }
    )
    session: SessionConfig = field(default_factory=SessionConfig)
    pacing: PacingConfig = field(default_factory=PacingConfig)
    market_data: MarketDataConfig = field(default_factory=MarketDataConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    fees: FeeConfig = field(default_factory=FeeConfig)
    tws: TwsPaperConfig = field(default_factory=TwsPaperConfig)
    journal_path: str = ":memory:"
    contracts_path: Optional[str] = "fixtures/uk_contracts.json"
    quotes_path: Optional[str] = "fixtures/uk_quotes.json"
    replay_path: Optional[str] = "fixtures/replay_lse_session.jsonl"

    def validate(self) -> None:
        if self.mode not in ("simulator", "tws_paper"):
            raise ConfigurationError(f"Unsupported mode: {self.mode!r}; expected 'simulator' or 'tws_paper'.")
        if self.pacing.max_messages_per_second <= 0 or self.pacing.max_messages_per_second > 50:
            raise ConfigurationError(
                f"max_messages_per_second must be in (0, 50], got {self.pacing.max_messages_per_second}."
            )
        if self.market_data.max_quote_age_seconds <= 0:
            raise ConfigurationError("max_quote_age_seconds must be positive.")
        if self.risk.max_order_quantity <= 0 or self.risk.max_order_notional_gbp <= 0:
            raise ConfigurationError("Risk order limits must be positive.")
        if self.mode == "tws_paper":
            if not self.tws.paper_only:
                raise ConfigurationError("Live trading is prohibited; tws.paper_only must remain True.")
            if self.tws.port in BLOCKED_LIVE_PORTS:
                raise ConfigurationError(
                    f"Live IBKR port {self.tws.port} is strictly blocked. Use paper port 7497 or 4002."
                )
            if self.tws.port not in self.tws.allowed_ports:
                raise ConfigurationError(
                    f"Port {self.tws.port} is not in allowed paper ports {self.tws.allowed_ports}."
                )
            if not self.session.account_id.startswith(self.tws.account_prefix):
                raise ConfigurationError(
                    f"Paper account_id must start with {self.tws.account_prefix!r}; refusing non-paper account."
                )

    def safe_summary(self) -> Dict[str, Any]:
        """Return a log-safe config summary excluding any potential secrets."""
        return {
            "config_version": self.config_version,
            "mode": self.mode,
            "base_currency": self.base_currency,
            "client_id": self.session.client_id,
            "pacing_mps": self.pacing.max_messages_per_second,
            "max_quote_age_seconds": self.market_data.max_quote_age_seconds,
            "max_order_notional_gbp": str(self.risk.max_order_notional_gbp),
            "kill_switch_enabled": self.risk.kill_switch_enabled,
        }


def _resolve_relative(base_dir: Path, raw_path: Optional[str]) -> Optional[str]:
    if not raw_path or raw_path == ":memory:":
        return raw_path
    p = Path(raw_path)
    if p.is_absolute():
        return str(p)
    # Resolve relative to project root (parent of configs/) when available
    candidate = (base_dir / p).resolve()
    if candidate.exists():
        return str(candidate)
    alt = (base_dir.parent / p).resolve()
    if alt.exists():
        return str(alt)
    return str(candidate)


def load_config(path: str | Path, *, apply_env: bool = True) -> EngineConfig:
    """Load and validate an EngineConfig from a JSON file."""
    cfg_path = Path(path).resolve()
    with cfg_path.open("r", encoding="utf-8") as handle:
        raw: Dict[str, Any] = json.load(handle)

    base_dir = cfg_path.parent
    initial_cash = {
        k.upper(): Decimal(str(v))
        for k, v in raw.get("initial_cash", {"GBP": "100000.00"}).items()
    }

    s_raw = raw.get("session", {})
    p_raw = raw.get("pacing", {})
    m_raw = raw.get("market_data", {})
    r_raw = raw.get("risk", {})
    f_raw = raw.get("fees", {})
    t_raw = raw.get("tws", {})
    storage_raw = raw.get("storage", {})
    fixtures_raw = raw.get("fixtures", {})

    account_id = str(s_raw.get("account_id", "DU000001"))
    tws_host = str(t_raw.get("host", "127.0.0.1"))
    tws_port = int(t_raw.get("port", 7497))
    tws_client_id = int(t_raw.get("client_id", s_raw.get("client_id", 101)))

    if apply_env:
        account_id = os.environ.get("IB_PAPER_ACCOUNT_ID", account_id)
        tws_host = os.environ.get("IB_TWS_HOST", tws_host)
        if "IB_TWS_PORT" in os.environ:
            tws_port = int(os.environ["IB_TWS_PORT"])
        if "IB_TWS_CLIENT_ID" in os.environ:
            tws_client_id = int(os.environ["IB_TWS_CLIENT_ID"])

    config = EngineConfig(
        config_version=str(raw.get("config_version", "1.0.0")),
        mode=str(raw.get("mode", "simulator")),
        base_currency=str(raw.get("base_currency", "GBP")).upper(),
        initial_cash=initial_cash,
        session=SessionConfig(
            client_id=int(s_raw.get("client_id", tws_client_id)),
            account_id=account_id,
            starting_order_id=int(s_raw.get("starting_order_id", 1000)),
            reconnect_max_attempts=int(s_raw.get("reconnect_max_attempts", 5)),
            reconnect_base_delay_seconds=float(s_raw.get("reconnect_base_delay_seconds", 0.1)),
            reconnect_max_delay_seconds=float(s_raw.get("reconnect_max_delay_seconds", 2.0)),
        ),
        pacing=PacingConfig(
            max_messages_per_second=int(p_raw.get("max_messages_per_second", 45)),
            burst_capacity=int(p_raw.get("burst_capacity", 45)),
            max_market_data_lines=int(p_raw.get("max_market_data_lines", 100)),
        ),
        market_data=MarketDataConfig(
            max_quote_age_seconds=float(m_raw.get("max_quote_age_seconds", 5.0)),
            max_spread_bps=Decimal(str(m_raw.get("max_spread_bps", "250"))),
            require_entitlement=bool(m_raw.get("require_entitlement", True)),
        ),
        risk=RiskConfig(
            max_order_quantity=Decimal(str(r_raw.get("max_order_quantity", "10000"))),
            max_order_notional_gbp=Decimal(str(r_raw.get("max_order_notional_gbp", "25000.00"))),
            max_position_notional_gbp=Decimal(str(r_raw.get("max_position_notional_gbp", "50000.00"))),
            max_open_orders=int(r_raw.get("max_open_orders", 20)),
            max_price_collar_bps=Decimal(str(r_raw.get("max_price_collar_bps", "500"))),
            allow_short_selling=bool(r_raw.get("allow_short_selling", False)),
            kill_switch_enabled=bool(r_raw.get("kill_switch_enabled", False)),
        ),
        fees=FeeConfig(
            commission_rate_bps=Decimal(str(f_raw.get("commission_rate_bps", "5.0"))),
            min_commission_gbp=Decimal(str(f_raw.get("min_commission_gbp", "3.00"))),
            uk_stamp_duty_rate=Decimal(str(f_raw.get("uk_stamp_duty_rate", "0.005"))),
        ),
        tws=TwsPaperConfig(
            host=tws_host,
            port=tws_port,
            client_id=tws_client_id,
            paper_only=bool(t_raw.get("paper_only", True)),
            allowed_ports=tuple(int(p) for p in t_raw.get("allowed_ports", [7497, 4002])),
            account_prefix=str(t_raw.get("account_prefix", "DU")),
        ),
        journal_path=str(storage_raw.get("journal_path", ":memory:")),
        contracts_path=_resolve_relative(base_dir, fixtures_raw.get("contracts_path")),
        quotes_path=_resolve_relative(base_dir, fixtures_raw.get("quotes_path")),
        replay_path=_resolve_relative(base_dir, fixtures_raw.get("replay_path")),
    )
    config.validate()
    return config
