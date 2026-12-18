import argparse
from datetime import datetime, timezone
from pathlib import Path
import psycopg

SQL = (Path(__file__).resolve().parents[1] / "sql/seed.sql").read_text()


def seed(db, n, base):
    with db.transaction():
        db.execute(
            "LOCK TABLE venue,concert,ticket_category,customer IN SHARE ROW EXCLUSIVE MODE"
        )
        if db.execute(
            "SELECT EXISTS(SELECT FROM venue) OR EXISTS(SELECT FROM ticket_category) OR EXISTS(SELECT FROM customer)"
        ).fetchone()[0]:
            raise ValueError("Для демонабора нужна пустая БД")
        # После неудачной загрузки nextval мог продвинуться даже при откате.
        for table in (
            "venue",
            "concert",
            "ticket_category",
            "customer",
            "ticket_order",
            "ticket",
        ):
            db.execute(f"ALTER SEQUENCE {table}_id_seq RESTART WITH 1")
        db.execute(
            "CREATE TEMP TABLE seed_options(n integer,base timestamptz) ON COMMIT DROP"
        )
        db.execute("INSERT INTO seed_options VALUES (%s,%s)", (n, base))
        db.execute(SQL)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--orders", type=int, default=1000)
    p.add_argument(
        "--base",
        type=datetime.fromisoformat,
        default=datetime.now(timezone.utc).replace(microsecond=0),
    )
    args = p.parse_args()
    if args.orders < 1 or args.base.tzinfo is None:
        p.error("Нужны положительное число заказов и время с часовым поясом")
    with psycopg.connect("") as db:
        seed(db, args.orders, args.base)
