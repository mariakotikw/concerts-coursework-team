CREATE INDEX orders_pair ON ticket_order(concert_id,category_id);
CREATE INDEX payments_date ON payment(paid_at);
CREATE INDEX tickets_order ON ticket(order_id);
