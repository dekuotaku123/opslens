"""All five fault scenarios through the complete demo runner (real faults, real
traffic, real telemetry, real agent), compared with independent fixtures.

Requires the full stack + backend with fault injection. ~5 min per scenario.
OPSLENS_SCENARIO_MODE=live uses the local Ollama model; default deterministic_demo.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.conftest import API, LOKI, PROMETHEUS, TEMPO, require, wait_until

V1 = f"{API}/api/v1"
FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "expected_diagnoses.json").read_text())
MODE = os.getenv("OPSLENS_SCENARIO_MODE", "deterministic_demo")


@pytest.fixture(scope="module", autouse=True)
def full_stack(http: httpx.Client) -> Any:
    require(f"{V1}/health", "OpsLens backend")
    require(f"{PROMETHEUS}/-/ready", "Prometheus")
    require(f"{LOKI}/ready", "Loki")
    require(f"{TEMPO}/ready", "Tempo")
    if not http.get(f"{V1}/scenarios").json()["fault_injection_enabled"]:
        pytest.skip("backend fault injection disabled")
    yield
    for sid in FIXTURES:
        if not sid.startswith("_"):
            http.post(f"{V1}/scenarios/{sid}/reset")  # never leave faults active


def evaluate(scenario_id: str, run: dict[str, Any], report: dict[str, Any] | None) -> list[str]:
    """Independent verdict: returns a list of failure reasons (empty = pass)."""
    expected = FIXTURES[scenario_id]
    obs = run["observations"]
    problems = []
    if not obs.get("telemetry_checks") or not all(c["passed"] for c in obs["telemetry_checks"]):
        problems.append(f"expected fault not observed in telemetry: {obs.get('telemetry_checks')}")
    if not obs.get("recovery_checks") or not all(c["passed"] for c in obs["recovery_checks"]):
        problems.append(f"recovery failed: {obs.get('recovery_checks')}")
    if report is None:
        return [*problems, "no report"]
    content = report["content"]
    root = content.get("root_cause") or {}
    if (root.get("category"), root.get("service")) != (expected["root_cause_category"],
                                                       expected["root_cause_service"]):
        problems.append(f"diagnosis {root.get('category')}@{root.get('service')} != expected "
                        f"{expected['root_cause_category']}@{expected['root_cause_service']}")
    if content["verification_category"] not in expected["allowed_verification"]:
        problems.append(f"verification {content['verification_category']}")
    if root.get("category") in expected["must_not_conclude"]:
        problems.append("concluded a forbidden category")
    if not content["supporting_evidence"] or content["rejected_references"]:
        problems.append("diagnosis not backed by valid evidence references")
    text = json.dumps(content).lower()
    for needle in expected.get("report_must_mention", []):
        if needle not in text:
            problems.append(f"report does not mention '{needle}'")
    return problems


@pytest.mark.parametrize("scenario_id", [k for k in FIXTURES if not k.startswith("_")])
def test_scenario(http: httpx.Client, scenario_id: str) -> None:
    resp = http.post(f"{V1}/scenarios/{scenario_id}/run", json={"mode": MODE})
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["id"]

    def finished() -> dict[str, Any] | None:
        latest = http.get(f"{V1}/scenarios/{scenario_id}/status").json()["latest_run"]
        return latest if latest and latest["id"] == run_id and latest["status"] != "running" else None

    run = wait_until(finished, timeout=1200, interval=5)
    assert run, "scenario run did not finish in time"
    report = None
    if run.get("incident_id"):
        r = http.get(f"{V1}/incidents/{run['incident_id']}/report")
        report = r.json() if r.status_code == 200 else None
    problems = evaluate(scenario_id, run, report)
    status = http.get(f"{V1}/scenarios/{scenario_id}/status").json()
    assert not any(status["active_faults"].values()), f"fault still active: {status['active_faults']}"
    assert not problems, "\n".join(problems)
