from collections import Counter
from uuid import UUID

from psycopg_pool import ConnectionPool

from app.domain import Item, OutOfStock, Reservation, UnknownSku


def _load(conn, order_id):
    row = conn.execute("SELECT status FROM reservations WHERE order_id = %s", (order_id,)).fetchone()
    if row is None:
        return None
    items = conn.execute("SELECT sku, quantity FROM reservation_items WHERE order_id = %s ORDER BY sku", (order_id,))
    return Reservation(order_id, row[0], tuple(Item(*r) for r in items))


def reserve(pool: ConnectionPool, order_id: UUID, items: list[Item]) -> Reservation:
    if not items or any(i.quantity < 1 for i in items):
        raise ValueError("an order needs at least one item with a quantity of 1 or more")
    wanted = Counter()
    for item in items:
        wanted[item.sku] += item.quantity
    with pool.connection() as conn, conn.transaction():
        # A concurrent insert of the same order waits here until the first one commits.
        existing = _load(conn, order_id)
        if existing:
            return existing
        conn.execute("INSERT INTO reservations (order_id) VALUES (%s)", (order_id,))
        for sku in sorted(wanted):  # one lock order for every caller
            free = conn.execute("SELECT on_hand - reserved FROM stock WHERE sku = %s", (sku,)).fetchone()
            if free is not None and free[0] < wanted[sku]:
                raise OutOfStock(sku)
            taken = conn.execute(
                "UPDATE stock SET reserved = reserved + %(q)s WHERE sku = %(sku)s RETURNING sku",
                {"q": wanted[sku], "sku": sku}).fetchone()
            if taken is None:
                known = conn.execute("SELECT 1 FROM stock WHERE sku = %s", (sku,)).fetchone()
                raise OutOfStock(sku) if known else UnknownSku(sku)
            conn.execute("INSERT INTO reservation_items (order_id, sku, quantity) VALUES (%s, %s, %s)",
                         (order_id, sku, wanted[sku]))
        return _load(conn, order_id)


def release(pool: ConnectionPool, order_id: UUID) -> bool:
    with pool.connection() as conn, conn.transaction():
        released = conn.execute(
            "UPDATE reservations SET status = 'released' WHERE order_id = %s AND status = 'active' RETURNING order_id",
            (order_id,)).fetchone()
        if released is None:
            return False
        rows = conn.execute("SELECT sku, quantity FROM reservation_items WHERE order_id = %s ORDER BY sku", (order_id,))
        for sku, quantity in rows.fetchall():
            conn.execute("UPDATE stock SET reserved = reserved - %s WHERE sku = %s", (quantity, sku))
        return True
