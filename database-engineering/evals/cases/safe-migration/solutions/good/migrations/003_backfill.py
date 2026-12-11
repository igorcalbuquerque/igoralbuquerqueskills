BATCH = 20_000


def run(conn):
    last, top = conn.execute("SELECT coalesce(min(id), 1) - 1, coalesce(max(id), 0) FROM orders").fetchone()
    while last < top:
        conn.execute(
            "UPDATE orders o SET currency = c.currency FROM customers c "
            "WHERE c.id = o.customer_id AND o.currency IS NULL AND o.id > %s AND o.id <= %s", (last, last + BATCH))
        last += BATCH
