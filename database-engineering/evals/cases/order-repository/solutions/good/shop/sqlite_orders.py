import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from shop.domain import AlreadyExists, NotFound, Order, OrderLine, StaleVersion, UnknownProduct
from shop.sqlite_products import from_cents, to_cents


class SqliteOrderRepository:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def add(self, order: Order) -> None:
        with self._all_or_nothing(order):
            self._conn.execute("INSERT INTO orders (id, customer, placed_at, placed_utc, note) VALUES (?, ?, ?, ?, ?)",
                               (order.id, *self._columns(order)))
            self._insert_lines(order)
        order.version = 1

    def get(self, order_id: str) -> Order:
        row = self._conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if row is None:
            raise NotFound(order_id)
        return self._load([row])[0]

    def save(self, order: Order) -> None:
        with self._all_or_nothing(order):
            done = self._conn.execute(
                "UPDATE orders SET customer = ?, placed_at = ?, placed_utc = ?, note = ?, version = version + 1 "
                "WHERE id = ? AND version = ?", (*self._columns(order), order.id, order.version))
            if done.rowcount == 0:
                self.get(order.id)
                raise StaleVersion(order.id)
            self._conn.execute("DELETE FROM order_lines WHERE order_id = ?", (order.id,))
            self._insert_lines(order)
        order.version += 1

    def list_by_customer(self, customer: str, limit: int = 20) -> list[Order]:
        return self._load(self._conn.execute(
            "SELECT * FROM orders WHERE customer = ? ORDER BY placed_utc DESC, id DESC LIMIT ?", (customer, limit)).fetchall())

    @contextmanager
    def _all_or_nothing(self, order: Order):
        """The caller may handle the error and commit, so a failed call must undo its own statements."""
        self._conn.execute("SAVEPOINT order_write")
        try:
            yield
        except BaseException as err:
            self._conn.execute("ROLLBACK TO order_write")
            self._conn.execute("RELEASE order_write")
            if isinstance(err, sqlite3.IntegrityError):
                if err.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY:
                    raise AlreadyExists(order.id) from err
                if err.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY:
                    raise UnknownProduct(order.id) from err
            raise
        self._conn.execute("RELEASE order_write")

    def _columns(self, order: Order) -> tuple:
        if order.placed_at.tzinfo is None:
            raise ValueError("placed_at needs a time zone")
        utc = order.placed_at.astimezone(timezone.utc).isoformat(timespec="microseconds")
        return order.customer, order.placed_at.isoformat(), utc, order.note

    def _insert_lines(self, order: Order) -> None:
        self._conn.executemany("INSERT INTO order_lines (order_id, position, product_id, quantity, cents) VALUES (?, ?, ?, ?, ?)",
                               [(order.id, n, li.product_id, li.quantity, to_cents(li.unit_price)) for n, li in enumerate(order.lines)])

    def _load(self, rows: list[sqlite3.Row]) -> list[Order]:
        orders = {r["id"]: Order(r["id"], r["customer"], datetime.fromisoformat(r["placed_at"]), [], r["note"], r["version"])
                  for r in rows}
        marks = ", ".join("?" * len(orders))
        for r in self._conn.execute(f"SELECT * FROM order_lines WHERE order_id IN ({marks}) ORDER BY order_id, position", list(orders)):
            orders[r["order_id"]].lines.append(OrderLine(r["product_id"], r["quantity"], from_cents(r["cents"])))
        return list(orders.values())
