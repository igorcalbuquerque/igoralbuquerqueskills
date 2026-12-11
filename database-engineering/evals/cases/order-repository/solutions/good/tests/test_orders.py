from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from shop.db import UnitOfWork, connect
from shop.domain import Order, OrderLine, Product
from shop.sqlite_orders import SqliteOrderRepository
from shop.sqlite_products import SqliteProductRepository


@pytest.fixture
def path(tmp_path):
    path = str(tmp_path / "shop.db")
    conn = connect(path)
    conn.executescript((Path(__file__).parent.parent / "schema.sql").read_text())
    conn.close()
    return path


def test_round_trip(path):
    order = Order("o1", "ana", datetime(2026, 1, 1, tzinfo=timezone.utc), [OrderLine("p1", 2, Decimal("1.50"))])
    with UnitOfWork(path) as uow:
        SqliteProductRepository(uow.conn).add(Product("p1", "Pen", Decimal("1.50")))
        SqliteOrderRepository(uow.conn).add(order)
    with UnitOfWork(path) as uow:
        assert SqliteOrderRepository(uow.conn).get("o1") == order
