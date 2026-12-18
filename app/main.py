from contextlib import asynccontextmanager
from threading import Event, Thread
from pathlib import Path
import httpx
import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from . import access, catalog, orders, payments, reports


@asynccontextmanager
async def lifespan(app):
    stop = Event()
    worker = Thread(target=payments.poll, args=(stop,), daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join(timeout=4)


app = FastAPI(title="Продажа билетов на концерты", lifespan=lifespan)
for module in (access, catalog, orders, payments, reports):
    app.include_router(module.router)
static = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=static), name="static")


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(
        static / "index.html", headers={"Referrer-Policy": "no-referrer"}
    )


@app.exception_handler(psycopg.Error)
async def database_error(request: Request, error: psycopg.Error):
    code = error.sqlstate or ""
    if code == "P0001":
        status, message = 409, error.diag.message_primary
    elif code == "23505":
        status, message = 409, "Запись уже существует или используется"
    elif code.startswith(("22", "23")):
        status, message = 422, "Проверьте значения полей и ссылки на справочники"
    elif code == "P0002":
        status, message = 404, "Заказ не найден"
    else:
        status, message = 503, "Операция временно недоступна, повторите запрос"
    return JSONResponse({"detail": message}, status_code=status)


@app.exception_handler(httpx.HTTPError)
async def provider_error(request: Request, error: httpx.HTTPError):
    return JSONResponse(
        {"detail": "Платёжный сервис временно недоступен"}, status_code=503
    )
