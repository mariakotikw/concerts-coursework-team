import hashlib
import hmac
import os
import secrets
import time

from fastapi import Cookie, HTTPException, Response, APIRouter
from pydantic import BaseModel

router = APIRouter()


def sign(value, key="SIGNING_KEY"):
    return hmac.new(
        os.environ[key].encode(), value.encode(), hashlib.sha256
    ).hexdigest()


def token(kind, number):
    value = f"{kind}.{number}"
    return f"{number}.{sign(value)}"


def unpack(kind, value):
    number = (value or "").split(".")[0]
    if number.isascii() and number.isdigit() and len(number) <= 12:
        if secrets.compare_digest(value.encode(), token(kind, int(number)).encode()):
            return int(number)
    return 0


def organizer(session: str = Cookie(default="")):
    if unpack("session", session) <= time.time():
        raise HTTPException(401, "Войдите как организатор")


def order_id(value):
    number = unpack("order", value)
    if not number:
        raise HTTPException(404, "Заказ не найден")
    return number


class Login(BaseModel):
    password: str


@router.post("/admin/session")
def login(data: Login, response: Response):
    salt, expected = os.environ["ADMIN_HASH"].split(":")
    digest = hashlib.pbkdf2_hmac(
        "sha256", data.password.encode(), bytes.fromhex(salt), 300000
    )
    if not secrets.compare_digest(digest.hex(), expected):
        raise HTTPException(401, "Неверный пароль")
    response.set_cookie(
        "session",
        token("session", int(time.time()) + 3600),
        secure=True,
        httponly=True,
        samesite="strict",
        max_age=3600,
    )
    return {"ok": True}
