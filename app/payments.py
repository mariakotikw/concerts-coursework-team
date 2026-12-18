"""Адаптер учебного провайдера. Состояние заказа меняет только модуль orders."""

import hmac
import logging
import os
import ssl
from threading import Event

import httpx
import psycopg
from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, PositiveInt

from . import orders
from .access import order_id, sign

router = APIRouter()
log = logging.getLogger(__name__)


def provider(method, oid, **kwargs):
    response = httpx.request(
        method,
        f"{os.environ['PROVIDER_URL']}/sessions/{oid}",
        headers={"X-Provider-Key": os.environ["PROVIDER_KEY"]},
        verify=ssl.create_default_context(cafile=os.environ["CA_FILE"]),
        timeout=3,
        **kwargs,
    )
    response.raise_for_status()
    return response.json()


def reconcile(oid):
    # И уведомление, и фоновый опрос только запрашивают достоверный итог.
    result = provider("GET", oid)
    try:
        return orders.settle(oid, result)
    except psycopg.errors.RaiseException:
        log.warning("Расхождение при сверке заказа %s", oid)
        raise HTTPException(409, "Расхождение данных оплаты")
    except psycopg.IntegrityError:
        log.warning("Запись платежа заказа %s отклонена", oid)
        raise HTTPException(503, "Требуется повторная сверка")


def poll(stop: Event):
    while not stop.wait(60):
        try:
            for oid in orders.pending_orders():
                if stop.is_set():
                    return
                try:
                    reconcile(oid)
                except (
                    httpx.HTTPError,
                    psycopg.Error,
                    HTTPException,
                    ValueError,
                    KeyError,
                ):
                    log.warning("Сверка заказа %s будет повторена", oid)
        except psycopg.Error:
            log.warning("База временно недоступна")


@router.post("/orders/{token}/payment")
def start(token: str):
    oid = order_id(token)
    order = orders.begin_payment(oid)
    if order["status"] == "expired":
        raise HTTPException(409, "Срок резерва истёк")
    if order["status"] == "paid":
        return {"status": "paid"}
    try:
        result = provider(
            "PUT",
            oid,
            json={
                "amount": order["agreed_price"] * order["quantity"],
                "currency": "RUB",
                "deadline": order["reserved_until"].isoformat(),
            },
        )
        if result["outcome"] == "open" and result["order_id"] == oid:
            return {"status": "paying", "url": result["url"]}
        return orders.settle(oid, result)
    except httpx.HTTPError:
        return JSONResponse(
            {"status": "paying", "message": "Оплата уточняется"}, status_code=202
        )


class Notice(BaseModel):
    order_id: PositiveInt


@router.post("/payments/callback")
def callback(data: Notice, x_signature: str = Header(default="")):
    expected = sign(str(data.order_id), "PROVIDER_KEY")
    if not hmac.compare_digest(x_signature.encode(), expected.encode()):
        raise HTTPException(401, "Неверная подпись")
    return reconcile(data.order_id)
