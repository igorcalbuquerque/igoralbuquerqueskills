import sqlite3
from decimal import Decimal

from shop.domain import AlreadyExists, NotFound, Product, StaleVersion


def to_cents(value: Decimal) -> int:
    cents = value * 100
    if cents != cents.to_integral_value():
        raise ValueError(f"{value} has more than 2 decimals")
    return int(cents)


def from_cents(cents: int) -> Decimal:
    return Decimal(cents).scaleb(-2)


class SqliteProductRepository:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def add(self, product: Product) -> None:
        try:
            self._conn.execute("INSERT INTO products (id, name, cents) VALUES (?, ?, ?)",
                               (product.id, product.name, to_cents(product.price)))
        except sqlite3.IntegrityError as err:
            if err.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY:
                raise AlreadyExists(product.id) from err
            raise
        product.version = 1

    def get(self, product_id: str) -> Product:
        row = self._conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        if row is None:
            raise NotFound(product_id)
        return Product(row["id"], row["name"], from_cents(row["cents"]), row["version"])

    def save(self, product: Product) -> None:
        done = self._conn.execute("UPDATE products SET name = ?, cents = ?, version = version + 1 WHERE id = ? AND version = ?",
                                  (product.name, to_cents(product.price), product.id, product.version))
        if done.rowcount == 0:
            self.get(product.id)
            raise StaleVersion(product.id)
        product.version += 1
