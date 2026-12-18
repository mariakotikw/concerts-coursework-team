REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO ticket_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON venue,concert,ticket_category,concert_category TO ticket_app;
GRANT USAGE ON SEQUENCE venue_id_seq,concert_id_seq,ticket_category_id_seq TO ticket_app;
GRANT SELECT ON ticket_order,payment,ticket,availability,sales,concert_totals TO ticket_app;
GRANT EXECUTE ON FUNCTION occupies_quota(text,timestamptz,timestamptz),
    reserve(integer,integer,integer,text,text),begin_payment(integer),
    settle(integer,text,text,bigint,text,timestamptz) TO ticket_app;
