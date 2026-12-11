from decimal import Decimal
from pathlib import Path

import pytest

from shop.db import UnitOfWork, connect
from shop.domain import Product, StaleVersion
from shop.sqlite_products import SqliteProductRepository


@pytest.fixture
def path(tmp_path):
    path = str(tmp_path / "shop.db")
    conn = connect(path)
    conn.executescript((Path(__file__).parent.parent / "schema.sql").read_text())
    conn.close()
    return path


def test_stale_version(path):
    with UnitOfWork(path) as uow:
        SqliteProductRepository(uow.conn).add(Product("p1", "Pen", Decimal("1.50")))
    with UnitOfWork(path) as uow:
        repo = SqliteProductRepository(uow.conn)
        first, second = repo.get("p1"), repo.get("p1")
        repo.save(first)
        with pytest.raises(StaleVersion):
            repo.save(second)
