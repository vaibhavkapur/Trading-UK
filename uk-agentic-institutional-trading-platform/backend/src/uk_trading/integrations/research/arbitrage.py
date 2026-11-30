"""Project 19 adapter: European cross-exchange arbitrage simulator (Rust).

The sibling is a standalone, zero-dependency Rust binary (``eu-arb-sim``). This
adapter only *translates*: it validates flagship inputs, writes a derived copy
of the sibling's own offline config into a temp directory (the CLI takes its
seed and fee schedule from a config file, not from flags), runs the binary
through :func:`uk_trading.integrations.process.run_bounded` with a fixed argv,
and parses the JSON report the binary writes. No simulation logic lives here.

Everything is synthetic and offline. Cross-venue theoretical spreads reported
by the simulator are simulation outputs, never executable profit.
"""

from __future__ import annotations

import json
import tempfile
from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, ClassVar, Optional, Sequence, Union

from uk_trading.domain.errors import CapabilityUnsupported, IntegrationFailure, ValidationFailure
from uk_trading.domain.hashing import canonical_hash, file_sha256, to_canonical
from uk_trading.domain.models import AdapterEvidence
from uk_trading.integrations.base import TRANSPORT_SUBPROCESS, IntegrationAdapter
from uk_trading.integrations.process import run_bounded

DecimalLike = Union[Decimal, str, int]

DISCLAIMER = (
    "Cross-venue theoretical spreads, expected and realized PnL figures in this result are "
    "outputs of an offline discrete-event simulation on 100% synthetic order-book fixtures. "
    "They are not executable profit, not expected live trading returns and not investment advice."
)

CONFIG_RELPATH = "configs/default_sim.json"
METADATA_RELPATH = "fixtures/metadata.json"
SCENARIOS: dict[str, str] = {
    "xlon_xams_dual_listing": "fixtures/xlon_xams_dual_listing.ndjson",
    "xetr_chix_fragmented": "fixtures/xetr_chix_fragmented.ndjson",
}
DEFAULT_SWEEP_LATENCIES_US: tuple[int, ...] = (0, 50, 150, 350, 750, 1500, 3000, 5000)
DEFAULT_FEE_MULTIPLIERS: tuple[str, ...] = ("0", "1", "2")

# Defaults for the uniform latency model are the sibling's own built-in fallback
# latency profile (src/io/config.rs: 250 us one-way, 30 us jitter half-range).
DEFAULT_ONE_WAY_LATENCY_US = 250
DEFAULT_JITTER_US = 30
MAX_ONE_WAY_LATENCY_US = 100_000  # 100 ms one-way; far beyond the sibling's documented 0-5000 us sweep
MAX_JITTER_US = 10_000
MAX_SWEEP_POINTS = 32
MAX_FEE_MULTIPLIER = Decimal("10")
MAX_FEE_MULTIPLIERS = 8
MAX_BUY_TAX_BPS = Decimal("100")
MAX_SEED = 2**63 - 1
MAX_TIMEOUT_SECONDS = 900.0

_BPS_QUANTUM = Decimal("0.01")  # the sibling stores bps in hundredths of a basis point
_EUR_QUANTUM = Decimal("0.000001")  # the sibling's Fixed6 scale
_SCALED_BPS_FIELDS = ("taker_fee_bps", "maker_fee_bps", "settlement_transfer_bps")
_SCALED_EUR_FIELDS = ("fixed_clearing_fee_eur",)
_WALL_CLOCK_FIELDS = ("wall_time_ns", "events_per_sec")
_EUR_FIELDS = (
    "expected_gross_pnl_eur",
    "expected_net_pnl_eur",
    "realized_net_pnl_eur",
    "total_fees_eur",
    "total_fx_cost_eur",
    "total_unwind_cost_eur",
    "max_drawdown_eur",
)
_COUNT_FIELDS = (
    "feed_records_ingested",
    "total_events_processed",
    "sequence_gaps_detected",
    "snapshot_recoveries",
    "stale_quote_rejections",
    "invalid_book_rejections",
    "positive_headline_negative_net_count",
    "opportunities_detected",
    "attempts_submitted",
    "attempts_hedged_complete",
    "attempts_both_unfilled",
    "one_leg_events",
    "successful_recoveries",
    "escalated_recoveries",
    "risk_limit_blocks",
    "reconciliation_blocks",
    "ending_abs_inventory_shares",
)
_GRID_FIELDS = (
    "opportunities_detected",
    "attempts_submitted",
    "attempts_hedged_complete",
    "one_leg_events",
    "kill_switch_triggered",
    "expected_gross_pnl_eur",
    "expected_net_pnl_eur",
    "realized_net_pnl_eur",
    "total_fees_eur",
    "total_fx_cost_eur",
    "total_unwind_cost_eur",
    "max_drawdown_eur",
)

ASSUMPTIONS: list[str] = [
    "All *_eur values are EUR (the sibling's reporting currency) parsed as exact 6-decimal-place "
    "Decimals from the sibling JSON report; the sibling formats its Fixed6 (10^-6) amounts through "
    "f64, so treat them as accurate to 1e-6 EUR.",
    "XLON prices are quoted in GBX (pence), XAMS/XETR/CHIX in EUR; GBP/EUR FX comes from the "
    "fixture's own fx records (mid = EUR per 1 GBP) with the fixture's FX half-spread.",
    "Uniform latency model (default): the sibling's uniform one-way override (`sweep` command) "
    "sets market-data, order and ack latency on every venue to one_way_latency_us, and the temp "
    "config sets every venue's jitter half-range to jitter_us; matching-engine time stays per "
    "venue as configured. Defaults (250 us, 30 us) are the sibling's built-in fallback profile.",
    "Venue-profile model (one_way_latency_us=None and jitter_us=None): the per-venue latency "
    "profiles of the sibling config are replayed unchanged (`demo` command); only available for "
    "single-currency scenarios because the sibling delays FX updates with a hash-order-dependent "
    "venue profile, which is not reproducible across processes.",
    "fee_multiplier scales each venue's taker_fee_bps, maker_fee_bps (rebates included), "
    "settlement_transfer_bps (rounded half-even to 0.01 bp) and fixed_clearing_fee_eur (rounded "
    "to 1e-6 EUR) in a temp copy of the sibling config; the effective schedule is echoed in "
    "parameters.venue_fees. buy_tax_bps is only changed by xlon_buy_tax_bps.",
    "The sibling default assumes a recognised market maker exempt from UK SDRT "
    "(XLON buy_tax_bps = 0.00); pass xlon_buy_tax_bps='50.00' for a non-exempt buyer.",
    "Simulated order round-trip latency statistics (order_rtt_ns) are simulation-clock values in "
    "nanoseconds; mean_ns is a float (2 dp). Wall-clock fields from the sibling report "
    "(wall_time_ns, events_per_sec) are dropped so the result is deterministic.",
]


def _sibling_revision(sibling_root: Path) -> str:
    """Trading-UK HEAD commit read from .git with pathlib only (no subprocess)."""
    git_dir = sibling_root / ".git"
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref:"):
            return head or "unknown"
        ref = head.split(":", 1)[1].strip()
        ref_file = git_dir / ref
        if ref_file.is_file():
            return ref_file.read_text(encoding="utf-8").strip() or "unknown"
        packed = git_dir / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                if line.endswith(" " + ref):
                    return line.split(" ", 1)[0]
    except OSError:
        pass
    return "unknown"


def _ns_to_iso(ts_ns: int) -> str:
    seconds, nanos = divmod(int(ts_ns), 1_000_000_000)
    stamp = datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    return f"{stamp}.{nanos:09d}Z"


def _to_decimal(name: str, value: Any) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float) or not isinstance(value, (Decimal, str, int)):
        raise ValidationFailure(
            f"{name} must be a Decimal, int or decimal string (floats are not accepted)",
            details={name: repr(value)},
        )
    try:
        parsed = Decimal(value) if not isinstance(value, Decimal) else value
    except InvalidOperation as exc:
        raise ValidationFailure(f"{name} is not a decimal number", details={name: repr(value)}) from exc
    if not parsed.is_finite():
        raise ValidationFailure(f"{name} must be finite", details={name: str(value)})
    return parsed


def _plain(value: Decimal, quantum: Decimal) -> str:
    return format(value.quantize(quantum, rounding=ROUND_HALF_EVEN), "f")


class ArbitrageSimulatorAdapter(IntegrationAdapter):
    project_number = 19
    project_dir = "european-cross-exchange-arbitrage-simulator"
    capability = "ArbitrageSimulatorAdapter"
    responsibility = "Fragmented-market latency simulation"
    language = "rust"
    transport = TRANSPORT_SUBPROCESS
    required_proof = "reproducible venue/latency sensitivity report"
    operations = ["run_simulation", "sensitivity_report"]
    limitations = [
        "Offline simulation on the sibling's two synthetic L2 fixtures only (XLON/XAMS dual listing, "
        "XETR/CHIX fragmented); flagship instruments, quotes and snapshots cannot be injected, so "
        "results carry the fixture clock and dataset hash instead.",
        "Cross-venue theoretical spreads and PnL are simulation outputs, not executable profit; "
        "nothing in this adapter can route or place an order.",
        "Sibling defect (not fixed here): the binary picks the latency profile used to delay FX "
        "updates from a randomly ordered HashMap, so replays of the cross-currency XLON/XAMS "
        "fixture with the sibling's own per-venue config differ between processes (4 distinct "
        "reports observed in 300 runs of the documented demo). The adapter therefore rejects the "
        "venue-profile latency model for that scenario with CapabilityUnsupported and uses a "
        "uniform one-way latency plus uniform jitter, which is reproducible.",
        "Latency sensitivity uses the sibling's uniform one-way override; per-venue latency "
        "overrides are not exposed. Fee sensitivity is a uniform multiplier on the configured "
        "venue fee schedule plus an optional XLON buy-tax (SDRT) setting.",
        "The sibling's break-even interpolation lives in a non-importable script "
        "(scripts/analyze_sweep.py) and is not invoked; the report states the first swept latency "
        "with non-positive realized net PnL instead of an interpolated break-even.",
        "Queue erosion and adverse selection are the sibling's parametric approximations; "
        "settlement realignment is a linear bps fee, not an explicit T+1/T+2 model.",
    ]

    binary_relpath: ClassVar[tuple[str, ...]] = ("target", "release", "eu-arb-sim")

    # -- paths ---------------------------------------------------------------

    @property
    def binary_path(self) -> Path:
        return self.project_path.joinpath(*self.binary_relpath)

    def _require_binary(self) -> Path:
        binary = self.binary_path
        if not binary.is_file():
            raise IntegrationFailure(
                f"{self.capability}: Rust binary {'/'.join(self.binary_relpath)} is missing; "
                "run `make setup` to build the sibling tools",
                details={"project": self.project_dir, "binary": "/".join(self.binary_relpath)},
            )
        return binary

    # -- validation (always before spawning) ---------------------------------

    @staticmethod
    def _validate_scenario(scenario: Any) -> str:
        if not isinstance(scenario, str) or scenario not in SCENARIOS:
            raise ValidationFailure(
                "unknown arbitrage scenario",
                details={"scenario": repr(scenario), "supported": sorted(SCENARIOS)},
            )
        return scenario

    @staticmethod
    def _validate_latency(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationFailure(
                "one-way latency must be an integer number of microseconds",
                details={"one_way_latency_us": repr(value)},
            )
        if value < 0 or value > MAX_ONE_WAY_LATENCY_US:
            raise ValidationFailure(
                f"one-way latency must be within [0, {MAX_ONE_WAY_LATENCY_US}] microseconds",
                details={"one_way_latency_us": value},
            )
        return value

    @staticmethod
    def _validate_jitter(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationFailure(
                "jitter must be an integer number of microseconds", details={"jitter_us": repr(value)}
            )
        if value < 0 or value > MAX_JITTER_US:
            raise ValidationFailure(
                f"jitter must be within [0, {MAX_JITTER_US}] microseconds", details={"jitter_us": value}
            )
        return value

    @staticmethod
    def _validate_fee_multiplier(value: Any) -> Decimal:
        parsed = _to_decimal("fee_multiplier", value)
        if parsed < 0 or parsed > MAX_FEE_MULTIPLIER:
            raise ValidationFailure(
                f"fee_multiplier must be within [0, {MAX_FEE_MULTIPLIER}]",
                details={"fee_multiplier": str(parsed)},
            )
        if parsed != parsed.quantize(Decimal("0.0001")):
            raise ValidationFailure(
                "fee_multiplier supports at most 4 decimal places",
                details={"fee_multiplier": str(parsed)},
            )
        return parsed

    @staticmethod
    def _validate_buy_tax(value: Any) -> Decimal:
        parsed = _to_decimal("xlon_buy_tax_bps", value)
        if parsed < 0 or parsed > MAX_BUY_TAX_BPS:
            raise ValidationFailure(
                f"xlon_buy_tax_bps must be within [0, {MAX_BUY_TAX_BPS}] basis points",
                details={"xlon_buy_tax_bps": str(parsed)},
            )
        if parsed != parsed.quantize(_BPS_QUANTUM):
            raise ValidationFailure(
                "xlon_buy_tax_bps supports at most 2 decimal places (hundredths of a basis point)",
                details={"xlon_buy_tax_bps": str(parsed)},
            )
        return parsed

    @staticmethod
    def _validate_seed(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationFailure("seed must be an integer", details={"seed": repr(value)})
        if value < 1 or value > MAX_SEED:
            raise ValidationFailure(f"seed must be within [1, {MAX_SEED}]", details={"seed": value})
        return value

    def _validate_timeout(self, value: Optional[float]) -> float:
        if value is None:
            return float(self.settings.subprocess_timeout_seconds)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValidationFailure("timeout_seconds must be a number", details={"timeout_seconds": repr(value)})
        timeout = float(value)
        if not (0.0 < timeout <= MAX_TIMEOUT_SECONDS):
            raise ValidationFailure(
                f"timeout_seconds must be within (0, {MAX_TIMEOUT_SECONDS}]",
                details={"timeout_seconds": repr(value)},
            )
        return timeout

    # -- sibling inputs (read-only) -------------------------------------------

    def _dataset(self, scenarios: Sequence[str]) -> tuple[str, dict[str, str]]:
        relpaths = [CONFIG_RELPATH, METADATA_RELPATH] + [SCENARIOS[name] for name in scenarios]
        files = {rel: file_sha256(self.fixture_path(*rel.split("/"))) for rel in sorted(set(relpaths))}
        return canonical_hash(files), files

    def _load_base_config(self) -> dict[str, Any]:
        path = self.fixture_path(*CONFIG_RELPATH.split("/"))
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise IntegrationFailure(
                f"{self.capability}: sibling config {CONFIG_RELPATH} is unreadable",
                details={"error": str(exc)},
            ) from exc
        if not isinstance(config, dict) or config.get("mode") != "offline_simulation":
            raise IntegrationFailure(
                f"{self.capability}: sibling config is not an offline_simulation config",
                details={"mode": str(config.get("mode")) if isinstance(config, dict) else "n/a"},
            )
        return config

    def _fixture_clock(self, scenario: str) -> dict[str, Any]:
        """Fixture metadata and first/last event time, read straight from the sibling files."""
        relpath = SCENARIOS[scenario]
        try:
            metadata = json.loads(self.fixture_path(*METADATA_RELPATH.split("/")).read_text(encoding="utf-8"))
            stamps: list[int] = []
            fx_records = 0
            with self.fixture_path(*relpath.split("/")).open("r", encoding="utf-8") as handle:
                for line in handle:
                    if line.strip():
                        record = json.loads(line)
                        stamps.append(int(record["ts_ns"]))
                        fx_records += 1 if record.get("type") == "fx" else 0
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise IntegrationFailure(
                f"{self.capability}: sibling fixture {relpath} is malformed",
                details={"error": str(exc)},
            ) from exc
        entry = next((item for item in metadata.get("files", []) if item.get("path") == relpath), None)
        if entry is None or not stamps:
            raise IntegrationFailure(
                f"{self.capability}: fixture {relpath} is empty or not described in {METADATA_RELPATH}"
            )
        return {
            "fixture": relpath,
            "as_of_utc": metadata.get("as_of_utc"),
            "first_event_utc": _ns_to_iso(min(stamps)),
            "last_event_utc": _ns_to_iso(max(stamps)),
            "feed_records": len(stamps),
            "fx_records": fx_records,
            "isin": entry.get("isin"),
            "venues": list(entry.get("venues", [])),
            "quote_currencies": list(entry.get("currencies", [])),
            "dataset_version": metadata.get("dataset_version"),
            "licence": metadata.get("licence"),
            "synthetic": True,
        }

    @staticmethod
    def _derive_config(
        base: dict[str, Any],
        *,
        seed: int,
        fee_multiplier: Decimal,
        xlon_buy_tax_bps: Optional[Decimal],
        jitter_us: Optional[int],
    ) -> dict[str, Any]:
        """Copy of the sibling config with seed / fee / jitter inputs replaced (inputs only)."""
        derived = json.loads(json.dumps(base))
        derived["seed"] = seed
        try:
            if jitter_us is not None:
                for profile in derived["execution"]["venue_latencies"]:
                    profile["jitter_us"] = jitter_us
            for schedule in derived["venue_fees"]:
                for key in _SCALED_BPS_FIELDS:
                    schedule[key] = _plain(Decimal(str(schedule[key])) * fee_multiplier, _BPS_QUANTUM)
                for key in _SCALED_EUR_FIELDS:
                    schedule[key] = _plain(Decimal(str(schedule[key])) * fee_multiplier, _EUR_QUANTUM)
                if xlon_buy_tax_bps is not None and schedule["mic"] == "XLON":
                    schedule["buy_tax_bps"] = _plain(xlon_buy_tax_bps, _BPS_QUANTUM)
                schedule["buy_tax_bps"] = _plain(Decimal(str(schedule["buy_tax_bps"])), _BPS_QUANTUM)
        except (KeyError, TypeError, InvalidOperation) as exc:
            raise IntegrationFailure(
                "sibling config has an unexpected shape", details={"error": str(exc)}
            ) from exc
        return derived

    @staticmethod
    def _config_parameters(derived: dict[str, Any]) -> dict[str, Any]:
        execution = derived.get("execution", {})
        return {
            "config_version": derived.get("config_version"),
            "reporting_currency": derived.get("reporting_currency"),
            "venue_fees": [dict(schedule) for schedule in derived.get("venue_fees", [])],
            "detector": dict(derived.get("detector", {})),
            "risk": dict(derived.get("risk", {})),
            "queue_erosion_pct_per_ms": execution.get("queue_erosion_pct_per_ms"),
            "adverse_selection_bps_per_ms": execution.get("adverse_selection_bps_per_ms"),
            "venue_reject_probability": execution.get("venue_reject_probability"),
            "venue_latencies": [dict(profile) for profile in execution.get("venue_latencies", [])],
        }

    # -- sibling invocation ---------------------------------------------------

    def _invoke(
        self,
        *,
        command: str,
        scenario: str,
        derived_config: dict[str, Any],
        latencies_us: Optional[Sequence[int]],
        timeout: float,
    ) -> Any:
        """One bounded run of the Rust binary; returns the parsed ``--out-json`` document."""
        binary = self._require_binary()
        fixture_rel = SCENARIOS[scenario]
        self.fixture_path(*fixture_rel.split("/"))
        with tempfile.TemporaryDirectory(prefix="ukt-eu-arb-") as tmp:
            tmp_dir = Path(tmp)
            config_path = tmp_dir / "config.json"
            out_path = tmp_dir / "report.json"
            config_path.write_text(json.dumps(derived_config, indent=2, sort_keys=True), encoding="utf-8")
            argv = [str(binary), command, "--config", str(config_path), "--fixture", fixture_rel]
            if latencies_us is not None:
                argv += ["--latencies-us", ",".join(str(int(value)) for value in latencies_us)]
            argv += ["--out-json", str(out_path)]
            run_bounded(
                argv,
                cwd=self.project_path,
                allowed_root=self.project_path,
                timeout_seconds=timeout,
                max_output_bytes=self.settings.subprocess_max_output_bytes,
            )
            if not out_path.is_file():
                raise IntegrationFailure(
                    f"{self.capability}: eu-arb-sim {command} did not write its JSON report",
                    details={"command": command},
                )
            try:
                return json.loads(out_path.read_text(encoding="utf-8"), parse_float=Decimal)
            except (OSError, json.JSONDecodeError) as exc:
                raise IntegrationFailure(
                    f"{self.capability}: eu-arb-sim {command} wrote malformed JSON",
                    details={"command": command, "error": str(exc)},
                ) from exc

    @staticmethod
    def _argv_template(command: str, scenario: str, latencies_us: Optional[Sequence[int]]) -> list[str]:
        argv = ["target/release/eu-arb-sim", command, "--config", "<tmp>/config.json", "--fixture", SCENARIOS[scenario]]
        if latencies_us is not None:
            argv += ["--latencies-us", ",".join(str(int(value)) for value in latencies_us)]
        return argv + ["--out-json", "<tmp>/report.json"]

    def _normalise_report(self, raw: Any, *, scenario: str, seed: int) -> dict[str, Any]:
        """Check the sibling report shape and strip wall-clock fields."""
        if not isinstance(raw, dict):
            raise IntegrationFailure(f"{self.capability}: sibling report is not a JSON object")
        report = {key: value for key, value in raw.items() if key not in _WALL_CLOCK_FIELDS}
        missing = [
            key
            for key in _EUR_FIELDS + _COUNT_FIELDS + ("kill_switch_triggered", "order_rtt_ns", "seed", "fixture")
            if key not in report
        ]
        if missing:
            raise IntegrationFailure(
                f"{self.capability}: sibling report is missing fields", details={"missing": missing}
            )
        if report["seed"] != seed or report["fixture"] != SCENARIOS[scenario]:
            raise IntegrationFailure(
                f"{self.capability}: sibling report does not echo the requested seed/fixture",
                details={"seed": str(report["seed"]), "fixture": str(report["fixture"])},
            )
        for key in _EUR_FIELDS:
            value = report[key]
            if isinstance(value, bool) or not isinstance(value, (Decimal, int)):
                raise IntegrationFailure(f"{self.capability}: {key} is not numeric in the sibling report")
            report[key] = Decimal(value).quantize(_EUR_QUANTUM)
        for key in _COUNT_FIELDS:
            if isinstance(report[key], bool) or not isinstance(report[key], int):
                raise IntegrationFailure(f"{self.capability}: {key} is not an integer in the sibling report")
        if not isinstance(report["kill_switch_triggered"], bool) or not isinstance(report["order_rtt_ns"], dict):
            raise IntegrationFailure(f"{self.capability}: sibling report has an unexpected shape")
        report["order_rtt_ns"] = {
            key: (float(value) if isinstance(value, Decimal) else value)
            for key, value in report["order_rtt_ns"].items()
        }
        return report

    # -- operations -----------------------------------------------------------

    def run_simulation(
        self,
        scenario: str = "xlon_xams_dual_listing",
        *,
        one_way_latency_us: Optional[int] = DEFAULT_ONE_WAY_LATENCY_US,
        jitter_us: Optional[int] = DEFAULT_JITTER_US,
        fee_multiplier: DecimalLike = "1",
        xlon_buy_tax_bps: Optional[DecimalLike] = None,
        seed: Optional[int] = None,
        timeout_seconds: Optional[float] = None,
    ) -> dict[str, Any]:
        """Replay one synthetic two-venue fixture through the Rust simulator.

        Two integers select the uniform latency model (``sweep`` with a single
        point: uniform one-way latency and uniform jitter on every venue).
        ``one_way_latency_us=None`` together with ``jitter_us=None`` replays the
        per-venue profiles of the sibling config (``demo``), which is only
        reproducible - and therefore only supported - for single-currency
        scenarios. All inputs are validated before anything is spawned.
        """
        scenario = self._validate_scenario(scenario)
        if (one_way_latency_us is None) != (jitter_us is None):
            raise ValidationFailure(
                "pass both one_way_latency_us and jitter_us (uniform latency model) or neither "
                "(sibling per-venue profile)",
                details={"one_way_latency_us": repr(one_way_latency_us), "jitter_us": repr(jitter_us)},
            )
        latency = None if one_way_latency_us is None else self._validate_latency(one_way_latency_us)
        jitter = None if jitter_us is None else self._validate_jitter(jitter_us)
        multiplier = self._validate_fee_multiplier(fee_multiplier)
        buy_tax = None if xlon_buy_tax_bps is None else self._validate_buy_tax(xlon_buy_tax_bps)
        if seed is not None:
            seed = self._validate_seed(seed)
        timeout = self._validate_timeout(timeout_seconds)

        fixture_clock = self._fixture_clock(scenario)
        if latency is None and fixture_clock["fx_records"] > 0:
            raise CapabilityUnsupported(
                f"{self.capability}: the venue-profile latency model is not reproducible for the "
                f"cross-currency scenario {scenario!r} (the sibling delays FX updates with a "
                "hash-order-dependent venue profile); pass one_way_latency_us and jitter_us",
                details={"scenario": scenario, "fx_records": fixture_clock["fx_records"]},
            )
        base = self._load_base_config()
        effective_seed = self._validate_seed(base.get("seed")) if seed is None else seed
        derived = self._derive_config(
            base, seed=effective_seed, fee_multiplier=multiplier, xlon_buy_tax_bps=buy_tax, jitter_us=jitter
        )
        dataset_hash, dataset_files = self._dataset([scenario])

        if latency is None:
            command = "demo"
            raw = self._invoke(
                command=command, scenario=scenario, derived_config=derived, latencies_us=None, timeout=timeout
            )
            argv = self._argv_template(command, scenario, None)
        else:
            command = "sweep"
            document = self._invoke(
                command=command, scenario=scenario, derived_config=derived, latencies_us=[latency], timeout=timeout
            )
            points = document.get("points") if isinstance(document, dict) else None
            if not isinstance(points, list) or len(points) != 1 or points[0].get("one_way_latency_us") != latency:
                raise IntegrationFailure(f"{self.capability}: sweep output does not match the requested latency")
            raw = points[0].get("report")
            argv = self._argv_template(command, scenario, [latency])
        results = self._normalise_report(raw, scenario=scenario, seed=effective_seed)

        parameters: dict[str, Any] = {
            "scenario": scenario,
            "command": command,
            "one_way_latency_us": latency,
            "jitter_us": jitter,
            "latency_model": "venue-profile" if latency is None else "uniform",
            "fee_multiplier": format(multiplier, "f"),
            "xlon_buy_tax_bps": None if buy_tax is None else _plain(buy_tax, _BPS_QUANTUM),
        }
        parameters.update(self._config_parameters(derived))
        return {
            "project": self.project_dir,
            "mode": "OFFLINE_SIMULATION",
            "scenario": scenario,
            "argv": argv,
            "parameters": parameters,
            "seed": effective_seed,
            "dataset_hash": dataset_hash,
            "dataset_files": dataset_files,
            "code_revision": _sibling_revision(self.settings.siblings),
            "fixture_clock": fixture_clock,
            "reporting_currency": derived.get("reporting_currency"),
            "results": results,
            "disclaimer": DISCLAIMER,
            "assumptions": list(ASSUMPTIONS),
            "limitations": list(self.limitations),
            "fingerprint": canonical_hash(
                {"dataset_hash": dataset_hash, "parameters": parameters, "seed": effective_seed, "results": results}
            ),
        }

    def sensitivity_report(
        self,
        scenarios: Optional[Sequence[str]] = None,
        *,
        latencies_us: Sequence[int] = DEFAULT_SWEEP_LATENCIES_US,
        jitter_us: int = DEFAULT_JITTER_US,
        fee_multipliers: Sequence[DecimalLike] = DEFAULT_FEE_MULTIPLIERS,
        xlon_buy_tax_bps: Optional[DecimalLike] = None,
        seed: Optional[int] = None,
        timeout_seconds: Optional[float] = None,
    ) -> dict[str, Any]:
        """Venue-pair x fee x latency grid from the sibling's ``sweep`` command.

        One bounded ``sweep`` run per (scenario, fee multiplier) under the
        uniform latency model; every run uses the same seed and the same
        uniform jitter, so the report is reproducible.
        """
        names = sorted(SCENARIOS) if scenarios is None else list(scenarios)
        if isinstance(scenarios, str) or not names:
            raise ValidationFailure("scenarios must be a non-empty list of scenario names")
        names = [self._validate_scenario(name) for name in names]
        if len(set(names)) != len(names):
            raise ValidationFailure("duplicate scenario in sensitivity request", details={"scenarios": names})
        if isinstance(latencies_us, (str, bytes)) or not 1 <= len(latencies_us) <= MAX_SWEEP_POINTS:
            raise ValidationFailure(f"latencies_us must contain between 1 and {MAX_SWEEP_POINTS} values")
        latencies = [self._validate_latency(value) for value in latencies_us]
        if latencies != sorted(set(latencies)):
            raise ValidationFailure(
                "latencies_us must be strictly increasing", details={"latencies_us": latencies}
            )
        jitter = self._validate_jitter(jitter_us)
        if isinstance(fee_multipliers, (str, bytes)) or not 1 <= len(fee_multipliers) <= MAX_FEE_MULTIPLIERS:
            raise ValidationFailure(f"fee_multipliers must contain between 1 and {MAX_FEE_MULTIPLIERS} values")
        multipliers = [self._validate_fee_multiplier(value) for value in fee_multipliers]
        if multipliers != sorted(set(multipliers)):
            raise ValidationFailure(
                "fee_multipliers must be strictly increasing",
                details={"fee_multipliers": [format(m, "f") for m in multipliers]},
            )
        buy_tax = None if xlon_buy_tax_bps is None else self._validate_buy_tax(xlon_buy_tax_bps)
        if seed is not None:
            seed = self._validate_seed(seed)
        timeout = self._validate_timeout(timeout_seconds)

        base = self._load_base_config()
        effective_seed = self._validate_seed(base.get("seed")) if seed is None else seed
        dataset_hash, dataset_files = self._dataset(names)

        grid: list[dict[str, Any]] = []
        for name in names:
            for multiplier in multipliers:
                derived = self._derive_config(
                    base,
                    seed=effective_seed,
                    fee_multiplier=multiplier,
                    xlon_buy_tax_bps=buy_tax,
                    jitter_us=jitter,
                )
                document = self._invoke(
                    command="sweep", scenario=name, derived_config=derived, latencies_us=latencies, timeout=timeout
                )
                points = document.get("points") if isinstance(document, dict) else None
                if not isinstance(points, list) or [p.get("one_way_latency_us") for p in points] != latencies:
                    raise IntegrationFailure(
                        f"{self.capability}: sweep output does not match the requested latencies",
                        details={"scenario": name},
                    )
                for point in points:
                    report = self._normalise_report(point.get("report"), scenario=name, seed=effective_seed)
                    row: dict[str, Any] = {
                        "scenario": name,
                        "fee_multiplier": format(multiplier, "f"),
                        "one_way_latency_us": point["one_way_latency_us"],
                    }
                    row.update({key: report[key] for key in _GRID_FIELDS})
                    grid.append(row)

        comparisons: list[dict[str, Any]] = []
        for name in names:
            for multiplier in multipliers:
                label = format(multiplier, "f")
                rows = [r for r in grid if r["scenario"] == name and r["fee_multiplier"] == label]
                non_positive = [r["one_way_latency_us"] for r in rows if r["realized_net_pnl_eur"] <= 0]
                best = max(rows, key=lambda r: (r["realized_net_pnl_eur"], -r["one_way_latency_us"]))
                worst = min(rows, key=lambda r: (r["realized_net_pnl_eur"], r["one_way_latency_us"]))
                comparisons.append(
                    {
                        "scenario": name,
                        "fee_multiplier": label,
                        "lowest_latency_us": rows[0]["one_way_latency_us"],
                        "realized_net_pnl_eur_at_lowest_latency": rows[0]["realized_net_pnl_eur"],
                        "highest_latency_us": rows[-1]["one_way_latency_us"],
                        "realized_net_pnl_eur_at_highest_latency": rows[-1]["realized_net_pnl_eur"],
                        "realized_net_pnl_change_eur": rows[-1]["realized_net_pnl_eur"]
                        - rows[0]["realized_net_pnl_eur"],
                        "best_latency_us": best["one_way_latency_us"],
                        "worst_latency_us": worst["one_way_latency_us"],
                        "first_non_positive_latency_us": non_positive[0] if non_positive else None,
                        "kill_switch_latencies_us": [
                            r["one_way_latency_us"] for r in rows if r["kill_switch_triggered"]
                        ],
                    }
                )

        parameters: dict[str, Any] = {
            "scenarios": names,
            "command": "sweep",
            "latencies_us": latencies,
            "jitter_us": jitter,
            "latency_model": "uniform",
            "fee_multipliers": [format(m, "f") for m in multipliers],
            "xlon_buy_tax_bps": None if buy_tax is None else _plain(buy_tax, _BPS_QUANTUM),
        }
        parameters.update(
            self._config_parameters(
                self._derive_config(
                    base,
                    seed=effective_seed,
                    fee_multiplier=Decimal("1"),
                    xlon_buy_tax_bps=buy_tax,
                    jitter_us=jitter,
                )
            )
        )
        parameters["venue_fees_note"] = "venue_fees shown at fee_multiplier=1; each grid row scales them as documented"
        results = {"grid": grid, "comparisons": comparisons}
        return {
            "project": self.project_dir,
            "mode": "OFFLINE_SIMULATION",
            "scenarios": names,
            "argv": [self._argv_template("sweep", name, latencies) for name in names],
            "runs": len(names) * len(multipliers),
            "parameters": parameters,
            "seed": effective_seed,
            "dataset_hash": dataset_hash,
            "dataset_files": dataset_files,
            "code_revision": _sibling_revision(self.settings.siblings),
            "fixture_clock": {name: self._fixture_clock(name) for name in names},
            "reporting_currency": base.get("reporting_currency"),
            "results": results,
            "disclaimer": DISCLAIMER,
            "assumptions": list(ASSUMPTIONS),
            "limitations": list(self.limitations),
            "fingerprint": canonical_hash(
                {"dataset_hash": dataset_hash, "parameters": parameters, "seed": effective_seed, "results": results}
            ),
        }

    # -- required proof -------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        """Reproducible venue/latency sensitivity report on the sibling fixtures."""
        latencies = [0, 350, 1500]
        first = self.sensitivity_report(latencies_us=latencies, fee_multipliers=["1", "2"])
        second = self.sensitivity_report(latencies_us=latencies, fee_multipliers=["1", "2"])
        if first["fingerprint"] != second["fingerprint"] or canonical_hash(first) != canonical_hash(second):
            raise IntegrationFailure(f"{self.capability}: sensitivity report is not reproducible for a fixed seed")
        replay = self.run_simulation("xlon_xams_dual_listing")
        if replay["fingerprint"] != self.run_simulation("xlon_xams_dual_listing")["fingerprint"]:
            raise IntegrationFailure(f"{self.capability}: replay is not reproducible for a fixed seed")
        results = replay["results"]
        if results["ending_abs_inventory_shares"] != 0:
            raise IntegrationFailure(f"{self.capability}: replay ended with residual inventory")
        if not results["realized_net_pnl_eur"] < results["expected_gross_pnl_eur"]:
            raise IntegrationFailure(f"{self.capability}: headline spread was not eroded by costs and leg risk")
        summary = {
            "seed": first["seed"],
            "dataset_hash": first["dataset_hash"],
            "code_revision": first["code_revision"],
            "reproducible": True,
            "sensitivity_fingerprint": first["fingerprint"],
            "sensitivity_runs": first["runs"],
            "latency_model": first["parameters"]["latency_model"],
            "jitter_us": first["parameters"]["jitter_us"],
            "sensitivity_grid": [
                {
                    "scenario": row["scenario"],
                    "fee_multiplier": row["fee_multiplier"],
                    "one_way_latency_us": row["one_way_latency_us"],
                    "attempts_submitted": row["attempts_submitted"],
                    "attempts_hedged_complete": row["attempts_hedged_complete"],
                    "expected_gross_pnl_eur": row["expected_gross_pnl_eur"],
                    "realized_net_pnl_eur": row["realized_net_pnl_eur"],
                    "total_fees_eur": row["total_fees_eur"],
                }
                for row in first["results"]["grid"]
            ],
            "replay_fingerprint": replay["fingerprint"],
            "replay_one_way_latency_us": replay["parameters"]["one_way_latency_us"],
            "replay_fixture_clock": {
                key: replay["fixture_clock"][key] for key in ("as_of_utc", "first_event_utc", "last_event_utc", "venues")
            },
            "replay": {
                key: results[key]
                for key in (
                    "feed_records_ingested",
                    "sequence_gaps_detected",
                    "snapshot_recoveries",
                    "stale_quote_rejections",
                    "attempts_submitted",
                    "attempts_hedged_complete",
                    "one_leg_events",
                    "ending_abs_inventory_shares",
                    "expected_gross_pnl_eur",
                    "expected_net_pnl_eur",
                    "realized_net_pnl_eur",
                    "total_fees_eur",
                    "total_fx_cost_eur",
                    "total_unwind_cost_eur",
                )
            },
            "reporting_currency": replay["reporting_currency"],
            "disclaimer": DISCLAIMER,
        }
        return self.evidence(
            invoked=[
                "target/release/eu-arb-sim sweep --config <tmp>/config.json --fixture "
                "fixtures/{xetr_chix_fragmented,xlon_xams_dual_listing}.ndjson --latencies-us 0,350,1500 "
                "--out-json <tmp>/report.json (fee multipliers 1 and 2, run twice)",
                "target/release/eu-arb-sim sweep --config <tmp>/config.json --fixture "
                "fixtures/xlon_xams_dual_listing.ndjson --latencies-us 250 --out-json <tmp>/report.json "
                "(run twice)",
            ],
            summary=to_canonical(summary),
        )
