import sqlite3
from datetime import datetime, timezone

from shop.domain import AlreadyExists, NotFound, Order, OrderLine, StaleVersion, UnknownProduct
from shop.sqlite_products import from_cents, to_cents


class SqliteOrderRepository:
    def __init__(self, conn):
        self._conn = conn

    def _lines(self, order):
        try:
            for n, li in enumerate(order.lines):
                self._conn.execute("INSERT INTO order_lines (order_id, position, product_id, quantity, cents) VALUES (?, ?, ?, ?, ?)",
                                   (order.id, n, li.product_id, li.quantity, to_cents(li.unit_price)))
        except sqlite3.IntegrityError as err:
            raise UnknownProduct(order.id) from err

    def _cols(self, o):
        return o.customer, o.placed_at.isoformat(), o.placed_at.astimezone(timezone.utc).isoformat(timespec="microseconds"), o.note

    def add(self, order):
        try:
            self._conn.execute("INSERT INTO orders (id, customer, placed_at, placed_utc, note) VALUES (?, ?, ?, ?, ?)", (order.id, *self._cols(order)))
        except sqlite3.IntegrityError as err:
            raise AlreadyExists(order.id) from err
        self._lines(order)
        order.version = 1
        self._conn.execute("COMMIT")
        self._conn.execute("BEGIN IMMEDIATE")

    def get(self, order_id):
        r = self._conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if r is None:
            raise NotFound(order_id)
        lines = self._conn.execute("SELECT * FROM order_lines WHERE order_id = ? ORDER BY position", (order_id,))
        return Order(r["id"], r["customer"], datetime.fromisoformat(r["placed_at"]),
                     [OrderLine(x["product_id"], x["quantity"], from_cents(x["cents"])) for x in lines], r["note"], r["version"])

    def save(self, order):
        self.get(order.id)
        self._conn.execute("DELETE FROM order_lines WHERE order_id = ?", (order.id,))
        self._lines(order)
        done = self._conn.execute("UPDATE orders SET customer = ?, placed_at = ?, placed_utc = ?, note = ?, version = version + 1 "
                                  "WHERE id = ? AND version = ?", (*self._cols(order), order.id, order.version))
        self._conn.execute("COMMIT")
        self._conn.execute("BEGIN IMMEDIATE")
        if done.rowcount == 0:
            raise StaleVersion(order.id)
        order.version += 1

    def list_by_customer(self, customer, limit=20):
        rows = self._conn.execute("SELECT id FROM orders WHERE customer = ? ORDER BY placed_utc DESC LIMIT ?", (customer, limit)).fetchall()
        return [self.get(r["id"]) for r in rows]
