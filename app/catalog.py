from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, AwareDatetime
from psycopg import errors

from .access import organizer
from .db import connect

router = APIRouter()
MSK = ZoneInfo("Europe/Moscow")
Entity = Literal["venue", "concert", "ticket_category", "concert_category"]
Text = Annotated[str, Field(min_length=1, max_length=200)]


def period(start: date = Query(alias="from"), end: date = Query(alias="to")):
    if start > end or end == date.max:
        raise HTTPException(422, "Проверьте границы периода")
    return (
        datetime.combine(start, time.min, MSK),
        datetime.combine(end + timedelta(days=1), time.min, MSK),
    )


@router.get("/concerts")
def poster(
    dates=Depends(period),
    sort: Literal["asc", "desc"] = "asc",
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    query = f"""
        SELECT c.id AS concert_id, c.title, c.starts_at, v.name AS venue,
               k.name AS category, a.category_id, a.price, a.available
        FROM concert c
        JOIN venue v ON v.id = c.venue_id
        JOIN availability a ON a.concert_id = c.id
        JOIN ticket_category k ON k.id = a.category_id
        WHERE c.starts_at >= greatest(%s, statement_timestamp()) AND c.starts_at < %s
        ORDER BY c.starts_at {sort}, c.id, k.id
        LIMIT %s OFFSET %s
    """
    with connect() as db:
        return db.execute(query, (*dates, limit, offset)).fetchall()


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Venue(Item):
    name: Text
    address: Text


class Concert(Item):
    title: Text
    starts_at: AwareDatetime
    venue_id: PositiveInt


class Category(Item):
    name: Text


class Pair(Item):
    price: Annotated[
        int, Field(ge=100, le=100_000_000, multiple_of=100, description="Цена в копейках, кратная рублю")
    ]
    quota: PositiveInt


class Change(Item):
    entity: Entity
    action: Literal["create", "update", "delete"]
    id: PositiveInt | None = None
    concert_id: PositiveInt | None = None
    category_id: PositiveInt | None = None
    fields: Venue | Concert | Category | Pair | None = None


models = {
    "venue": Venue,
    "concert": Concert,
    "ticket_category": Category,
    "concert_category": Pair,
}


@router.get("/catalog", dependencies=[Depends(organizer)])
def catalog(
    entity: Entity,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    search: str = Query("", max_length=200),
    sort: Literal["asc", "desc"] = "asc",
):
    # У каждой таблицы свой фиксированный набор полей поиска и сортировки.
    fields, order = {
        "venue": (["id", "name", "address"], ["name", "id"]),
        "concert": (["id", "title", "venue_id"], ["starts_at", "id"]),
        "ticket_category": (["id", "name"], ["name", "id"]),
        "concert_category": (
            ["concert_id", "category_id"],
            ["concert_id", "category_id"],
        ),
    }[entity]
    conditions = " OR ".join(f"{field}::text ILIKE %s" for field in fields)
    order_by = ", ".join(f"{field} {sort}" for field in order)
    params = [f"%{search}%"] * len(fields) + [limit, offset]
    with connect() as db:
        return db.execute(
            f"SELECT * FROM {entity} WHERE {conditions} ORDER BY {order_by} LIMIT %s OFFSET %s",
            params,
        ).fetchall()


@router.post("/catalog", dependencies=[Depends(organizer)])
def change(data: Change):
    pair = data.entity == "concert_category"
    keys = ["concert_id", "category_id"] if pair else ["id"]
    key = {k: getattr(data, k) for k in keys}
    supplied = {
        k for k in ("id", "concert_id", "category_id") if getattr(data, k) is not None
    }
    required = set(keys) if pair or data.action != "create" else set()
    if supplied != required:
        raise HTTPException(422, "Укажите ключ выбранной записи")
    if data.action == "delete":
        if data.fields is not None:
            raise HTTPException(422, "Для удаления достаточно ключа")
        fields = {}
    elif not isinstance(data.fields, models[data.entity]):
        raise HTTPException(422, "Поля не соответствуют справочнику")
    else:
        fields = data.fields.model_dump()
    # Имена таблиц и столбцов берём только из Literal и моделей выше.
    table = data.entity
    where = " AND ".join(f"{k} = %s" for k in keys)
    if data.action == "create":
        values = {**(key if pair else {}), **fields}
        columns = ", ".join(values)
        slots = ", ".join(["%s"] * len(values))
        query = f"INSERT INTO {table} ({columns}) VALUES ({slots})"
        args = list(values.values())
    elif data.action == "update":
        assignments = ", ".join(f"{k} = %s" for k in fields)
        query = f"UPDATE {table} SET {assignments} WHERE {where}"
        args = [*fields.values(), *key.values()]
    else:
        query = f"DELETE FROM {table} WHERE {where}"
        args = list(key.values())

    with connect() as db:
        try:
            row = db.execute(query + " RETURNING " + ", ".join(keys), args).fetchone()
        except errors.ForeignKeyViolation:
            if data.action == "delete":
                raise HTTPException(409, "Запись используется")
            raise HTTPException(422, "Проверьте ссылки на справочники")
        if row is None:
            raise HTTPException(422, "Запись не найдена")
        return row
