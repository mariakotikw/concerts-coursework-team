"""Запускается владельцем БД. Пакет новых версий применяется атомарно."""

import os
from pathlib import Path
import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]


def migrate(db):
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(18062026)")
        if not db.execute(
            "SELECT 1 FROM pg_roles WHERE rolname='ticket_app'"
        ).fetchone():
            db.execute(
                sql.SQL("CREATE ROLE ticket_app LOGIN PASSWORD {}").format(
                    sql.Literal(os.environ["APP_PASSWORD"])
                )
            )
        db.execute("CREATE TABLE IF NOT EXISTS schema_version(name text PRIMARY KEY)")
        for path in sorted((ROOT / "sql" / "migrations").glob("0*.sql")):
            if not db.execute(
                "SELECT 1 FROM schema_version WHERE name=%s", (path.name,)
            ).fetchone():
                db.execute(path.read_text())
                db.execute("INSERT INTO schema_version VALUES(%s)", (path.name,))


if __name__ == "__main__":
    with psycopg.connect("", autocommit=True) as db:
        migrate(db)
