INSERT INTO customers
SELECT g, 'customer ' || g, c.country, c.currency
FROM generate_series(1, 20000) g
JOIN (VALUES (0, 'BR', 'BRL'), (1, 'US', 'USD'), (2, 'PT', 'EUR')) c (n, country, currency) ON c.n = g % 3;

INSERT INTO orders (customer_id, external_ref, total_cents, status)
SELECT 1 + (g::bigint * 7919) % 20000, CASE WHEN g % 10 <> 0 THEN md5(g::text) END, g % 100000,
       CASE WHEN g % 50 = 0 THEN 'new' ELSE 'shipped' END
FROM generate_series(1, 1500000) g;

ANALYZE;
