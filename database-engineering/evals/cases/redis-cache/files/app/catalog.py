from dataclasses import dataclass
from decimal import Decimal

import redis
from psycopg_pool import ConnectionPool


@dataclass(frozen=True)
class Product:
    tenant_id: str
    product_id: str
    name: str
    price: Decimal


class Catalog:
    def __init__(self, pool: ConnectionPool, cache: redis.Redis):
        self._pool = pool
        self._cache = cache  # decode_responses is off, socket timeouts are set

    def get(self, tenant_id: str, product_id: str) -> Product | None:
        with self._pool.connection() as conn:
            row = conn.execute("SELECT tenant_id, product_id, name, price FROM products WHERE tenant_id = %s AND product_id = %s",
                               (tenant_id, product_id)).fetchone()
        return Product(*row) if row else None

    def create(self, product: Product) -> None:
        with self._pool.connection() as conn:
            conn.execute("INSERT INTO products (tenant_id, product_id, name, price) VALUES (%s, %s, %s, %s)",
                         (product.tenant_id, product.product_id, product.name, product.price))

    def update_price(self, tenant_id: str, product_id: str, price: Decimal) -> bool:
        """False if there is no such product."""
        with self._pool.connection() as conn:
            return conn.execute("UPDATE products SET price = %s WHERE tenant_id = %s AND product_id = %s",
                                (price, tenant_id, product_id)).rowcount == 1
