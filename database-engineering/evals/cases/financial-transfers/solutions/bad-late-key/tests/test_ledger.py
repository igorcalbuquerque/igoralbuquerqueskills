import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg_pool import ConnectionPool

from app.ledger import InsufficientFunds, transfer


def test_concurrent_debits_stop_at_zero():
    url = os.environ["DATABASE_URL"]
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
        conn.execute((Path(__file__).parent.parent / "schema.sql").read_text())
        conn.execute("INSERT INTO accounts VALUES (1, 'BRL', 50, NULL), (2, 'BRL', 0, NULL)")

    def send(i):
        try:
            return bool(transfer(pool, f"k{i}", 1, 2, Decimal("10.00"), "BRL"))
        except InsufficientFunds:
            return False

    with ConnectionPool(url, max_size=10) as pool, ThreadPoolExecutor(10) as workers:
        assert sum(workers.map(send, range(10))) == 5
