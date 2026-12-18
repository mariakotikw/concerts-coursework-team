"""Даты включают оба выбранных дня по Москве. Правая граница SQL исключается."""

from fastapi import APIRouter, Depends, HTTPException
from .access import organizer
from .catalog import period
from .db import connect

router = APIRouter(prefix="/reports", dependencies=[Depends(organizer)])

queries = {
    # sales содержит одну строку на платёж независимо от числа билетов.
    "sales": """
        SELECT coalesce(sum(tickets), 0)::bigint AS tickets,
               coalesce(sum(amount), 0)::bigint AS amount
        FROM sales
        WHERE paid_at >= %s AND paid_at < %s
    """,
    "daily": """
        WITH days AS (
            SELECT (paid_at AT TIME ZONE 'Europe/Moscow')::date AS day,
                   sum(amount) AS revenue
            FROM payment
            WHERE paid_at >= %s AND paid_at < %s
            GROUP BY day
        )
        SELECT day, revenue,
               sum(revenue) OVER (ORDER BY day) AS cumulative,
               revenue - lag(revenue) OVER (ORDER BY day) AS change
        FROM days
        ORDER BY day
    """,
    "ranking": """
        WITH categories AS (
            SELECT concert_id, category_id, sum(amount) AS revenue
            FROM sales
            WHERE paid_at >= %s AND paid_at < %s
            GROUP BY concert_id, category_id
        ), ranked AS (
            SELECT *, rank() OVER (PARTITION BY concert_id ORDER BY revenue DESC) AS place
            FROM categories
        )
        SELECT c.title, c.starts_at, k.name, r.revenue, r.place
        FROM ranked r
        JOIN concert c ON c.id = r.concert_id
        JOIN ticket_category k ON k.id = r.category_id
        ORDER BY c.id, r.place, k.id
    """,
    "unsold": """
        SELECT c.title, c.starts_at, k.name
        FROM concert_category cc
        JOIN concert c ON c.id = cc.concert_id
        JOIN ticket_category k ON k.id = cc.category_id
        WHERE c.starts_at >= %s AND c.starts_at < %s
          AND NOT EXISTS (
              SELECT 1 FROM sales s
              WHERE s.concert_id = c.id AND s.category_id = k.id
          )
        ORDER BY c.id, k.id
    """,
    "multi": """
        SELECT concert_id, count(*) AS group_orders, sum(tickets)::bigint AS tickets
        FROM sales
        WHERE paid_at >= %s AND paid_at < %s AND tickets > 1
        GROUP BY concert_id
        HAVING count(*) >= 2
        ORDER BY group_orders DESC, concert_id
    """,
    "venues": """
        SELECT v.name, count(s.order_id) AS orders, coalesce(sum(s.amount), 0) AS amount
        FROM venue v
        LEFT JOIN concert c ON c.venue_id = v.id
        LEFT JOIN sales s ON s.concert_id = c.id AND s.paid_at >= %s AND s.paid_at < %s
        GROUP BY v.id
        ORDER BY amount DESC, v.id
    """,
    "active_reservations": """
        SELECT c.title, c.starts_at, k.name
        FROM concert_category cc
        JOIN concert c ON c.id = cc.concert_id
        JOIN ticket_category k ON k.id = cc.category_id
        WHERE EXISTS (
            SELECT 1 FROM ticket_order o
            WHERE o.concert_id = c.id AND o.category_id = k.id
              AND o.status IN ('reserved', 'paying')
              AND occupies_quota(o.status, o.reserved_until, statement_timestamp())
              AND o.reserved_until >= %s AND o.reserved_until < %s
        )
        ORDER BY c.id, k.id
    """,
    "demand": """
        SELECT c.title, c.starts_at, k.name, a.quota, a.available, a.quota - a.available AS occupied
        FROM availability a
        JOIN concert c ON c.id = a.concert_id
        JOIN ticket_category k ON k.id = a.category_id
        WHERE c.starts_at >= %s AND c.starts_at < %s
        ORDER BY a.available, c.id, k.id
    """,
}


@router.get("/sales")
def sales(dates=Depends(period)):
    with connect() as db:
        return db.execute(queries["sales"], dates).fetchone()


@router.get("/analysis/{name}")
def analysis(name: str, dates=Depends(period)):
    if name not in queries:
        raise HTTPException(404, "Неизвестный отчёт")
    with connect() as db:
        return db.execute(queries[name], dates).fetchall()
