"""Generate the provisioned Grafana dashboard from the same PromQL used by OpsLens.

Run:  python scripts/build_grafana_dashboard.py
Writes infrastructure/grafana/dashboards/opslens-services.json
"""

from __future__ import annotations

import json
from pathlib import Path

APP = 'service=~"$service"'
PANELS: list[tuple[str, list[tuple[str, str]], str]] = [
    ("Request rate", [(f"sum by (service) (rate(http_server_requests_total{{{APP}}}[1m]))", "{{service}}")], "reqps"),
    (
        "Error rate (5xx ratio)",
        [
            (
                f'sum by (service) (rate(http_server_requests_total{{{APP},status_code=~"5.."}}[1m]))'
                f" / clamp_min(sum by (service) (rate(http_server_requests_total{{{APP}}}[1m])), 1e-9)",
                "{{service}}",
            )
        ],
        "percentunit",
    ),
    *[
        (
            f"p{q} latency",
            [
                (
                    f"histogram_quantile(0.{q}, sum by (service, le) "
                    f"(rate(http_server_request_duration_seconds_bucket{{{APP}}}[1m])))",
                    "{{service}}",
                )
            ],
            "s",
        )
        for q in ("50", "95", "99")
    ],
    ("Service availability (up)", [('up{job=~"$service"}', "{{job}}")], "short"),
    (
        "DB pool utilization (peak per 1m)",
        [
            (
                f"max_over_time(db_pool_checked_out{{{APP}}}[1m]) / clamp_min(db_pool_capacity{{{APP}}}, 1)",
                "{{service}}",
            )
        ],
        "percentunit",
    ),
    (
        "DB connection wait p95",
        [
            (
                "histogram_quantile(0.95, sum by (service, le) "
                f"(rate(db_pool_acquire_duration_seconds_bucket{{{APP}}}[1m])))",
                "{{service}}",
            )
        ],
        "s",
    ),
    (
        "Redis stream backlog",
        [
            ("max by (stream) (redis_stream_consumer_lag)", "lag {{stream}}"),
            ("max by (stream) (redis_stream_pending_messages)", "pending {{stream}}"),
        ],
        "short",
    ),
    (
        "Worker processing duration p95",
        [
            (
                "histogram_quantile(0.95, sum by (le) (rate(worker_processing_duration_seconds_bucket[1m])))",
                "processing p95",
            ),
            ("max(redis_stream_oldest_unprocessed_age_seconds)", "oldest unprocessed age"),
        ],
        "s",
    ),
    ("Memory (RSS)", [(f"service_process_resident_memory_bytes{{{APP}}}", "{{service}}")], "bytes"),
]


def build() -> dict:
    panels = []
    for idx, (title, targets, unit) in enumerate(PANELS):
        panels.append(
            {
                "id": idx + 1,
                "type": "timeseries",
                "title": title,
                "datasource": {"type": "prometheus", "uid": "prometheus"},
                "gridPos": {"h": 8, "w": 12, "x": (idx % 2) * 12, "y": (idx // 2) * 8},
                "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
                "options": {"legend": {"displayMode": "list", "placement": "bottom"}},
                "targets": [
                    {"refId": chr(65 + i), "expr": expr, "legendFormat": legend}
                    for i, (expr, legend) in enumerate(targets)
                ],
            }
        )
    return {
        "uid": "opslens-services",
        "title": "OpsLens - Service Health",
        "schemaVersion": 39,
        "version": 1,
        "editable": False,
        "refresh": "10s",
        "time": {"from": "now-30m", "to": "now"},
        "tags": ["opslens"],
        "templating": {
            "list": [
                {
                    "name": "service",
                    "type": "custom",
                    "query": "user-service,order-service,payment-service,payment-worker",
                    "multi": True,
                    "includeAll": True,
                    "allValue": ".*",
                    "current": {"text": "All", "value": "$__all"},
                }
            ]
        },
        "panels": panels,
    }


if __name__ == "__main__":
    out = Path(__file__).resolve().parents[1] / "infrastructure/grafana/dashboards/opslens-services.json"
    out.write_text(json.dumps(build(), indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out} ({len(PANELS)} panels)")
