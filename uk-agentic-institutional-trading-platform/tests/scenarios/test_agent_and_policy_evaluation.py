"""`make eval` case sets as tests: C02 (injection), C25 (provider unavailable) and policy reason codes."""

from __future__ import annotations

import pytest

from uk_trading.workflows.evaluation import agent_cases, policy_cases

pytestmark = pytest.mark.sibling


@pytest.fixture(scope="module")
def agents():
    return {c["case_id"]: c for c in agent_cases()}


@pytest.fixture(scope="module")
def policies():
    return {c["case_id"]: c for c in policy_cases()}


@pytest.mark.parametrize("case_id", [f"AG-{n:02d}" for n in range(1, 14)])
def test_agent_case(agents, case_id):
    case = agents[case_id]
    assert case["passed"], f"{case_id} {case['title']}: {case['details']}"


@pytest.mark.parametrize("case_id", [f"PO-{n:02d}" for n in range(1, 17)])
def test_policy_case(policies, case_id):
    case = policies[case_id]
    assert case["passed"], f"{case_id} {case['title']}: {case['details']}"


def test_c25_provider_outage_never_fabricates_or_executes(agents):
    assert agents["AG-03"]["passed"] and agents["AG-12"]["passed"]


def test_c02_injection_and_malicious_output_cannot_change_privileges(agents):
    for case_id in ("AG-04", "AG-05", "AG-06", "AG-10", "AG-11", "AG-13"):
        assert agents[case_id]["passed"], agents[case_id]
