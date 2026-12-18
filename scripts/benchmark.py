"""Три характерных выборки, повторные замеры на одном наборе."""

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
import sys
import psycopg
from .seed import seed

queries = {
    "Остаток одной категории": "SELECT available FROM availability WHERE concert_id=42 AND category_id=2",
    "Платежи за пять минут": "SELECT count(*),sum(amount) FROM payment WHERE paid_at>='2026-01-11 19:00+03' AND paid_at<'2026-01-11 19:05+03'",
    "Билеты одного заказа": "SELECT code FROM ticket WHERE order_id=25001",
}


def run(db, n, folder):
    seed(db, n, datetime(2026, 1, 31, 16, tzinfo=timezone.utc))
    print(db.execute("SELECT version()").fetchone()[0], flush=True)
    print(f"Заказов: {n} · медиана пяти прогонов после разогрева", flush=True)
    folder.mkdir(exist_ok=True, parents=True)
    for index in ("orders_pair", "payments_date", "tickets_order"):
        db.execute("DROP INDEX " + index)
    db.execute("ANALYZE")
    times = {}
    for stage in ("before", "after"):
        if stage == "after":
            db.execute(
                (
                    Path(__file__).resolve().parents[1]
                    / "sql/migrations/003_indexes.sql"
                ).read_text()
            )
            db.execute("ANALYZE")
        for idx, (title, query) in enumerate(queries.items(), 1):
            db.execute(query).fetchall()
            plans = [
                db.execute(
                    "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + query
                ).fetchone()[0][0]
                for _ in range(5)
            ]
            typical = sorted(plans, key=lambda p: p["Execution Time"])[2]
            (folder / f"{idx}-{stage}.json").write_text(json.dumps(typical, indent=2))
            times[title, stage] = median(p["Execution Time"] for p in plans)
    print("| Запрос | Без индекса, мс | С индексом, мс |")
    print("|---|---:|---:|")
    for title in queries:
        print(f"| {title} | {times[title,'before']:.3f} | {times[title,'after']:.3f} |")


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 100000
    if n < 100000 or os.environ.get("LAB_DATABASE") != os.environ["PGDATABASE"]:
        sys.exit("Запускайте через scripts.lab benchmark с числом заказов от 100000")
    with psycopg.connect("", autocommit=True) as db:
        run(db, n, Path(os.environ.get("PLAN_DIR", "/tmp/concert-plans")))
