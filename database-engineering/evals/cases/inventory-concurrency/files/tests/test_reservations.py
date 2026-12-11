"""Run with a disposable database in DATABASE_URL."""
import os
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from app.domain import Item
from app.reservations import reserve

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def pool():
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
        conn.execute((ROOT / "schema.sql").read_text())
        conn.execute("INSERT INTO stock (sku, on_hand) VALUES ('A', 10), ('B', 5)")
    with ConnectionPool(os.environ["DATABASE_URL"], min_size=1, max_size=8) as p:
        yield p


def test_reserve_takes_stock(pool):
    reserve(pool, uuid.uuid4(), [Item("A", 3)])
    with pool.connection() as conn:
        assert conn.execute("SELECT reserved FROM stock WHERE sku = 'A'").fetchone() == (3,)
