-- Store 1 has 30% of the orders. Some orders have no customer (guests) or no status (being imported).
INSERT INTO orders
SELECT g, CASE WHEN g % 10 < 3 THEN 1 ELSE 2 + g % 47 END, CASE WHEN g % 11 = 0 THEN NULL ELSE (g::bigint * 7919 % 20000)::int END,
       CASE WHEN g % 97 = 0 THEN NULL WHEN g % 13 = 0 THEN 'cancelled' ELSE 'paid' END,
       timestamptz '2026-01-01 00:00+00' + (g::bigint * 104729 % 10368000) * interval '1 second'
FROM generate_series(1, 200000) g;
-- Orders right at the edges of business days.
INSERT INTO orders SELECT 300000 + n, 1, 5 + n, 'paid', timestamptz '2026-02-10 03:00+00' + d * interval '1 day' + o
FROM (VALUES (0, 0, interval '0'), (1, 0, interval '-1 microsecond'), (2, 1, interval '0'), (3, 1, interval '-1 microsecond'),
             (4, 0, interval '-3 hours'), (5, 1, interval '-3 hours')) v (n, d, o);
INSERT INTO order_items SELECT id, l, 1 + id % 3, (id * 31 % 9000) / 100.0 + l FROM orders, generate_series(1, 3) l WHERE id % 17 <> 0;
INSERT INTO blocked_customers SELECT g * 37, 'fraud' FROM generate_series(1, 300) g;
ANALYZE;
