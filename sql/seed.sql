-- seed_options содержит число заказов n и опорное время base.
INSERT INTO venue(name, address) VALUES
    ('Джаз-клуб', 'Москва, ул. Садовая, 7'),
    ('Камерный зал', 'Москва, ул. Лесная, 5');
INSERT INTO ticket_category(name) VALUES ('Танцпол'), ('VIP'), ('Балкон');

-- По два концерта в день на каждой площадке, в 16:00 и 19:00 по Москве.
INSERT INTO concert(venue_id, title, starts_at)
SELECT 1 + i % 2,
       (ARRAY['Вечер джаза', 'Камерные струны', 'Акустический концерт', 'Музыка кино'])[1 + i % 4],
       ((base AT TIME ZONE 'Europe/Moscow')::date + (i / 4 + 1)
        + time '16:00' + (i % 4 / 2) * interval '3 hours') AT TIME ZONE 'Europe/Moscow'
FROM seed_options, generate_series(0, 99) i;

INSERT INTO concert_category(concert_id, category_id, price, quota)
SELECT c.id, k.id, 100000 + 50000 * k.id, greatest(200, (SELECT n / 100 FROM seed_options))
FROM concert c CROSS JOIN ticket_category k;

INSERT INTO customer(name, email)
SELECT (ARRAY['Анна', 'Павел', 'Мария', 'Илья'])[1 + i % 4] || ' ' ||
       (ARRAY['Ким', 'Грин', 'Ли', 'Фрей', 'Чен'])[1 + i % 5],
       'buyer' || i || '@example.org'
FROM seed_options, generate_series(1, least(n, 1000)) i;

-- На каждые пять заказов приходятся две продажи. Исход открытой оплаты
-- воспроизводится через имитатор при оформлении нового заказа.
WITH sample AS (
    SELECT i, 1 + (i - 1) % least(n, 1000) AS customer_id,
           1 + (i - 1) % 100 AS concert_id,
           1 + ((i - 1) / 100) % 3 AS category_id,
           base - ((i / 5) % 30) * interval '1 day' - interval '2 minutes' AS created_at,
           (ARRAY['paid','paid','reserved','expired','expired'])[1 + (i + (i-1)/100) % 5] AS status
    FROM seed_options, generate_series(1, n) i
)
INSERT INTO ticket_order(customer_id, concert_id, category_id, quantity, agreed_price,
                         reserved_until, status, created_at)
SELECT customer_id, concert_id, category_id, 1 + i % 2,
       price - CASE WHEN i % 4 = 0 THEN 5000 ELSE 0 END,
       created_at + interval '15 minutes', status, created_at
FROM sample JOIN concert_category USING (concert_id, category_id)
ORDER BY i;

INSERT INTO payment(order_id, provider_payment_id, amount, paid_at)
SELECT id, 'seed-' || id, agreed_price * quantity, created_at + interval '2 minutes'
FROM ticket_order WHERE status = 'paid';

INSERT INTO ticket(order_id, code)
SELECT o.id, md5('ticket-' || o.id || '-' || i)::uuid
FROM ticket_order o, generate_series(1, o.quantity) i
WHERE o.status = 'paid';

REFRESH MATERIALIZED VIEW concert_totals;
