"""Запускает испытание в отдельной временной базе владельца и удаляет её."""

import os
import secrets
import subprocess
import sys
import psycopg
from psycopg import sql


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("test", "benchmark"):
        sys.exit("python -m scripts.lab test | benchmark [число заказов]")
    name = "concert_lab_" + secrets.token_hex(6)
    with psycopg.connect("", autocommit=True) as db:
        db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            env = dict(
                os.environ,
                PGDATABASE=name,
                LAB_DATABASE=name,
                SIGNING_KEY=secrets.token_hex(32),
                PROVIDER_KEY=secrets.token_hex(32),
            )
            subprocess.run(
                [sys.executable, "-m", "scripts.migrate"], env=env, check=True
            )
            cmd = (
                ["unittest", "-v", "tests.test_system"]
                if sys.argv[1] == "test"
                else ["scripts.benchmark", *sys.argv[2:]]
            )
            subprocess.run([sys.executable, "-m", *cmd], env=env, check=True)
        finally:
            db.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


if __name__ == "__main__":
    main()
