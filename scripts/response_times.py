"""Методика Б.10. Запускать только на демонстрационном стенде с seed."""

import csv
from datetime import datetime, timedelta
from math import ceil
import os
import ssl
from pathlib import Path
import sys
from time import perf_counter
from zoneinfo import ZoneInfo
import httpx

if __name__ == "__main__":
    base = sys.argv[1] if len(sys.argv) > 1 else "https://localhost:8443"
    today = datetime.now(ZoneInfo("Europe/Moscow")).date()
    q = {"from": today.isoformat(), "to": (today + timedelta(days=7)).isoformat()}
    with httpx.Client(
        base_url=base,
        verify=ssl.create_default_context(cafile=os.environ.get("CA_FILE", ".local/cert.pem")),
        timeout=10,
    ) as client:
        pairs = client.get("/concerts", params=q).raise_for_status().json()
        pair = next(p for p in pairs if p["available"] >= 120)
        data = dict(
            concert_id=pair["concert_id"],
            category_id=pair["category_id"],
            quantity=1,
            name="Контроль стенда",
            email="load@example.org",
        )
        with Path("response-times.csv").open("w", newline="") as output:
            writer = csv.writer(output)
            writer.writerow(["method", "number", "status", "ms"])
            for name in ("GET /concerts", "POST /orders"):
                times = []
                for i in range(-10, 100):
                    start = perf_counter()
                    response = (
                        client.get("/concerts", params=q)
                        if name.startswith("GET")
                        else client.post("/orders", json=data)
                    )
                    elapsed = (perf_counter() - start) * 1000
                    response.raise_for_status()
                    if i >= 0:
                        times.append(elapsed)
                        writer.writerow([name, i + 1, response.status_code, round(elapsed, 3)])
                p95 = sorted(times)[ceil(0.95 * len(times)) - 1]
                print(f"{name}: 100 успешных запросов, p95 = {p95:.1f} мс")
                if p95 > 2000:
                    raise SystemExit("Превышено целевое время 2 с")
