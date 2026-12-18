"""Пакетная загрузка пар. Ошибка указывает строку и отменяет весь файл."""

import csv
import sys
import psycopg


def load(db, source):
    rows = csv.DictReader(source)
    if rows.fieldnames != ["concert_id", "category_id", "price", "quota"]:
        raise ValueError("Ожидается заголовок concert_id,category_id,price,quota")
    with db.transaction():
        for row in rows:
            try:
                if None in row:
                    raise ValueError("лишняя колонка")
                values = [int(row[k]) for k in rows.fieldnames]
                if values[2] % 100:
                    raise ValueError("Цена в копейках должна быть кратна 100")
                db.execute(
                    "INSERT INTO concert_category(concert_id,category_id,price,quota) VALUES(%s,%s,%s,%s)",
                    values,
                )
            except (TypeError, ValueError, psycopg.Error) as error:
                raise ValueError(f"Строка {rows.line_num}: {error}") from error


if __name__ == "__main__":
    try:
        with psycopg.connect("") as db, open(
            sys.argv[1], encoding="utf-8-sig", newline=""
        ) as source:
            load(db, source)
    except ValueError as error:
        sys.exit(str(error))
