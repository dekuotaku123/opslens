"""Generate bounded checkout traffic against the real Order Service.

  python scripts/generate_traffic.py --rps 5 --duration 120
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.services import traffic  # noqa: E402  (same bounded generator the scenario runner uses)


async def main(args: argparse.Namespace) -> None:
    async with httpx.AsyncClient() as http:
        stats = await traffic.generate(http, args.order_url, args.duration, args.rps, args.concurrency)
    print(stats.summary())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--order-url", default="http://127.0.0.1:8102")
    parser.add_argument("--rps", type=float, default=5.0, help=f"requests/second (max {traffic.MAX_RPS})")
    parser.add_argument("--duration", type=float, default=60, help=f"seconds (max {traffic.MAX_DURATION_S})")
    parser.add_argument("--concurrency", type=int, default=12, help=f"max in-flight (max {traffic.MAX_CONCURRENCY})")
    asyncio.run(main(parser.parse_args()))
