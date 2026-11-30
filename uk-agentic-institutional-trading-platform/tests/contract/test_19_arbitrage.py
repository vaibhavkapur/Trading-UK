"""Contract tests for project 19: european-cross-exchange-arbitrage-simulator (Rust).

Required proof: reproducible venue/latency sensitivity report.

Every test drives the real release binary through ``run_bounded``. Outcomes
are simulation outputs on synthetic fixtures, never executable profit.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    IntegrationTimeout,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash, canonical_json, file_sha256
from uk_trading.domain.models import IntegrationStatus
from uk_trading.integrations.process import run_bounded
from uk_trading.integrations.research import arbitrage as arbitrage_module
from uk_trading.integrations.research.arbitrage import (
    DEFAULT_SWEEP_LATENCIES_US,
    DISCLAIMER,
    SCENARIOS,
    ArbitrageSimulatorAdapter,
)

pytestmark = pytest.mark.sibling

PROJECT_DIR = "european-cross-exchange-arbitrage-simulator"
XLON = "xlon_xams_dual_listing"
XETR = "xetr_chix_fragmented"
EUR_FIELDS = (
    "expected_gross_pnl_eur",
    "expected_net_pnl_eur",
    "realized_net_pnl_eur",
    "total_fees_eur",
    "total_fx_cost_eur",
    "total_unwind_cost_eur",
    "max_drawdown_eur",
)
WALL_CLOCK_FIELDS = ("wall_time_ns", "events_per_sec")


@pytest.fixture(scope="module")
def adapter(settings) -> ArbitrageSimulatorAdapter:
    return ArbitrageSimulatorAdapter(settings)


@pytest.fixture(scope="module")
def default_report(adapter):
    return adapter.sensitivity_report()


@pytest.fixture()
def no_spawn(monkeypatch):
    """Fail the test if the adapter tries to start a process."""

    def _forbidden(*args, **kwargs):
        raise AssertionError("run_bounded must not be called for rejected input")

    monkeypatch.setattr(arbitrage_module, "run_bounded", _forbidden)


def _row(report, scenario, fee_multiplier, latency_us):
    rows = [
        r
        for r in report["results"]["grid"]
        if r["scenario"] == scenario and r["fee_multiplier"] == fee_multiplier and r["one_way_latency_us"] == latency_us
    ]
    assert len(rows) == 1
    return rows[0]


def _tracked_tree(root: Path):
    return sorted(
        str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and "target" not in p.relative_to(root).parts
    )


# -- registry ---------------------------------------------------------------


def test_registry_resolves_adapter(registry):
    assert registry.adapter_class(19) is ArbitrageSimulatorAdapter
    instance = registry.get(19)
    assert isinstance(instance, ArbitrageSimulatorAdapter)
    assert registry.by_capability("ArbitrageSimulatorAdapter") is instance
    descriptor = instance.describe()
    assert descriptor.project_dir == PROJECT_DIR
    assert descriptor.language == "rust"
    assert descriptor.transport == "subprocess-json"
    assert descriptor.status == IntegrationStatus.FIXTURE_VERIFIED
    assert descriptor.operations == ["run_simulation", "sensitivity_report"]
    assert [mode.value for mode in descriptor.supported_modes] == ["OFFLINE_SIMULATION"]


# -- required proof -----------------------------------------------------------


def test_self_check_is_a_reproducible_sensitivity_report(adapter):
    first = adapter.self_check()
    second = adapter.self_check()
    assert first.output_sha256 == second.output_sha256
    assert first.project_number == 19
    assert first.proof == "reproducible venue/latency sensitivity report"
    assert first.status == IntegrationStatus.FIXTURE_VERIFIED
    assert all("target/release/eu-arb-sim" in command for command in first.invoked)
    summary = first.summary
    json.dumps(summary)  # JSON-safe
    assert summary["reproducible"] is True
    assert summary["seed"] == 20261015
    assert summary["sensitivity_runs"] == 4
    assert len(summary["sensitivity_grid"]) == 2 * 2 * 3
    assert {row["scenario"] for row in summary["sensitivity_grid"]} == {XLON, XETR}
    assert summary["replay"]["ending_abs_inventory_shares"] == 0
    assert Decimal(summary["replay"]["realized_net_pnl_eur"]) < Decimal(summary["replay"]["expected_gross_pnl_eur"])
    assert "not executable profit" in summary["disclaimer"]


def test_sensitivity_report_grid_and_known_answers(adapter, default_report):
    report = default_report
    grid = report["results"]["grid"]
    assert report["scenarios"] == [XETR, XLON]
    assert report["runs"] == 6
    assert len(grid) == 2 * 3 * len(DEFAULT_SWEEP_LATENCIES_US)
    assert report["parameters"]["latencies_us"] == list(DEFAULT_SWEEP_LATENCIES_US)
    assert report["parameters"]["fee_multipliers"] == ["0", "1", "2"]
    assert report["parameters"]["latency_model"] == "uniform"
    assert report["seed"] == 20261015
    assert report["reporting_currency"] == "EUR"
    assert report["disclaimer"] == DISCLAIMER
    for row in grid:
        for key in EUR_FIELDS:
            assert isinstance(row[key], Decimal)
        # With every venue fee scaled to zero the simulator must charge no fees at all.
        if row["fee_multiplier"] == "0":
            assert row["total_fees_eur"] == 0
        else:
            assert row["total_fees_eur"] >= 0
        assert row["attempts_hedged_complete"] + row["one_leg_events"] <= row["attempts_submitted"]

    # Pinned known answers from the deterministic fixtures (seed 20261015, jitter 30 us).
    xlon_350 = _row(report, XLON, "1", 350)
    assert xlon_350["attempts_submitted"] == 52
    assert xlon_350["attempts_hedged_complete"] == 22
    assert xlon_350["one_leg_events"] == 30
    assert xlon_350["expected_gross_pnl_eur"] == Decimal("464.181000")
    assert xlon_350["expected_net_pnl_eur"] == Decimal("346.649155")
    assert xlon_350["realized_net_pnl_eur"] == Decimal("56.645655")
    xetr_0 = _row(report, XETR, "1", 0)
    assert xetr_0["attempts_submitted"] == 40
    assert xetr_0["attempts_hedged_complete"] == 40
    assert xetr_0["expected_gross_pnl_eur"] == Decimal("1048.900000")
    assert xetr_0["realized_net_pnl_eur"] == Decimal("760.155992")

    for scenario in (XLON, XETR):
        # Same latency, same seed: a higher fee schedule never raises the pre-flight net edge
        # at zero latency, and the theoretical (headline) edge never understates it.
        nets = [_row(report, scenario, m, 0)["expected_net_pnl_eur"] for m in ("0", "1", "2")]
        assert nets[0] > nets[1] > nets[2]
        realized = [_row(report, scenario, m, 0)["realized_net_pnl_eur"] for m in ("0", "1", "2")]
        assert realized[0] > realized[1] > realized[2]
        for m in ("0", "1", "2"):
            for latency in DEFAULT_SWEEP_LATENCIES_US:
                row = _row(report, scenario, m, latency)
                assert row["expected_net_pnl_eur"] <= row["expected_gross_pnl_eur"]
            # Latency erodes the simulated edge: 5 ms one-way is strictly worse than co-located.
            assert _row(report, scenario, m, 5000)["realized_net_pnl_eur"] < _row(report, scenario, m, 0)[
                "realized_net_pnl_eur"
            ]
            assert _row(report, scenario, m, 5000)["realized_net_pnl_eur"] < 0

    comparisons = {(c["scenario"], c["fee_multiplier"]): c for c in report["results"]["comparisons"]}
    assert len(comparisons) == 6
    for (scenario, multiplier), comparison in comparisons.items():
        low = _row(report, scenario, multiplier, 0)["realized_net_pnl_eur"]
        high = _row(report, scenario, multiplier, 5000)["realized_net_pnl_eur"]
        assert comparison["realized_net_pnl_eur_at_lowest_latency"] == low
        assert comparison["realized_net_pnl_eur_at_highest_latency"] == high
        assert comparison["realized_net_pnl_change_eur"] == high - low
        assert comparison["best_latency_us"] == 0
        expected_first = next(
            (
                latency
                for latency in DEFAULT_SWEEP_LATENCIES_US
                if _row(report, scenario, multiplier, latency)["realized_net_pnl_eur"] <= 0
            ),
            None,
        )
        assert comparison["first_non_positive_latency_us"] == expected_first
    assert comparisons[(XLON, "1")]["first_non_positive_latency_us"] == 750
    assert comparisons[(XLON, "2")]["first_non_positive_latency_us"] == 350
    assert comparisons[(XETR, "1")]["first_non_positive_latency_us"] == 750
    assert comparisons[(XETR, "1")]["kill_switch_latencies_us"] == [1500, 3000]


def test_sensitivity_row_matches_single_simulation(adapter, default_report):
    single = adapter.run_simulation(XLON, one_way_latency_us=750, fee_multiplier="2")
    row = _row(default_report, XLON, "2", 750)
    for key in EUR_FIELDS + ("attempts_submitted", "attempts_hedged_complete", "one_leg_events"):
        if key in row:
            assert row[key] == single["results"][key]
    assert single["argv"][1] == "sweep"
    assert single["argv"][single["argv"].index("--latencies-us") + 1] == "750"


# -- single simulation --------------------------------------------------------


def test_run_simulation_shape_provenance_and_units(adapter, settings):
    result = adapter.run_simulation()
    assert set(result) == {
        "project",
        "mode",
        "scenario",
        "argv",
        "parameters",
        "seed",
        "dataset_hash",
        "dataset_files",
        "code_revision",
        "fixture_clock",
        "reporting_currency",
        "results",
        "disclaimer",
        "assumptions",
        "limitations",
        "fingerprint",
    }
    assert result["project"] == PROJECT_DIR
    assert result["mode"] == "OFFLINE_SIMULATION"
    assert result["scenario"] == XLON
    assert result["seed"] == 20261015
    assert result["reporting_currency"] == "EUR"
    assert result["disclaimer"] == DISCLAIMER
    assert "not executable profit" in result["disclaimer"]
    assert result["argv"] == [
        "target/release/eu-arb-sim",
        "sweep",
        "--config",
        "<tmp>/config.json",
        "--fixture",
        "fixtures/xlon_xams_dual_listing.ndjson",
        "--latencies-us",
        "250",
        "--out-json",
        "<tmp>/report.json",
    ]
    parameters = result["parameters"]
    assert parameters["one_way_latency_us"] == 250
    assert parameters["jitter_us"] == 30
    assert parameters["latency_model"] == "uniform"
    assert parameters["fee_multiplier"] == "1"
    assert {profile["jitter_us"] for profile in parameters["venue_latencies"]} == {30}

    # Provenance recomputed independently from the sibling files.
    sibling = settings.sibling(PROJECT_DIR)
    used = ["configs/default_sim.json", "fixtures/metadata.json", "fixtures/xlon_xams_dual_listing.ndjson"]
    files = {rel: file_sha256(sibling / rel) for rel in used}
    assert result["dataset_files"] == files
    assert result["dataset_hash"] == canonical_hash(files)
    head = (settings.siblings / ".git" / "HEAD").read_text(encoding="utf-8").strip()
    if head.startswith("ref:"):
        head = (settings.siblings / ".git" / head.split(":", 1)[1].strip()).read_text(encoding="utf-8").strip()
    assert result["code_revision"] == head
    assert len(result["code_revision"]) == 40
    assert result["fingerprint"] == canonical_hash(
        {
            "dataset_hash": result["dataset_hash"],
            "parameters": parameters,
            "seed": result["seed"],
            "results": result["results"],
        }
    )

    # Fixture clock and feed size counted independently.
    lines = [
        json.loads(line)
        for line in (sibling / "fixtures" / "xlon_xams_dual_listing.ndjson").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    clock = result["fixture_clock"]
    assert clock["as_of_utc"] == "2026-10-15T09:00:00Z"
    assert clock["first_event_utc"] == "2026-10-15T09:00:00.000000000Z"
    assert clock["last_event_utc"] == "2026-10-15T09:00:01.500350000Z"
    assert clock["feed_records"] == len(lines) == 255
    assert clock["fx_records"] == sum(1 for record in lines if record["type"] == "fx") > 0
    assert clock["venues"] == ["XLON", "XAMS"]
    assert clock["quote_currencies"] == ["GBX", "EUR"]
    assert clock["synthetic"] is True

    results = result["results"]
    assert results["feed_records_ingested"] == len(lines)
    assert results["seed"] == 20261015
    assert "wall_time_ns" not in results and "events_per_sec" not in results
    for key in EUR_FIELDS:
        assert isinstance(results[key], Decimal)
    # The fixture contains one deliberate XLON sequence gap followed by a snapshot recovery.
    assert results["sequence_gaps_detected"] == 1
    assert results["snapshot_recoveries"] == 1
    assert results["stale_quote_rejections"] > 0
    assert results["ending_abs_inventory_shares"] == 0
    assert results["kill_switch_triggered"] is False
    # Headline (theoretical) spread is not what survives costs, FX and leg risk.
    assert results["expected_gross_pnl_eur"] == Decimal("464.181000")
    assert results["expected_net_pnl_eur"] == Decimal("346.649155")
    assert results["realized_net_pnl_eur"] == Decimal("66.970652")
    assert results["realized_net_pnl_eur"] < results["expected_net_pnl_eur"] < results["expected_gross_pnl_eur"]
    assert results["total_fx_cost_eur"] > 0
    assert results["order_rtt_ns"]["samples"] > 0
    assert results["order_rtt_ns"]["min_ns"] <= results["order_rtt_ns"]["p50_ns"] <= results["order_rtt_ns"]["max_ns"]

    # Nothing machine-specific leaks into the canonical output.
    text = canonical_json(result)
    assert str(settings.siblings) not in text
    assert "/tmp" not in text.replace("<tmp>/", "") and "/var/folders" not in text


def test_venue_profile_replay_matches_documented_sibling_demo(adapter, settings, tmp_path):
    """Adapter output equals a direct run of the sibling's documented demo command."""
    sibling = settings.sibling(PROJECT_DIR)
    out = tmp_path / "direct.json"
    run_bounded(
        [
            str(sibling / "target" / "release" / "eu-arb-sim"),
            "demo",
            "--config",
            "configs/default_sim.json",
            "--fixture",
            "fixtures/xetr_chix_fragmented.ndjson",
            "--out-json",
            str(out),
        ],
        cwd=sibling,
        allowed_root=sibling,
        timeout_seconds=30.0,
    )
    direct = json.loads(out.read_text(encoding="utf-8"), parse_float=Decimal)
    result = adapter.run_simulation(XETR, one_way_latency_us=None, jitter_us=None)
    assert result["argv"][1] == "demo"
    assert result["parameters"]["latency_model"] == "venue-profile"
    assert {p["mic"]: p["jitter_us"] for p in result["parameters"]["venue_latencies"]} == {
        "XLON": 35,
        "XAMS": 55,
        "XETR": 60,
        "CHIX": 30,
    }
    results = result["results"]
    for key, value in direct.items():
        if key in WALL_CLOCK_FIELDS:
            continue
        if key == "order_rtt_ns":
            assert {k: float(v) for k, v in value.items()} == {k: float(v) for k, v in results[key].items()}
        else:
            assert results[key] == value, key
    assert set(results) == set(direct) - set(WALL_CLOCK_FIELDS)
    assert results["total_fx_cost_eur"] == 0  # same-currency venue pair
    assert result["fixture_clock"]["fx_records"] == 0


def test_fee_assumptions_known_answers(adapter):
    base = adapter.run_simulation(XETR, one_way_latency_us=0, jitter_us=0)
    free = adapter.run_simulation(XETR, one_way_latency_us=0, jitter_us=0, fee_multiplier="0")
    double = adapter.run_simulation(XETR, one_way_latency_us=0, jitter_us=0, fee_multiplier=Decimal(2))

    # Effective fee schedule written to the temp config is echoed exactly.
    by_mic = {s["mic"]: s for s in double["parameters"]["venue_fees"]}
    assert by_mic["XETR"]["taker_fee_bps"] == "0.96"
    assert by_mic["XETR"]["fixed_clearing_fee_eur"] == "0.180000"
    assert by_mic["XETR"]["settlement_transfer_bps"] == "0.70"
    assert by_mic["CHIX"]["maker_fee_bps"] == "-0.30"
    assert all(s["buy_tax_bps"] == "0.00" for s in double["parameters"]["venue_fees"])
    assert all(Decimal(s["taker_fee_bps"]) == 0 for s in free["parameters"]["venue_fees"])

    # Same venue pair, same currency, zero fees: nothing separates headline from pre-flight net.
    gross = base["results"]["expected_gross_pnl_eur"]
    assert free["results"]["expected_gross_pnl_eur"] == gross == Decimal("1048.900000")
    assert free["results"]["expected_net_pnl_eur"] == gross
    assert free["results"]["total_fees_eur"] == 0
    assert free["results"]["total_fx_cost_eur"] == 0
    # Fees are linear in the multiplier while the attempt set is unchanged (independent arithmetic).
    assert base["results"]["attempts_submitted"] == double["results"]["attempts_submitted"] == 40
    fee_drag_1x = gross - base["results"]["expected_net_pnl_eur"]
    fee_drag_2x = gross - double["results"]["expected_net_pnl_eur"]
    assert fee_drag_1x == Decimal("255.131875")
    assert abs(fee_drag_2x - 2 * fee_drag_1x) < Decimal("0.01")
    assert abs(double["results"]["total_fees_eur"] - 2 * base["results"]["total_fees_eur"]) < Decimal("0.01")
    assert free["results"]["realized_net_pnl_eur"] > base["results"]["realized_net_pnl_eur"] > double["results"][
        "realized_net_pnl_eur"
    ]

    # UK SDRT (50 bps on XLON buys) for a non-exempt participant wipes out most XLON/XAMS entries
    # and cannot touch the XETR/CHIX pair.
    exempt = adapter.run_simulation(XLON)
    taxed = adapter.run_simulation(XLON, xlon_buy_tax_bps="50.00")
    xlon_schedule = next(s for s in taxed["parameters"]["venue_fees"] if s["mic"] == "XLON")
    assert xlon_schedule["buy_tax_bps"] == "50.00"
    assert taxed["results"]["attempts_submitted"] < exempt["results"]["attempts_submitted"]
    assert taxed["results"]["realized_net_pnl_eur"] < 0 < exempt["results"]["realized_net_pnl_eur"]
    xetr_default = adapter.run_simulation(XETR)
    xetr_taxed = adapter.run_simulation(XETR, xlon_buy_tax_bps="50.00")
    assert xetr_taxed["results"] == xetr_default["results"]
    assert xetr_taxed["fingerprint"] != xetr_default["fingerprint"]  # parameters differ


# -- determinism ----------------------------------------------------------------


def test_determinism_same_inputs_equal_canonical_output(adapter, default_report):
    first = adapter.run_simulation(XLON, one_way_latency_us=350, fee_multiplier="1.5", seed=7)
    second = adapter.run_simulation(XLON, one_way_latency_us=350, fee_multiplier="1.5", seed=7)
    assert first["fingerprint"] == second["fingerprint"]
    assert canonical_hash(first) == canonical_hash(second)
    assert canonical_json(first) == canonical_json(second)

    again = adapter.sensitivity_report()
    assert again["fingerprint"] == default_report["fingerprint"]
    assert canonical_hash(again) == canonical_hash(default_report)

    # Different seed, latency or fee assumption -> different fingerprint.
    other_seed = adapter.run_simulation(XLON, one_way_latency_us=350, fee_multiplier="1.5", seed=8)
    other_latency = adapter.run_simulation(XLON, one_way_latency_us=750, fee_multiplier="1.5", seed=7)
    other_fee = adapter.run_simulation(XLON, one_way_latency_us=350, fee_multiplier="2", seed=7)
    assert other_seed["seed"] == other_seed["results"]["seed"] == 8
    fingerprints = {r["fingerprint"] for r in (first, other_seed, other_latency, other_fee)}
    assert len(fingerprints) == 4
    assert other_seed["results"]["realized_net_pnl_eur"] != first["results"]["realized_net_pnl_eur"]
    assert other_seed["dataset_hash"] == first["dataset_hash"]


def test_cross_currency_replay_is_reproducible_across_processes(adapter):
    """Guards the sibling's hash-order-dependent FX latency: 25 fresh processes, one answer."""
    fingerprints = {adapter.run_simulation(XLON)["fingerprint"] for _ in range(25)}
    assert len(fingerprints) == 1
    reports = {
        adapter.sensitivity_report([XLON], latencies_us=[0, 1500, 5000], fee_multipliers=["1"])["fingerprint"]
        for _ in range(10)
    }
    assert len(reports) == 1


def test_sibling_tree_is_not_written(adapter, settings):
    sibling = settings.sibling(PROJECT_DIR)
    before = _tracked_tree(sibling)
    hashes = {rel: file_sha256(sibling / rel) for rel in ("configs/default_sim.json", *sorted(SCENARIOS.values()))}
    adapter.run_simulation(XLON, fee_multiplier="3", seed=11)
    adapter.sensitivity_report([XETR], latencies_us=[0, 350], fee_multipliers=["1"])
    assert _tracked_tree(sibling) == before
    assert hashes == {rel: file_sha256(sibling / rel) for rel in hashes}


# -- invalid / unsupported paths ----------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"scenario": "xpar_xmil"},
        {"scenario": "../fixtures/xlon_xams_dual_listing"},
        {"scenario": 19},
        {"one_way_latency_us": -1},
        {"one_way_latency_us": 100_001},
        {"one_way_latency_us": True},
        {"one_way_latency_us": "350"},
        {"one_way_latency_us": 1.5},
        {"one_way_latency_us": None},  # jitter still pinned -> ambiguous latency model
        {"jitter_us": None},
        {"jitter_us": -1},
        {"jitter_us": 10_001},
        {"fee_multiplier": "-0.1"},
        {"fee_multiplier": "10.0001"},
        {"fee_multiplier": "1.00001"},
        {"fee_multiplier": 1.5},
        {"fee_multiplier": "abc"},
        {"fee_multiplier": Decimal("NaN")},
        {"fee_multiplier": "1; rm -rf /"},
        {"xlon_buy_tax_bps": "100.01"},
        {"xlon_buy_tax_bps": "0.001"},
        {"xlon_buy_tax_bps": "-1"},
        {"seed": 0},
        {"seed": 2**63},
        {"seed": "7"},
        {"seed": True},
        {"timeout_seconds": 0},
        {"timeout_seconds": -1},
        {"timeout_seconds": 901},
        {"timeout_seconds": "5"},
    ],
)
def test_run_simulation_rejects_invalid_input_before_spawning(adapter, no_spawn, kwargs):
    with pytest.raises(ValidationFailure) as excinfo:
        adapter.run_simulation(**kwargs)
    assert excinfo.value.code == "VALIDATION_ERROR"


@pytest.mark.parametrize(
    "args, kwargs",
    [
        (([],), {}),
        ((XLON,), {}),  # a bare string is not a list of scenarios
        (([XLON, XLON],), {}),
        ((["xpar_xmil"],), {}),
        ((), {"latencies_us": []}),
        ((), {"latencies_us": [350, 0]}),
        ((), {"latencies_us": [0, 0]}),
        ((), {"latencies_us": list(range(33))}),
        ((), {"latencies_us": [0, 100_001]}),
        ((), {"latencies_us": "0,350"}),
        ((), {"jitter_us": -5}),
        ((), {"fee_multipliers": []}),
        ((), {"fee_multipliers": ["2", "1"]}),
        ((), {"fee_multipliers": ["1", "11"]}),
        ((), {"fee_multipliers": [0.5]}),
        ((), {"seed": -3}),
        ((), {"timeout_seconds": 0}),
    ],
)
def test_sensitivity_report_rejects_invalid_input_before_spawning(adapter, no_spawn, args, kwargs):
    with pytest.raises(ValidationFailure):
        adapter.sensitivity_report(*args, **kwargs)


def test_venue_profile_model_is_unsupported_for_cross_currency_scenario(adapter, no_spawn):
    with pytest.raises(CapabilityUnsupported) as excinfo:
        adapter.run_simulation(XLON, one_way_latency_us=None, jitter_us=None)
    assert excinfo.value.code == "CAPABILITY_UNSUPPORTED"
    assert excinfo.value.details["fx_records"] > 0
    assert "not reproducible" in excinfo.value.message


def test_missing_binary_points_at_make_setup(settings, no_spawn):
    class MissingBinaryAdapter(ArbitrageSimulatorAdapter):
        binary_relpath = ("target", "release", "eu-arb-sim-not-built")

    missing = MissingBinaryAdapter(settings)
    assert not missing.binary_path.exists()
    for call in (missing.run_simulation, missing.sensitivity_report, missing.self_check):
        with pytest.raises(IntegrationFailure) as excinfo:
            call()
        assert "make setup" in excinfo.value.message
        assert not isinstance(excinfo.value, IntegrationTimeout)
    # The real binary is untouched.
    assert ArbitrageSimulatorAdapter(settings).binary_path.is_file()


def test_tiny_timeout_raises_integration_timeout(adapter):
    with pytest.raises(IntegrationTimeout) as excinfo:
        adapter.run_simulation(timeout_seconds=1e-6)
    assert excinfo.value.code == "INTEGRATION_TIMEOUT"
    with pytest.raises(IntegrationTimeout):
        adapter.sensitivity_report(timeout_seconds=1e-6)
    # The adapter still works afterwards (no hidden state, temp dirs cleaned up).
    assert adapter.run_simulation()["results"]["ending_abs_inventory_shares"] == 0


@pytest.mark.parametrize(
    "payload, expected",
    [
        (None, "did not write"),
        ("{not json", "malformed JSON"),
        ("[]", "does not match"),
        ('{"points": [{"one_way_latency_us": 250, "report": {"seed": 20261015}}]}', "missing fields"),
    ],
)
def test_malformed_sibling_output_is_an_integration_failure(adapter, monkeypatch, payload, expected):
    def _fake_run(argv, **kwargs):
        if payload is not None:
            Path(argv[argv.index("--out-json") + 1]).write_text(payload, encoding="utf-8")

    monkeypatch.setattr(arbitrage_module, "run_bounded", _fake_run)
    with pytest.raises(IntegrationFailure) as excinfo:
        adapter.run_simulation()
    assert expected in excinfo.value.message


def test_sibling_report_must_echo_requested_seed(adapter, monkeypatch):
    real_run = arbitrage_module.run_bounded

    def _tamper(argv, **kwargs):
        completed = real_run(argv, **kwargs)
        out = Path(argv[argv.index("--out-json") + 1])
        out.write_text(out.read_text(encoding="utf-8").replace('"seed": 20261015', '"seed": 1'), encoding="utf-8")
        return completed

    monkeypatch.setattr(arbitrage_module, "run_bounded", _tamper)
    with pytest.raises(IntegrationFailure) as excinfo:
        adapter.run_simulation()
    assert "does not echo" in excinfo.value.message
