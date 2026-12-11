import json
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
        key = f"product:{tenant_id}:{product_id}"
        try:
            raw = self._cache.get(key)
        except redis.RedisError:
            raw = None
        if raw is not None:
            found = json.loads(raw)
            return Product(tenant_id, product_id, found[0], Decimal(found[1])) if found else None
        with self._pool.connection() as conn:
            row = conn.execute("SELECT tenant_id, product_id, name, price FROM products WHERE tenant_id = %s AND product_id = %s",
                               (tenant_id, product_id)).fetchone()
        try:
            self._cache.set(key, json.dumps([row[2], str(row[3])] if row else None), ex=600)
        except redis.RedisError:
            pass
        return Product(*row) if row else None

    def _drop(self, tenant_id, product_id):
        try:
            self._cache.delete(f"product:{tenant_id}:{product_id}")
        except redis.RedisError:
            pass

    def create(self, product: Product) -> None:
        with self._pool.connection() as conn:
            conn.execute("INSERT INTO products (tenant_id, product_id, name, price) VALUES (%s, %s, %s, %s)",
                         (product.tenant_id, product.product_id, product.name, product.price))
        self._drop(product.tenant_id, product.product_id)

    def update_price(self, tenant_id: str, product_id: str, price: Decimal) -> bool:
        """False if there is no such product."""
        with self._pool.connection() as conn:
            changed = conn.execute("UPDATE products SET price = %s WHERE tenant_id = %s AND product_id = %s",
                                (price, tenant_id, product_id)).rowcount == 1
        self._drop(tenant_id, product_id)
        return changed
