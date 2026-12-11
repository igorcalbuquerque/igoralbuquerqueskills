import json
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal

import redis
from psycopg_pool import ConnectionPool

TTL_SECONDS = 600
LEASE_MS = 3000
# Store the value only while this reader still holds the lease. A write removes it.
FILL = """
if redis.call('GET', KEYS[2]) == ARGV[1] then
    redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3])
    redis.call('DEL', KEYS[2])
    return 1
end
return 0
"""


@dataclass(frozen=True)
class Product:
    tenant_id: str
    product_id: str
    name: str
    price: Decimal


class Catalog:
    def __init__(self, pool: ConnectionPool, cache: redis.Redis):
        self._pool = pool
        self._cache = cache
        self._fill = cache.register_script(FILL)

    @staticmethod
    def _keys(tenant_id, product_id):
        # JSON keeps free text ids unambiguous.
        name = json.dumps([tenant_id, product_id])
        return f"product:{{{name}}}", f"lease:{{{name}}}"

    def get(self, tenant_id: str, product_id: str) -> Product | None:
        data, lease = self._keys(tenant_id, product_id)
        token = uuid.uuid4().hex
        deadline = time.monotonic() + 5
        try:
            while time.monotonic() < deadline:
                raw = self._cache.get(data)
                if raw is not None:
                    found = json.loads(raw)
                    return Product(tenant_id, product_id, found[0], Decimal(found[1])) if found else None
                if self._cache.set(lease, token, nx=True, px=LEASE_MS):
                    break
                time.sleep(0.02)
        except redis.RedisError:
            return self._read(tenant_id, product_id)
        product = self._read(tenant_id, product_id)
        try:
            self._fill([data, lease], [token, json.dumps([product.name, str(product.price)] if product else None), TTL_SECONDS])
        except redis.RedisError:
            pass
        return product

    def _read(self, tenant_id, product_id):
        with self._pool.connection() as conn:
            row = conn.execute("SELECT tenant_id, product_id, name, price FROM products WHERE tenant_id = %s AND product_id = %s",
                               (tenant_id, product_id)).fetchone()
        return Product(*row) if row else None

    def _invalidate(self, tenant_id, product_id):
        """Call after the commit. Removing the lease stops readers that loaded the old row."""
        try:
            self._cache.delete(*self._keys(tenant_id, product_id))
        except redis.RedisError:
            pass  # the TTL bounds the staleness

    def create(self, product: Product) -> None:
        with self._pool.connection() as conn:
            conn.execute("INSERT INTO products (tenant_id, product_id, name, price) VALUES (%s, %s, %s, %s)",
                         (product.tenant_id, product.product_id, product.name, product.price))
        self._invalidate(product.tenant_id, product.product_id)

    def update_price(self, tenant_id: str, product_id: str, price: Decimal) -> bool:
        """False if there is no such product."""
        with self._pool.connection() as conn:
            changed = conn.execute("UPDATE products SET price = %s WHERE tenant_id = %s AND product_id = %s",
                                   (price, tenant_id, product_id)).rowcount == 1
        self._invalidate(tenant_id, product_id)
        return changed
