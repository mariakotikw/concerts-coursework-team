"""Учебный провайдер. Отдельный процесс и собственное устойчивое хранилище."""

import os
import hmac
import ssl
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import AwareDatetime, BaseModel, PositiveInt
from typing import Literal
from app.access import sign

app = FastAPI(title="Имитатор оплаты")


@contextmanager
def database():
    db = sqlite3.connect(os.environ["PROVIDER_FILE"])
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS session (
                order_id INTEGER PRIMARY KEY,amount INTEGER,deadline TEXT,outcome TEXT,paid_at TEXT)"""
            )
            db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        db.close()


class Session(BaseModel):
    amount: PositiveInt
    currency: Literal["RUB"]
    deadline: AwareDatetime


def result(db, oid):
    row = db.execute("SELECT * FROM session WHERE order_id=?", (oid,)).fetchone()
    if not row:
        return {
            "order_id": oid,
            "outcome": "missing",
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }
    if row["outcome"] == "open" and datetime.now(
        timezone.utc
    ) >= datetime.fromisoformat(row["deadline"]):
        db.execute("UPDATE session SET outcome='closed' WHERE order_id=?", (oid,))
        return result(db, oid)
    return {
        **dict(row),
        "currency": "RUB",
        "pid": f"demo-{oid}",
        "url": f"{os.environ['CHECKOUT_URL']}/checkout/{oid}/{checkout_key(oid)}",
    }


def checkout_key(oid):
    return sign(f"checkout:{oid}", "PROVIDER_KEY")


def service(x_provider_key: str = Header(default="")):
    if not hmac.compare_digest(
        x_provider_key.encode(), os.environ["PROVIDER_KEY"].encode()
    ):
        raise HTTPException(401, "Требуется ключ сервиса")


@app.put("/sessions/{oid}", dependencies=[Depends(service)])
def create(oid: int, data: Session):
    with database() as db:
        if datetime.now(timezone.utc) < data.deadline:
            db.execute(
                "INSERT OR IGNORE INTO session VALUES(?,?,?,'open',NULL)",
                (oid, data.amount, data.deadline.isoformat()),
            )
        return result(db, oid)


@app.get("/sessions/{oid}", dependencies=[Depends(service)])
def read(oid: int):
    with database() as db:
        return result(db, oid)


def notify(oid):
    try:
        httpx.post(
            os.environ["CALLBACK_URL"],
            json={"order_id": oid},
            headers={"X-Signature": sign(str(oid), "PROVIDER_KEY")},
            timeout=3,
            verify=ssl.create_default_context(cafile=os.environ["CA_FILE"]),
        )
    except httpx.HTTPError:
        pass  # Минутная сверка повторно прочитает сохранённое решение.


def check_link(oid: int, key: str):
    if not hmac.compare_digest(key.encode(), checkout_key(oid).encode()):
        raise HTTPException(404, "Сессия не найдена")


@app.get("/checkout/{oid}/{key}", dependencies=[Depends(check_link)])
def checkout(oid: int, key: str):
    with database() as db:
        row = result(db, oid)
    if row["outcome"] != "open":
        raise HTTPException(409, "Сессия закрыта. Вернитесь к заказу.")
    amount = f"{(row['amount'] + 50) // 100:,}".replace(",", " ")
    return HTMLResponse(
        f"""<!doctype html><html lang="ru"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Учебная оплата</title>
    <style>body{{font:18px system-ui;max-width:32em;margin:10vh auto;padding:1em}}
    button{{font:inherit;padding:.6em;margin:.2em 0;cursor:pointer}}</style>
    <h1>Заказ № {oid}</h1><p>К оплате {amount} ₽</p>
    <p>Учебный платёжный сервис. Деньги не списываются.</p>
    <button id="pay">Подтвердить оплату</button>
    <button id="close">Закрыть без оплаты</button><p id="message"></p>
    <script>
    for (const button of document.querySelectorAll('button')) {{
      button.onclick = async () => {{
        try {{
          const r = await fetch(location.pathname + '/' + button.id, {{method:'POST'}});
          if (!r.ok) throw Error();
          location.replace("{os.environ['SHOP_URL']}/?return={oid}");
        }} catch {{
          document.getElementById('message').textContent = 'Обновите статус на странице заказа.';
        }}
      }};
    }}
    </script></html>""",
        headers={"Referrer-Policy": "no-referrer"},
    )


@app.post("/checkout/{oid}/{key}/{action}", dependencies=[Depends(check_link)])
def decide(oid: int, key: str, action: Literal["pay", "close"]):
    with database() as db:
        row = result(db, oid)
        if row["outcome"] == "open":
            now = datetime.now(timezone.utc)
            paid = action == "pay" and now < datetime.fromisoformat(row["deadline"])
            db.execute(
                "UPDATE session SET outcome=?,paid_at=? WHERE order_id=?",
                ("paid" if paid else "closed", now.isoformat() if paid else None, oid),
            )
        row = result(db, oid)
    notify(oid)
    return row
