"""Plan section 13: golden path, DEMO-B1..B10 and the safety demonstration, as executable checks."""

from __future__ import annotations

import pytest

from uk_trading.workflows.scenarios import SCENARIOS, run_scenario

pytestmark = pytest.mark.sibling


@pytest.fixture(scope="module")
def results():
    return {scenario_id: run_scenario(scenario_id) for scenario_id in SCENARIOS}


@pytest.mark.parametrize("scenario_id", list(SCENARIOS))
def test_scenario_passes_every_check(results, scenario_id):
    result = results[scenario_id]
    failed = [(c["name"], c["observed"]) for c in result["checks"] if not c["passed"]]
    assert result["passed"], f"{scenario_id} failed checks: {failed}"
    assert result["checks_total"] >= 5


def test_scenarios_together_exercise_all_thirty_projects(results):
    """Every sibling project is exercised by at least one passing scenario."""
    covered = set()
    for result in results.values():
        if result["passed"]:
            covered |= set(result["projects"])
    assert covered == set(range(1, 31)), sorted(set(range(1, 31)) - covered)


def test_golden_path_evidence_links_the_whole_lifecycle(results):
    evidence = results["DEMO-A"]["evidence"]
    assert evidence["order"]["status"] == "FILLED"
    assert len(evidence["fills"]) == 2
    assert evidence["audit"]["valid"] is True
    assert evidence["state_trail"][-1] == "FILLED->RECONCILED"
    assert evidence["risk"]["complete"] is True
