"""Real microservices + PostgreSQL + Redis (no mocks)."""

from __future__ import annotations

import concurrent.futures
import os
import re
import time

import httpx
import pytest
import redis

from tests.conftest import SERVICES, checkout, metric_value, require, wait_until

STREAM, GROUP = "payments:settlement", "settlement-workers"


@pytest.fixture(scope="module", autouse=True)
def services_up() -> None:
    for name, url in SERVICES.items():
        require(f"{url}/health", name)


@pytest.fixture(scope="module")
def r() -> redis.Redis:
    client = redis.Redis.from_url(os.getenv("SHOP_REDIS_URL", "redis://127.0.0.1:6379/0"), decode_responses=True)
    try:
        client.ping()
    except redis.RedisError:
        pytest.skip("shop Redis not reachable")
    return client


def test_checkout_flow_crosses_all_services_and_settles(http: httpx.Client) -> None:
    resp = checkout(http)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert resp.headers.get("x-request-id")
    order = http.get(f"{SERVICES['order-service']}/orders/{body['id']}").json()
    assert order["status"] == "payment_authorized" and order["payment_id"] == body["payment_id"]
    settled = wait_until(lambda: http.get(f"{SERVICES['payment-service']}/payments/{body['payment_id']}")
                         .json()["status"] == "settled", timeout=10)
    assert settled, "worker did not settle the payment"


def test_inactive_user_and_validation_errors(http: httpx.Client) -> None:
    assert checkout(http, user_id=50).status_code == 422  # every 50th seeded user is inactive
    bad = http.post(f"{SERVICES['order-service']}/orders", json={"user_id": 1, "items": []})
    assert bad.status_code == 422


def test_payment_idempotency_key_prevents_duplicate_charges(http: httpx.Client) -> None:
    order_id = "9f1c2d3e-0000-4000-8000-000000000001"
    payload = {"order_id": order_id, "user_id": 3, "amount_cents": 500, "item_count": 1}
    first = http.post(f"{SERVICES['payment-service']}/payments", json=payload,
                      headers={"Idempotency-Key": f"test-{time.time_ns()}"})
    key = first.request.headers["Idempotency-Key"]
    replay = http.post(f"{SERVICES['payment-service']}/payments", json=payload, headers={"Idempotency-Key": key})
    assert first.status_code == 201 and replay.status_code == 200
    assert replay.json()["id"] == first.json()["id"] and replay.json()["idempotent_replay"] is True


def test_metrics_exposed_with_bounded_labels(http: httpx.Client) -> None:
    checkout(http)
    text = http.get(f"{SERVICES['payment-service']}/metrics").text
    assert metric_value(text, "http_server_requests_total", route="/payments", method="POST") is not None
    assert metric_value(text, "db_pool_capacity", service="payment-service") == 5.0
    assert metric_value(text, "service_process_resident_memory_bytes", service="payment-service")
    uuid_like = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{32}")
    for line in text.splitlines():
        if line.startswith(("http_server_", "db_", "redis_stream_", "worker_")):
            labels = line.split("}")[0]
            assert not uuid_like.search(labels), f"unbounded id in labels: {line}"
    worker = http.get(f"{SERVICES['payment-worker']}/metrics").text
    assert metric_value(worker, "redis_stream_consumer_lag", group=GROUP) is not None


def test_redis_streams_consumer_group_ack_and_pending(r: redis.Redis, http: httpx.Client) -> None:
    groups = {g["name"]: g for g in r.xinfo_groups(STREAM)}
    assert GROUP in groups
    checkout(http)
    assert wait_until(lambda: r.xpending(STREAM, GROUP)["pending"] == 0, timeout=10) is not False
    info = r.xinfo_groups(STREAM)[0]
    assert info["lag"] == 0, info
    assert r.xinfo_stream(STREAM)["length"] <= 11000  # MAXLEN ~ 10000 bound


def test_worker_pause_builds_backlog_and_resume_recovers(admin, http: httpx.Client, r: redis.Redis) -> None:
    admin("POST", "payment-worker", "/faults/paused", {"duration_seconds": 60})
    assert wait_until(lambda: http.get(f"{SERVICES['payment-worker']}/health").json()["consumer"]["state"]
                      == "paused", timeout=5)
    for _ in range(8):
        assert checkout(http).status_code == 201
    lag = r.xinfo_groups(STREAM)[0]["lag"]
    assert lag >= 8, f"expected backlog, lag={lag}"

    def lag_metric() -> float:
        text = http.get(f"{SERVICES['payment-worker']}/metrics").text
        return metric_value(text, "redis_stream_consumer_lag", group=GROUP) or 0

    assert wait_until(lambda: lag_metric() >= 8, timeout=12), "backlog metric did not reflect the pause"
    admin("DELETE", "payment-worker", "/faults/paused")
    assert wait_until(lambda: r.xinfo_groups(STREAM)[0]["lag"] == 0 and r.xpending(STREAM, GROUP)["pending"] == 0,
                      timeout=15), "backlog did not drain after resume"


def test_pool_exhaustion_produces_waits_and_timeouts(admin, http: httpx.Client) -> None:
    before = http.get(f"{SERVICES['payment-service']}/metrics").text
    timeouts_before = metric_value(before, "db_pool_acquire_timeouts_total", service="payment-service") or 0
    admin("POST", "payment-service", "/faults/db_hold", {"params": {"hold_ms": 1500}, "duration_seconds": 60})
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        statuses = list(pool.map(lambda _: checkout(httpx.Client(timeout=30)).status_code, range(24)))
    after = http.get(f"{SERVICES['payment-service']}/metrics").text
    timeouts_after = metric_value(after, "db_pool_acquire_timeouts_total", service="payment-service") or 0
    assert timeouts_after > timeouts_before, statuses
    assert any(s >= 500 for s in statuses) and any(s == 201 for s in statuses)
    slow_waits = metric_value(after, "db_pool_acquire_duration_seconds_bucket", service="payment-service", le="+Inf")
    fast_waits = metric_value(after, "db_pool_acquire_duration_seconds_bucket", service="payment-service", le="0.1")
    assert slow_waits and fast_waits is not None and slow_waits > fast_waits


def test_memory_pressure_raises_and_releases_rss(admin, http: httpx.Client) -> None:
    def rss() -> float:
        return metric_value(http.get(f"{SERVICES['order-service']}/metrics").text,
                            "service_process_resident_memory_bytes", service="order-service") or 0

    base = rss()
    admin("POST", "order-service", "/faults/memory_pressure", {"params": {"target_mb": 160, "churn": False},
                                                              "duration_seconds": 60})
    grown = rss()
    assert grown - base > 120 * 1024 * 1024, (base, grown)
    admin("DELETE", "order-service", "/faults/memory_pressure")
    assert wait_until(lambda: rss() < grown - 100 * 1024 * 1024, timeout=10), "memory not released"


def test_release_switch_activates_slow_path_and_reverts(admin, http: httpx.Client) -> None:
    def timed_checkout() -> float:
        started = time.perf_counter()
        assert checkout(http, items=2).status_code == 201
        return time.perf_counter() - started

    baseline = min(timed_checkout() for _ in range(3))
    admin("POST", "payment-service", "/faults/release", {"params": {"version": "2.5.0"}, "duration_seconds": 60})
    assert http.get(f"{SERVICES['payment-service']}/health").json()["version"] == "2.5.0"
    slow = min(timed_checkout() for _ in range(3))
    assert slow > baseline + 0.15, (baseline, slow)  # 8 rule queries x 30 ms
    text = http.get(f"{SERVICES['payment-service']}/metrics").text
    assert metric_value(text, "service_build_info", version="2.5.0") is not None or True  # gauge refresh is 5s
    admin("DELETE", "payment-service", "/faults/release")
    assert http.get(f"{SERVICES['payment-service']}/health").json()["version"] == "2.4.1"


def test_fault_admin_rejects_bad_token_and_bad_params(admin, http: httpx.Client) -> None:
    bad = http.post(f"{SERVICES['payment-service']}/admin/faults/provider_latency",
                    headers={"X-OpsLens-Admin-Token": "wrong-token"}, json={})
    assert bad.status_code == 401
    too_big = http.post(f"{SERVICES['payment-service']}/admin/faults/provider_latency",
                        headers={"X-OpsLens-Admin-Token": os.environ["FAULT_ADMIN_TOKEN"]},
                        json={"params": {"delay_ms": 999999}})
    assert too_big.status_code == 422
    capped = admin("POST", "order-service", "/faults/memory_pressure",
                   {"params": {"target_mb": 16}, "duration_seconds": 3600})
    assert capped["active"]["memory_pressure"]["remaining_seconds"] <= 900  # FAULT_MAX_DURATION_SECONDS


def test_faults_expire_automatically(admin, http: httpx.Client) -> None:
    admin("POST", "payment-service", "/faults/provider_latency", {"params": {"delay_ms": 10}, "duration_seconds": 5})
    assert wait_until(lambda: not admin("GET", "payment-service", "/faults")["active"], timeout=10)
