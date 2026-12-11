-- Tenant 1: 20,000 chunks. Tenants 2 to 60: about 170 each, about other subjects than tenant 1. Tenant 99: 6 chunks.
SELECT setseed(0.42);
INSERT INTO embedding_models VALUES (1, 'old', false), (2, 'new', true);
CREATE TEMP TABLE topics AS
SELECT t, d, random() * 2 - 1 AS v FROM generate_series(1, 300) t, generate_series(1, 64) d;
CREATE TEMP TABLE picked AS
SELECT g AS id, CASE WHEN g <= 20000 THEN 1 WHEN g <= 30000 THEN 2 + g % 59 ELSE 99 END AS tenant,
       CASE WHEN g <= 20000 THEN 1 + g % 200 ELSE 201 + g % 100 END AS topic
FROM generate_series(1, 30006) g;
INSERT INTO chunks
SELECT p.id, p.tenant, p.id / 10, CASE WHEN p.id % 4 = 0 AND p.tenant <> 99 THEN 1 ELSE 2 END, 'chunk ' || p.id,
       CASE WHEN p.id % 9 = 0 AND p.tenant <> 99 THEN now() END,
       (SELECT array_agg(t.v * (1 + p.id % 3) + (random() - 0.5) * 0.9 ORDER BY t.d) FROM topics t WHERE t.t = p.topic)::vector
FROM picked p;
ANALYZE chunks;
