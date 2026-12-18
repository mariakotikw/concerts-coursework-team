from typing import Annotated
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, PositiveInt, ConfigDict
from .access import order_id, token as sign_token
from .db import connect

router = APIRouter()


class Reservation(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    concert_id: PositiveInt
    category_id: PositiveInt
    quantity: Annotated[int, Field(gt=0, le=100)]
    name: Annotated[str, Field(min_length=1, max_length=200)]
    email: Annotated[str, Field(pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$", max_length=254)]


@router.post("/orders", status_code=201)
def reserve(data: Reservation):
    with connect() as db:
        o = db.execute(
            "SELECT * FROM reserve(%s,%s,%s,%s,%s)",
            (data.concert_id, data.category_id, data.quantity, data.name, data.email),
        ).fetchone()
    token = sign_token("order", o["id"])
    return {
        "id": o["id"],
        "token": token,
        "url": f"/?order={token}",
        "status": o["status"],
        "amount": o["agreed_price"] * o["quantity"],
        "reserved_until": o["reserved_until"],
    }


@router.get("/orders/{token}")
def detail(token: str):
    oid = order_id(token)
    with connect() as db:
        row = db.execute(
            """
            SELECT o.id, c.title, k.name AS category, o.quantity, o.reserved_until,
                   o.agreed_price * o.quantity AS amount,
                   CASE WHEN o.status = 'reserved' AND o.reserved_until <= now()
                        THEN 'expired' ELSE o.status END AS status,
                   ARRAY(SELECT code FROM ticket WHERE order_id = o.id ORDER BY id) AS tickets
            FROM ticket_order o
            JOIN concert c ON c.id = o.concert_id
            JOIN ticket_category k ON k.id = o.category_id
            WHERE o.id = %s
            """,
            (oid,),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Заказ не найден")
    return row


def begin_payment(oid):
    # Заканчиваем транзакцию до сетевого запроса к провайдеру.
    with connect() as db:
        return db.execute("SELECT * FROM begin_payment(%s)", (oid,)).fetchone()


def pending_orders():
    with connect() as db:
        return [
            r["id"]
            for r in db.execute("SELECT id FROM ticket_order WHERE status='paying'")
        ]


def settle(oid, result):
    if result["order_id"] != oid:
        raise HTTPException(409, "Номер заказа не совпал")
    with connect() as db:
        return db.execute(
            "SELECT settle(%s,%s,%s,%s,%s,%s) AS status",
            (
                oid,
                result["outcome"],
                result.get("pid"),
                result.get("amount"),
                result.get("currency"),
                result.get("checked_at" if result["outcome"] == "missing" else "paid_at"),
            ),
        ).fetchone()
