"""The scenario verdict logic must FAIL a run in each required failure case
(missing telemetry, fault not observed, diagnosis contradicting evidence, failed
recovery). Pure logic - runs without the stack."""

from __future__ import annotations

import copy

import pytest

from tests.scenarios.test_scenarios import evaluate

GOOD_RUN = {"observations": {"telemetry_checks": [{"passed": True}], "recovery_checks": [{"passed": True}]}}
GOOD_REPORT = {"content": {"root_cause": {"category": "db_pool_contention", "service": "payment-service"},
                           "verification_category": "HIGH", "supporting_evidence": [{"evidence_id": "ev_1"}],
                           "rejected_references": []}}


def test_good_run_passes() -> None:
    assert evaluate("db-pool-exhaustion", GOOD_RUN, GOOD_REPORT) == []


@pytest.mark.parametrize("mutate,needle", [
    (lambda r, p: r["observations"].pop("telemetry_checks"), "not observed"),
    (lambda r, p: r["observations"].update(telemetry_checks=[{"passed": False}]), "not observed"),
    (lambda r, p: r["observations"].update(recovery_checks=[{"passed": False}]), "recovery failed"),
    (lambda r, p: p["content"].update(root_cause={"category": "memory_pressure", "service": "order-service"}),
     "diagnosis"),
    (lambda r, p: p["content"].update(supporting_evidence=[]), "not backed"),
    (lambda r, p: p["content"].update(rejected_references=["ev_x"]), "not backed"),
    (lambda r, p: p["content"].update(verification_category="LOW"), "verification"),
])
def test_failure_cases_are_detected(mutate, needle: str) -> None:
    run, report = copy.deepcopy(GOOD_RUN), copy.deepcopy(GOOD_REPORT)
    mutate(run, report)
    problems = evaluate("db-pool-exhaustion", run, report)
    assert any(needle in p for p in problems), problems


def test_missing_report_fails() -> None:
    assert "no report" in evaluate("queue-backlog", GOOD_RUN, None)
