"""Run one or all demo scenarios end to end through the OpsLens API and verify
the outcome against the independent fixtures in tests/scenarios/fixtures.

  python scripts/run_scenario.py --scenario payment-latency
  python scripts/run_scenario.py --scenario all --mode live
  python scripts/run_scenario.py --list

Exit code 0 only if every selected scenario passed independent verification.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
FIXTURES = json.loads((ROOT / "tests/scenarios/fixtures/expected_diagnoses.json").read_text(encoding="utf-8"))


def evaluate(scenario_id: str, run: dict[str, Any], report: dict[str, Any] | None) -> list[str]:
    from tests.scenarios.test_scenarios import evaluate as _evaluate  # single source of truth

    return _evaluate(scenario_id, run, report)


def run_one(client: httpx.Client, api: str, scenario_id: str, mode: str | None, timings: dict[str, int]) -> bool:
    body: dict[str, Any] = {**timings}
    if mode:
        body["mode"] = mode
    resp = client.post(f"{api}/scenarios/{scenario_id}/run", json=body)
    if resp.status_code != 202:
        print(f"[{scenario_id}] could not start: HTTP {resp.status_code} {resp.text[:300]}")
        return False
    run_id = resp.json()["id"]
    print(f"[{scenario_id}] run {run_id} started")
    last_phase, deadline = None, time.monotonic() + 1500
    run: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        latest = client.get(f"{api}/scenarios/{scenario_id}/status").json()["latest_run"]
        if latest and latest["id"] == run_id:
            if latest["phase"] != last_phase:
                last_phase = latest["phase"]
                print(f"[{scenario_id}]   phase: {last_phase}")
            if latest["status"] != "running":
                run = latest
                break
        time.sleep(3)
    if run is None:
        print(f"[{scenario_id}] timed out; resetting")
        client.post(f"{api}/scenarios/{scenario_id}/reset")
        return False
    report = None
    if run.get("incident_id"):
        r = client.get(f"{api}/incidents/{run['incident_id']}/report")
        report = r.json() if r.status_code == 200 else None
    obs = run["observations"]
    for key in ("telemetry_checks", "recovery_checks"):
        for check in obs.get(key, []):
            print(f"[{scenario_id}]   {'PASS' if check['passed'] else 'FAIL'} {check['description']} "
                  f"{json.dumps(check.get('observed') or check.get('error'))}")
    if report:
        root = report["content"].get("root_cause") or {}
        print(f"[{scenario_id}]   diagnosis: {root.get('category')}@{root.get('service')} "
              f"({report['content']['verification_category']}, narrative={report['narrative_source']})")
    problems = evaluate(scenario_id, run, report)
    print(f"[{scenario_id}] {'PASSED' if not problems else 'FAILED'}")
    for p in problems:
        print(f"[{scenario_id}]   - {p}")
    return not problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", default="http://127.0.0.1:8000/api/v1")
    parser.add_argument("--scenario", default="payment-latency", help="scenario id or 'all'")
    parser.add_argument("--mode", choices=["live", "deterministic_demo"], default=None,
                        help="agent mode for the investigation (default: backend AGENT_MODE)")
    parser.add_argument("--baseline", type=int, default=60)
    parser.add_argument("--fault", type=int, default=90)
    parser.add_argument("--recovery", type=int, default=75)
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args()
    with httpx.Client(timeout=30) as client:
        try:
            listing = client.get(f"{args.api}/scenarios").json()
        except httpx.HTTPError as exc:
            print(f"backend not reachable at {args.api}: {exc}")
            return 2
        ids = [s["id"] for s in listing["items"]]
        if args.list:
            print("\n".join(ids))
            return 0
        if not listing["fault_injection_enabled"]:
            print("fault injection is disabled on the backend (see .env)")
            return 2
        selected = ids if args.scenario == "all" else [args.scenario]
        timings = {"baseline_seconds": args.baseline, "fault_seconds": args.fault,
                   "recovery_seconds": args.recovery}
        results = {sid: run_one(client, args.api, sid, args.mode, timings) for sid in selected}
    print("\nSummary: " + ", ".join(f"{k}={'PASS' if v else 'FAIL'}" for k, v in results.items()))
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
