-- Старым заказам точное время создания неизвестно. Не подменяем его датой миграции.
ALTER TABLE ticket_order ADD COLUMN created_at timestamptz;
ALTER TABLE ticket_order ALTER COLUMN created_at SET DEFAULT clock_timestamp();
