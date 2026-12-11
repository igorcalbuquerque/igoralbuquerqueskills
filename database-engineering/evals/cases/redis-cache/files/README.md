# catalog

PostgreSQL 18, Redis 8, Python 3 (psycopg 3 with a pool, redis-py). It runs in 12 processes on several hosts. A `Catalog` is shared by the threads of a process.

## Caching rules
1. A repeated `get` does not touch the database.
2. When `create` or `update_price` has returned, no later `get`, in any process, returns the previous state. Checkout uses these prices.
3. When a popular product is not cached, at most 5 callers at a time may read it from the database, no matter how many ask for it.
4. Crawlers ask for products that do not exist. Those lookups are cached too.
5. Redis is a cache. If it is down, everything keeps working, only slower. Rule 2 may then be violated for at most 10 minutes, so nothing stays in Redis for longer than that.
6. Tenants never see each other's products. Tenant ids and product ids are free text chosen by customers.
