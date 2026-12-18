import hashlib
from datetime import datetime, timezone
import io
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import psycopg
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from app import payments
from simulator import provider
from app.access import sign, token
from app.main import app
from app.reports import queries
from scripts.import_csv import load


class System(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("LAB_DATABASE") != os.environ["PGDATABASE"]:
            raise RuntimeError("Используйте scripts.lab test")
        cls.temp = tempfile.TemporaryDirectory()
        salt = b"test-salt"
        digest = hashlib.pbkdf2_hmac("sha256", b"demo", salt, 300000).hex()
        cls.settings = patch.dict(
            os.environ,
            ADMIN_HASH=salt.hex() + ":" + digest,
            SHOP_URL="https://testserver",
            CHECKOUT_URL="https://provider",
            PROVIDER_FILE=str(Path(cls.temp.name) / "provider.sqlite"),
        )
        cls.settings.start()
        cls.api = TestClient(app, base_url="https://testserver")
        cls.api.post("/admin/session", json={"password": "demo"}).raise_for_status()
        cls.gateway = TestClient(provider.app, base_url="https://provider")

        def local_provider(method, oid, **kwargs):
            result = cls.gateway.request(
                method,
                f"/sessions/{oid}",
                headers={"X-Provider-Key": os.environ["PROVIDER_KEY"]},
                **kwargs,
            )
            result.raise_for_status()
            return result.json()

        cls.adapter = patch.object(payments, "provider", local_provider)
        cls.adapter.start()

        def notify(oid):
            cls.api.post(
                "/payments/callback",
                json={"order_id": oid},
                headers={"X-Signature": sign(str(oid), "PROVIDER_KEY")},
            ).raise_for_status()

        cls.notice = patch.object(provider, "notify", notify)
        cls.notice.start()

        def app_connect():
            return psycopg.connect(
                "",
                user="ticket_app",
                password=os.environ["APP_PASSWORD"],
                row_factory=dict_row,
            )

        cls.patches = [
            patch("app." + name + ".connect", app_connect) for name in ("catalog", "orders", "reports")
        ]
        for item in cls.patches:
            item.start()

    @classmethod
    def tearDownClass(cls):
        cls.api.close()
        for item in cls.patches:
            item.stop()
        cls.gateway.close()
        cls.adapter.stop()
        cls.notice.stop()
        cls.settings.stop()
        cls.temp.cleanup()

    def setUp(self):
        self.db = psycopg.connect("", autocommit=True)
        self.addCleanup(self.db.close)
        self.v = self.db.execute(
            "INSERT INTO venue(name,address) VALUES('Зал','Москва') RETURNING id"
        ).fetchone()[0]
        self.c = self.db.execute(
            "INSERT INTO concert(venue_id,title,starts_at) VALUES(%s,'Джаз',now()+interval '1 day') RETURNING id",
            (self.v,),
        ).fetchone()[0]
        self.k = self.db.execute(
            "INSERT INTO ticket_category(name) VALUES(%s) RETURNING id",
            (f"Места {self.c}",),
        ).fetchone()[0]
        self.db.execute("INSERT INTO concert_category VALUES(%s,%s,150000,5)", (self.c, self.k))
        self.data = dict(
            concert_id=self.c,
            category_id=self.k,
            name="Покупатель",
            email="buyer@example.org",
            quantity=2,
        )

    def reserve(self, **fields):
        response = self.api.post("/orders", json={**self.data, **fields})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def checkout(self, order, action="pay"):
        response = self.api.post("/orders/" + order["token"] + "/payment")
        response.raise_for_status()
        url = response.json()["url"]
        self.gateway.get(url).raise_for_status()
        self.gateway.post(url + "/" + action).raise_for_status()

    def test_purchase_replay_and_privacy(self):
        o = self.reserve()
        path = "/orders/" + o["token"]
        self.assertEqual(self.api.get(path + "0").status_code, 404)
        self.db.execute("UPDATE concert_category SET price=170000 WHERE concert_id=%s", (self.c,))
        self.assertEqual(self.api.get(path).json()["amount"], 300000)
        first = self.api.post(path + "/payment").json()
        self.assertEqual(first, self.api.post(path + "/payment").json())
        page = self.gateway.get(first["url"]).raise_for_status()
        self.assertIn("К оплате 3 000 ₽</p>", page.text.replace("\u00a0", " "))
        self.assertEqual(self.gateway.post(first["url"] + "0/pay").status_code, 404)
        self.assertEqual(self.api.post(path + "0/payment").status_code, 404)
        self.checkout(o)
        before = self.api.get(path).json()
        self.assertEqual(before["status"], "paid")
        self.assertEqual(len(set(before["tickets"])), 2)

        def confirm():
            self.api.post(
                "/payments/callback",
                json={"order_id": o["id"]},
                headers={"X-Signature": sign(str(o["id"]), "PROVIDER_KEY")},
            ).raise_for_status()

        for _ in range(8):
            confirm()
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(confirm) for _ in range(2)]
            for call in calls:
                call.result()
        self.assertEqual(before, self.api.get(path).json())
        self.assertEqual(
            self.api.post("/payments/callback", json={"order_id": o["id"]}).status_code,
            401,
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM payment WHERE order_id=%s", (o["id"],)).fetchone()[0],
            1,
        )

    def test_catalog_crud(self):
        item = {
            "entity": "venue",
            "action": "create",
            "fields": {"name": "Клуб", "address": "Лесная, 1"},
        }
        self.assertEqual(TestClient(app).post("/catalog", json=item).status_code, 401)
        item["id"] = self.api.post("/catalog", json=item).json()["id"]
        item["action"] = "update"
        item["fields"]["name"] = "Новый клуб"
        self.api.post("/catalog", json=item).raise_for_status()
        rows = self.api.get("/catalog", params={"entity": "venue", "limit": 200}).json()
        self.assertIn("Новый клуб", [r["name"] for r in rows])
        self.assertEqual(
            self.api.post(
                "/catalog",
                json={"entity": "venue", "action": "delete", "id": item["id"]},
            ).status_code,
            200,
        )
        for query in (
            "UPDATE concert_category SET quota=4 WHERE concert_id=%s",
            "UPDATE concert SET starts_at=now() WHERE id=%s",
        ):
            with self.assertRaises(psycopg.errors.RaiseException):
                self.db.execute(query, (self.c,))
        self.assertEqual(self.api.post("/orders", json={**self.data, "quantity": 0}).status_code, 422)

    def test_close_without_payment(self):
        o = self.reserve()
        path = "/orders/" + o["token"]
        self.assertEqual(self.gateway.get("/sessions/1").status_code, 401)
        self.checkout(o, "close")
        self.assertEqual(self.api.get(path).json()["status"], "expired")
        self.assertEqual(
            self.db.execute("SELECT available FROM availability WHERE concert_id=%s", (self.c,)).fetchone()[
                0
            ],
            5,
        )
        self.assertEqual(self.api.get(path).json()["tickets"], [])
        fresh = self.reserve()
        self.api.post("/orders/" + fresh["token"] + "/payment").raise_for_status()
        dates = self.db.execute(
            "SELECT (reserved_until AT TIME ZONE 'Europe/Moscow')::date FROM ticket_order WHERE id=%s",
            (fresh["id"],),
        ).fetchone()[0]
        rows = self.api.get(
            "/reports/analysis/active_reservations",
            params={"from": str(dates), "to": str(dates)},
        ).json()
        self.assertIn(("Джаз", f"Места {self.c}"), [(r["title"], r["name"]) for r in rows])

    def test_refund(self):
        o = self.reserve()
        path = "/orders/" + o["token"]
        self.api.post(path + "/payment").raise_for_status()
        self.db.execute("UPDATE ticket_order SET reserved_until=now() WHERE id=%s", (o["id"],))
        with self.assertRaises(psycopg.errors.RaiseException):
            self.db.execute(
                "SELECT settle(id,'paid','late',300000,'RUB',reserved_until) FROM ticket_order WHERE id=%s",
                (o["id"],),
            )

        def stock():
            return self.db.execute(
                "SELECT available FROM availability WHERE concert_id=%s", (self.c,)
            ).fetchone()[0]

        self.assertEqual(stock(), 3)
        self.db.execute("SELECT settle(%s,'refunded',NULL,NULL,NULL,NULL)", (o["id"],))
        self.assertEqual(stock(), 5)
        self.assertEqual(self.api.get(path).json()["status"], "expired")

    def test_reserve_rollback(self):
        before = self.db.execute("SELECT count(*) FROM customer").fetchone()
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.db.execute(
                "SELECT * FROM reserve(%s,%s,0,'Иван','i@example.org')",
                (self.c, self.k),
            )
        self.assertEqual(before, self.db.execute("SELECT count(*) FROM customer").fetchone())

    def test_import_rollback(self):
        k = self.db.execute(
            "INSERT INTO ticket_category(name) VALUES('Для импорта') RETURNING id"
        ).fetchone()[0]
        with self.assertRaisesRegex(ValueError, "кратна 100"):
            load(self.db, io.StringIO(f"concert_id,category_id,price,quota\n{self.c},{k},150,5\n"))
        rows = io.StringIO(f"concert_id,category_id,price,quota\n{self.c},{k},100,5\n{self.c},{k},0,3\n")
        with self.assertRaisesRegex(ValueError, "Строка 3"):
            load(self.db, rows)
        self.assertIsNone(
            self.db.execute("SELECT FROM concert_category WHERE category_id=%s", (k,)).fetchone()
        )

    def test_reports(self):
        # Исторический контрольный набор. Две продажи внутри периода и две на границах снаружи.
        self.db.execute("UPDATE concert_category SET quota=10 WHERE concert_id=%s", (self.c,))
        for n, at in [
            (1, "2001-01-31 23:59:59+03"),
            (2, "2001-02-01 00:00+03"),
            (1, "2001-02-02 23:59:59+03"),
            (1, "2001-02-03 00:00+03"),
        ]:
            o = self.reserve(quantity=n)
            self.db.execute(
                "UPDATE ticket_order SET agreed_price=%s WHERE id=%s",
                (300000 // n, o["id"]),
            )
            self.checkout(o)
            self.db.execute(
                "UPDATE ticket_order SET created_at=%s::timestamptz-interval '2 min', reserved_until=%s::timestamptz+interval '13 min' WHERE id=%s",
                (at, at, o["id"]),
            )
            self.db.execute("UPDATE payment SET paid_at=%s WHERE order_id=%s", (at, o["id"]))
        q = {"from": "2001-02-01", "to": "2001-02-02"}
        self.assertEqual(
            self.api.get("/reports/sales", params=q).json(),
            {"tickets": 3, "amount": 600000},
        )
        daily = self.api.get("/reports/analysis/daily", params=q).json()
        self.assertEqual([int(d["cumulative"]) for d in daily], [300000, 600000])
        ranking = self.api.get("/reports/analysis/ranking", params=q).json()
        self.assertEqual([(int(r["revenue"]), r["place"]) for r in ranking], [(600000, 1)])
        self.assertEqual(self.api.get("/reports/analysis/multi", params=q).json(), [])
        # Второй групповой заказ на тот же концерт появляется в отчёте.
        extra = self.reserve()
        self.checkout(extra)
        self.db.execute(
            "UPDATE payment SET paid_at='2001-02-02 12:00+03' WHERE order_id=%s",
            (extra["id"],),
        )
        self.assertEqual(
            self.api.get("/reports/analysis/multi", params=q).json(),
            [{"concert_id": self.c, "group_orders": 2, "tickets": 4}],
        )
        for name in queries:
            self.api.get("/reports/analysis/" + name, params=q).raise_for_status()

    def test_concurrent_last_ticket(self):
        # HTTP-клиент для каждого вызова открывает собственное соединение с БД.
        for i in range(20):
            k = self.db.execute(
                "INSERT INTO ticket_category(name) VALUES(%s) RETURNING id",
                (f"Последний {i}",),
            ).fetchone()[0]
            self.db.execute("INSERT INTO concert_category VALUES(%s,%s,150000,1)", (self.c, k))
            barrier = threading.Barrier(2)

            def reserve():
                barrier.wait(timeout=10)
                return self.api.post(
                    "/orders", json={**self.data, "category_id": k, "quantity": 1}
                ).status_code

            before = self.db.execute("SELECT count(*) FROM customer").fetchone()[0]
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = [pool.submit(reserve) for _ in range(2)]
                self.assertEqual(sorted(f.result() for f in results), [201, 409])
            self.assertEqual(
                self.db.execute(
                    "SELECT available FROM availability WHERE concert_id=%s AND category_id=%s",
                    (self.c, k),
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                self.db.execute("SELECT count(*) FROM customer").fetchone()[0],
                before + 1,
            )

    def test_deadlines_and_reconciliation(self):
        import httpx

        o = self.reserve()
        path = "/orders/" + o["token"]
        with patch.object(payments, "provider", side_effect=httpx.ReadTimeout("timeout")):
            self.assertEqual(self.api.post(path + "/payment").status_code, 202)
        self.assertEqual(self.api.get(path).json()["status"], "paying")
        self.db.execute("UPDATE ticket_order SET reserved_until=now() WHERE id=%s", (o["id"],))
        self.assertEqual(payments.reconcile(o["id"])["status"], "expired")
        o = self.reserve()
        path = "/orders/" + o["token"]
        self.db.execute("UPDATE ticket_order SET reserved_until=now() WHERE id=%s", (o["id"],))
        self.assertEqual(self.api.post(path + "/payment").status_code, 409)
        self.assertEqual(self.api.get(path).json()["status"], "expired")
        o = self.reserve()
        self.api.post("/orders/" + o["token"] + "/payment").raise_for_status()
        self.db.execute("UPDATE ticket_order SET reserved_until=now() WHERE id=%s", (o["id"],))
        with self.assertRaises(psycopg.errors.RaiseException):
            self.db.execute(
                "SELECT settle(id,'paid','disputed',300000,'USD',reserved_until-interval '1 sec') FROM ticket_order WHERE id=%s",
                (o["id"],),
            )
        self.db.execute(
            "SELECT settle(id,'paid','delayed',300000,'RUB',reserved_until-interval '1 sec') FROM ticket_order WHERE id=%s",
            (o["id"],),
        )
        self.assertEqual(len(self.api.get("/orders/" + o["token"]).json()["tickets"]), 2)

    def test_catalog_filters_and_limits(self):
        for name in ("Клуб Б", "Клуб А", "Театр"):
            self.api.post(
                "/catalog",
                json={"entity": "venue", "action": "create", "fields": {"name": name, "address": "Москва"}},
            ).raise_for_status()

        def names(**filters):
            params = dict(entity="venue", search="Клуб", **filters)
            return [r["name"] for r in self.api.get("/catalog", params=params).json()]

        self.assertEqual(names(), ["Клуб А", "Клуб Б"])
        self.assertEqual(names(sort="desc"), ["Клуб Б", "Клуб А"])
        self.assertEqual(names(limit=1, offset=1), ["Клуб Б"])
        before = self.db.execute("SELECT count(*) FROM customer").fetchone()[0]
        self.db.execute("UPDATE concert_category SET quota=200 WHERE concert_id=%s", (self.c,))
        self.assertEqual(
            self.api.post("/orders", json={**self.data, "quantity": 101}).status_code,
            422,
        )
        self.assertEqual(self.db.execute("SELECT count(*) FROM customer").fetchone()[0], before)
        r = self.api.post(
            "/catalog",
            json={
                "entity": "concert_category",
                "action": "update",
                "concert_id": self.c,
                "category_id": self.k,
                "fields": {"price": 100000001, "quota": 200},
            },
        )
        self.assertEqual(r.status_code, 422)
        self.assertEqual(
            self.db.execute("SELECT price FROM concert_category WHERE concert_id=%s", (self.c,)).fetchone()[
                0
            ],
            150000,
        )

    def test_audit_and_materialized_view(self):
        o = self.reserve()
        self.checkout(o)
        audit = self.db.execute(
            "SELECT entity,operation FROM audit WHERE (after_row->>'id')=%s OR (after_row->>'order_id')=%s ORDER BY id",
            (str(o["id"]), str(o["id"])),
        ).fetchall()
        self.assertEqual(
            audit,
            [
                ("ticket_order", "INSERT"),
                ("ticket_order", "UPDATE"),
                ("payment", "INSERT"),
                ("ticket_order", "UPDATE"),
            ],
        )
        self.assertIsNone(
            self.db.execute("SELECT amount FROM concert_totals WHERE id=%s", (self.c,)).fetchone()
        )
        self.db.execute("REFRESH MATERIALIZED VIEW concert_totals")
        self.assertEqual(
            self.db.execute("SELECT tickets,amount FROM concert_totals WHERE id=%s", (self.c,)).fetchone(),
            (2, 300000),
        )

    def test_public_filters_and_access(self):
        q = {"from": "2000-01-01", "to": "2000-01-01"}
        self.assertEqual(self.api.get("/concerts", params=q).json(), [])
        self.assertEqual(self.api.get("/reports/sales", params=q).json(), {"tickets": 0, "amount": 0})
        self.assertEqual(
            self.api.get("/concerts", params={**q, "from": "2001-01-01"}).status_code,
            422,
        )
        self.assertEqual(TestClient(app).get("/reports/sales", params=q).status_code, 401)
        self.assertEqual(
            self.api.post("/orders", json={**self.data, "category_id": 2147483647}).status_code,
            422,
        )
        with self.db.transaction():
            self.db.execute("SET LOCAL ROLE ticket_app")
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                with self.db.transaction():
                    self.db.execute("DELETE FROM payment")

    def test_payment_discrepancy(self):
        order = self.reserve()
        oid = order["id"]
        self.api.post("/orders/" + order["token"] + "/payment").raise_for_status()
        result = dict(
            order_id=oid,
            pid="original",
            outcome="paid",
            currency="RUB",
            amount=300000,
            paid_at=datetime.now(timezone.utc).isoformat(),
        )

        def callback(**changes):
            with patch.object(payments, "provider", return_value={**result, **changes}):
                return self.api.post(
                    "/payments/callback",
                    json={"order_id": oid},
                    headers={"X-Signature": sign(str(oid), "PROVIDER_KEY")},
                )

        for wrong in (
            {"amount": 1},
            {"currency": "USD"},
            {"order_id": oid + 1},
            {"paid_at": None, "checked_at": result["paid_at"]},
            {"paid_at": order["reserved_until"]},
        ):
            self.assertEqual(callback(**wrong).status_code, 409)
        self.assertEqual(
            self.db.execute("SELECT status FROM ticket_order WHERE id=%s", (oid,)).fetchone()[0],
            "paying",
        )
        self.assertEqual(callback().status_code, 200)
        self.assertEqual(callback(pid="other").status_code, 409)
        self.assertEqual(
            self.db.execute("SELECT provider_payment_id FROM payment WHERE order_id=%s", (oid,)).fetchall(),
            [("original",)],
        )

    def test_callback_retry_after_failure(self):
        o = self.reserve()
        oid = o["id"]
        with patch.object(provider, "notify", lambda oid: None):
            self.checkout(o)

        def notify():
            return self.api.post(
                "/payments/callback",
                json={"order_id": oid},
                headers={"X-Signature": sign(str(oid), "PROVIDER_KEY")},
            )

        self.db.execute("ALTER TABLE ticket ADD CONSTRAINT fail_ticket CHECK (false) NOT VALID")
        try:
            self.assertEqual(notify().status_code, 503)
            self.assertEqual(
                self.db.execute("SELECT status FROM ticket_order WHERE id=%s", (oid,)).fetchone()[0],
                "paying",
            )
            self.assertIsNone(self.db.execute("SELECT FROM payment WHERE order_id=%s", (oid,)).fetchone())
        finally:
            self.db.execute("ALTER TABLE ticket DROP CONSTRAINT fail_ticket")
        self.assertEqual(notify().json(), {"status": "paid"})
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM ticket WHERE order_id=%s", (oid,)).fetchone()[0],
            2,
        )

    def test_expired_session(self):
        api = TestClient(app, base_url="https://testserver")
        api.cookies.set("session", token("session", 1))
        self.assertEqual(api.get("/catalog?entity=venue").status_code, 401)
        self.assertEqual(api.get("/reports/sales?from=2026-01-01&to=2026-01-01").status_code, 401)
        api.close()

    def test_catalog_links(self):
        def change(entity, action, fields=None, **keys):
            return self.api.post(
                "/catalog",
                json=dict(entity=entity, action=action, fields=fields, **keys),
            )

        venue = change("venue", "create", {"name": "Зал A", "address": "Москва, ул. Садовая, 7"}).json()[
            "id"
        ]
        concert = dict(title="Квартет", venue_id=venue, starts_at="2035-01-02T18:00+03:00")
        cid = change("concert", "create", concert).json()["id"]
        kid = change("ticket_category", "create", {"name": "Партер"}).json()["id"]
        keys = dict(concert_id=cid, category_id=kid)
        self.assertEqual(
            change("concert_category", "create", dict(price=150, quota=5), **keys).status_code, 422
        )
        fields = dict(price=100, quota=5)
        self.assertEqual(change("concert_category", "create", fields, **keys).json(), keys)
        self.assertEqual(change("concert_category", "create", fields, **keys).status_code, 409)
        self.assertEqual(
            change("concert_category", "update", dict(price=12000, quota=7), **keys).status_code,
            200,
        )
        self.assertEqual(change("concert_category", "update", fields, **keys).status_code, 409)
        self.assertEqual(
            change("concert", "update", {**concert, "venue_id": self.v}, id=cid).status_code,
            409,
        )
        self.assertEqual(change("concert", "delete", id=cid).status_code, 409)
        self.assertEqual(change("concert_category", "delete", **keys).status_code, 200)
        for entity, key in [
            ("concert", cid),
            ("ticket_category", kid),
            ("venue", venue),
        ]:
            self.assertEqual(change(entity, "delete", id=key).status_code, 200)

    def test_reconciliation_without_callback(self):
        o = self.reserve()
        with patch.object(provider, "notify", lambda oid: None):
            self.checkout(o)
        self.assertEqual(self.api.get("/orders/" + o["token"]).json()["status"], "paying")
        # Одна итерация минутной сверки без ожидания по таймеру.
        stop = Mock()
        stop.wait.side_effect = [False, True]
        stop.is_set.return_value = False
        payments.poll(stop)
        self.assertEqual(self.api.get("/orders/" + o["token"]).json()["status"], "paid")
