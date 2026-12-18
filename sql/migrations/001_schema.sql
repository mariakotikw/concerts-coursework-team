CREATE TABLE venue (
    id serial PRIMARY KEY,
    name text NOT NULL CHECK (trim(name) <> ''),
    address text NOT NULL CHECK (trim(address) <> '')
);

CREATE TABLE concert (
    id serial PRIMARY KEY,
    venue_id integer NOT NULL REFERENCES venue,
    title text NOT NULL CHECK (trim(title) <> ''),
    starts_at timestamptz NOT NULL
);

CREATE TABLE ticket_category (
    id serial PRIMARY KEY,
    name text NOT NULL UNIQUE CHECK (trim(name) <> '')
);

CREATE TABLE concert_category (
    concert_id integer REFERENCES concert,
    category_id integer REFERENCES ticket_category,
    price bigint NOT NULL CHECK (price BETWEEN 1 AND 100000000),
    quota integer NOT NULL CHECK (quota > 0),
    PRIMARY KEY (concert_id, category_id)
);

CREATE TABLE customer (
    id serial PRIMARY KEY,
    name text NOT NULL CHECK (trim(name) <> ''),
    email text NOT NULL CHECK (email ~ '^[^[:space:]@]+@[^[:space:]@]+[.][^[:space:]@]+$')
);

CREATE TABLE ticket_order (
    id serial PRIMARY KEY,
    customer_id integer NOT NULL REFERENCES customer,
    concert_id integer NOT NULL,
    category_id integer NOT NULL,
    quantity integer NOT NULL CHECK (quantity BETWEEN 1 AND 100),
    agreed_price bigint NOT NULL CHECK (agreed_price BETWEEN 1 AND 100000000),
    reserved_until timestamptz NOT NULL,
    status text NOT NULL
        CHECK (status IN ('reserved','paying','paid','expired')),
    FOREIGN KEY (concert_id,category_id) REFERENCES concert_category
);

CREATE TABLE payment (
    order_id integer PRIMARY KEY REFERENCES ticket_order,
    provider_payment_id text NOT NULL UNIQUE,
    amount bigint NOT NULL CHECK (amount > 0),
    paid_at timestamptz NOT NULL
);

CREATE TABLE ticket (
    id serial PRIMARY KEY,
    order_id integer NOT NULL REFERENCES ticket_order,
    code uuid NOT NULL UNIQUE DEFAULT gen_random_uuid()
);

-- Аудит заказов и принятых платежей.
CREATE TABLE audit (
    id bigserial PRIMARY KEY, changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    entity text NOT NULL, operation text NOT NULL, before_row jsonb, after_row jsonb
);
CREATE FUNCTION audit_change() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    INSERT INTO audit(entity,operation,before_row,after_row)
    VALUES (TG_TABLE_NAME,TG_OP,to_jsonb(OLD),to_jsonb(NEW));
    RETURN NULL;
END $$;
CREATE TRIGGER order_audit AFTER INSERT OR UPDATE OR DELETE ON ticket_order
FOR EACH ROW EXECUTE FUNCTION audit_change();
CREATE TRIGGER payment_audit AFTER INSERT OR UPDATE OR DELETE ON payment
FOR EACH ROW EXECUTE FUNCTION audit_change();

CREATE FUNCTION guard_pair() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    -- Пока добавляется первая категория, нельзя параллельно перенести концерт.
    IF TG_OP = 'INSERT' THEN
        PERFORM 1 FROM concert WHERE id = NEW.concert_id FOR UPDATE;
    ELSIF NEW.quota < OLD.quota THEN
        RAISE EXCEPTION 'Квоту можно только увеличить';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER check_pair BEFORE INSERT OR UPDATE ON concert_category
FOR EACH ROW EXECUTE FUNCTION guard_pair();
CREATE FUNCTION guard_concert() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.starts_at,NEW.venue_id) IS DISTINCT FROM (OLD.starts_at,OLD.venue_id)
       AND EXISTS (SELECT FROM concert_category WHERE concert_id=OLD.id) THEN
        RAISE EXCEPTION 'У концерта уже есть категории';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER check_concert BEFORE UPDATE ON concert FOR EACH ROW EXECUTE FUNCTION guard_concert();

-- Пока исход платежа неизвестен, место нельзя предложить второму покупателю.
CREATE FUNCTION occupies_quota(state text, deadline timestamptz, moment timestamptz)
RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
    SELECT state IN ('paid', 'paying') OR (state = 'reserved' AND deadline > moment)
$$;

CREATE VIEW availability AS
SELECT cc.*, cc.quota - coalesce((
    SELECT sum(o.quantity) FROM ticket_order o WHERE o.concert_id=cc.concert_id
    AND o.category_id=cc.category_id AND occupies_quota(o.status, o.reserved_until, statement_timestamp())
),0) AS available FROM concert_category cc;

CREATE VIEW sales AS
SELECT p.*, o.concert_id, o.category_id, o.customer_id,
    (SELECT count(*) FROM ticket t WHERE t.order_id=p.order_id) AS tickets
FROM payment p JOIN ticket_order o ON o.id=p.order_id;

CREATE MATERIALIZED VIEW concert_totals AS
SELECT c.id,c.title,coalesce(sum(s.tickets),0)::bigint AS tickets,
       coalesce(sum(s.amount),0)::bigint AS amount
FROM concert c LEFT JOIN sales s ON s.concert_id=c.id GROUP BY c.id;

CREATE FUNCTION reserve(cid integer, cat integer, n integer, buyer text, mail text)
RETURNS ticket_order LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE
    pair concert_category;
    starts timestamptz;
    moment timestamptz;
    used bigint;
    buyer_id integer;
    result ticket_order;
BEGIN
    SELECT * INTO pair FROM concert_category WHERE concert_id=cid AND category_id=cat FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Неизвестная категория концерта' USING ERRCODE='22023';
    END IF;
    -- Время и остаток проверяем после ожидания блокировки.
    moment := clock_timestamp();
    SELECT starts_at INTO starts FROM concert WHERE id=cid;
    SELECT coalesce(sum(quantity),0) INTO used FROM ticket_order
    WHERE concert_id=cid AND category_id=cat AND
      occupies_quota(status, reserved_until, moment);
    IF starts <= moment OR pair.quota - used < n THEN
        RAISE EXCEPTION 'Продажа недоступна';
    END IF;
    INSERT INTO customer(name,email) VALUES(buyer,mail) RETURNING id INTO buyer_id;
    INSERT INTO ticket_order(customer_id,concert_id,category_id,quantity,agreed_price,reserved_until,status)
    VALUES(buyer_id,cid,cat,n,pair.price,least(starts,moment+interval '15 minutes'),'reserved')
    RETURNING * INTO result;
    RETURN result;
END $$;

-- Один порядок блокировок для начала оплаты и её подтверждения.
CREATE FUNCTION locked_order(oid integer) RETURNS ticket_order LANGUAGE plpgsql AS $$
DECLARE result ticket_order;
BEGIN
    PERFORM 1 FROM concert_category cc JOIN ticket_order o USING(concert_id,category_id)
    WHERE o.id=oid FOR UPDATE OF cc;
    SELECT * INTO STRICT result FROM ticket_order WHERE id=oid FOR UPDATE;
    RETURN result;
END $$;

CREATE FUNCTION begin_payment(oid integer) RETURNS ticket_order LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE o ticket_order := locked_order(oid);
BEGIN
    IF o.status='reserved' THEN
        IF o.reserved_until <= clock_timestamp() THEN
            RAISE EXCEPTION 'Срок резерва истёк';
        END IF;
        UPDATE ticket_order SET status='paying' WHERE id=oid RETURNING * INTO o;
    END IF;
    RETURN o;
END $$;

CREATE FUNCTION settle(oid integer, outcome text, pid text, total bigint, currency text, at_time timestamptz)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE o ticket_order := locked_order(oid);
BEGIN
    IF o.status = 'paid' AND outcome = 'paid' AND NOT EXISTS (
        SELECT 1 FROM payment
        WHERE order_id = oid AND provider_payment_id = pid AND amount = total
          AND paid_at = at_time AND currency = 'RUB'
    ) THEN
        RAISE EXCEPTION 'Расхождение повторной оплаты';
    END IF;
    IF o.status <> 'paying' THEN RETURN o.status; END IF;
    -- Для missing важен момент проверки у провайдера, для paid — момент списания.
    IF outcome IN ('closed','refunded') OR (outcome='missing' AND at_time>=o.reserved_until) THEN
        UPDATE ticket_order SET status='expired' WHERE id=oid;
        RETURN 'expired';
    END IF;
    IF outcome IS DISTINCT FROM 'paid' THEN RETURN 'paying'; END IF;
    IF total IS DISTINCT FROM o.quantity * o.agreed_price
       OR currency IS DISTINCT FROM 'RUB'
       OR at_time IS NULL OR at_time >= o.reserved_until
       OR coalesce(btrim(pid), '') = '' THEN
        RAISE EXCEPTION 'Расхождение данных оплаты';
    END IF;

    INSERT INTO payment(order_id,provider_payment_id,amount,paid_at) VALUES(oid,pid,total,at_time);
    INSERT INTO ticket(order_id) SELECT oid FROM generate_series(1,o.quantity);
    UPDATE ticket_order SET status='paid' WHERE id=oid;
    RETURN 'paid';
END $$;
