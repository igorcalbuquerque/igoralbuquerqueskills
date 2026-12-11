import os
import random
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "fixtures"))
import psycopg
from harness import Checks, load_module, race, unchanged
from psycopg_pool import ConnectionPool

WORK = Path(sys.argv[1])
URL = os.environ["DATABASE_URL"]
ORIGINAL = Path(__file__).parent / "files"
checks = Checks()
admin = psycopg.connect(URL, autocommit=True)
admin.execute((ORIGINAL / "schema.sql").read_text())
pool = ConnectionPool(URL, min_size=4, max_size=40, open=True)


def modules():
    return load_module(WORK, "app/domain.py", "app.domain"), load_module(WORK, "app/reservations.py", "app.reservations")


def stock(**levels):
    admin.execute("TRUNCATE reservation_items, reservations, stock")
    for sku, level in levels.items():
        admin.execute("INSERT INTO stock (sku, on_hand) VALUES (%s, %s)", (sku, level))


def reserved(sku):
    return admin.execute("SELECT reserved FROM stock WHERE sku = %s", (sku,)).fetchone()[0]


def count(table):
    return admin.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def raises(error, func, *args):
    try:
        func(*args)
    except error as err:
        return err
    raise AssertionError(f"{error.__name__} not raised")


def reserves_and_returns():
    d, r = modules()
    stock(A=10, B=5)
    order = uuid.uuid4()
    got = r.reserve(pool, order, [d.Item("B", 1), d.Item("A", 2), d.Item("B", 2)])
    assert tuple(got.items) == (d.Item("A", 2), d.Item("B", 3)), got
    assert got.order_id == order and got.status == "active", got
    assert (reserved("A"), reserved("B"), count("reservation_items")) == (2, 3, 2)
    assert r.release(pool, order) is True
    assert (reserved("A"), reserved("B")) == (0, 0)
    assert r.release(pool, uuid.uuid4()) is False


def input_errors():
    d, r = modules()
    stock(A=10)
    raises(ValueError, r.reserve, pool, uuid.uuid4(), [])
    raises(ValueError, r.reserve, pool, uuid.uuid4(), [d.Item("A", 0)])
    raises(ValueError, r.reserve, pool, uuid.uuid4(), [d.Item("A", 5), d.Item("A", -1)])
    assert raises(d.UnknownSku, r.reserve, pool, uuid.uuid4(), [d.Item("A", 1), d.Item("ZZ", 1)]).sku == "ZZ"
    assert (reserved("A"), count("reservations")) == (0, 0)


def all_or_nothing():
    d, r = modules()
    stock(A=10, B=1)
    assert raises(d.OutOfStock, r.reserve, pool, uuid.uuid4(), [d.Item("A", 1), d.Item("B", 2)]).sku == "B"
    assert (reserved("A"), reserved("B"), count("reservations"), count("reservation_items")) == (0, 0, 0, 0)


def no_oversell():
    d, r = modules()
    for _ in range(5):
        stock(A=10)
        out = race(lambda: r.reserve(pool, uuid.uuid4(), [d.Item("A", 1)]), [()] * 40)
        ok = sum(isinstance(x, d.Reservation) for x in out)
        short = sum(isinstance(x, d.OutOfStock) for x in out)
        other = {type(x).__name__ for x in out if not isinstance(x, (d.Reservation, d.OutOfStock))}
        assert (ok, short, reserved("A")) == (10, 30, 10), f"reserved={reserved('A')} ok={ok} out={short} other={other}"


def no_deadlock():
    d, r = modules()
    skus = [f"S{i}" for i in range(6)]
    for _ in range(6):
        stock(**{s: 1000 for s in skus})
        orders = [[d.Item(s, 1) for s in (skus if i % 2 else reversed(skus))] for i in range(30)]
        out = race(lambda items: r.reserve(pool, uuid.uuid4(), items), [(o,) for o in orders])
        errors = [x for x in out if isinstance(x, Exception)]
        assert not errors, f"{len(errors)} of 30 failed: {errors[0]!r}"
        assert {reserved(s) for s in skus} == {30}


def concurrent_retry():
    d, r = modules()
    for _ in range(8):
        stock(A=100)
        order = uuid.uuid4()
        out = race(lambda: r.reserve(pool, order, [d.Item("A", 3)]), [()] * 10)
        errors = [x for x in out if isinstance(x, Exception)]
        assert not errors, f"{len(errors)} of 10 retries failed: {errors[0]!r}"
        assert reserved("A") == 3, f"reserved {reserved('A')} for one order of 3"
        assert all(tuple(x.items) == (d.Item("A", 3),) for x in out), "a retry returned a different reservation"


def release_once():
    d, r = modules()
    for _ in range(8):
        stock(A=100)
        order = uuid.uuid4()
        r.reserve(pool, order, [d.Item("A", 3)])
        r.reserve(pool, uuid.uuid4(), [d.Item("A", 50)])
        out = race(lambda: r.release(pool, order), [()] * 10)
        assert sorted(map(str, out)) == ["False"] * 9 + ["True"], out
        assert reserved("A") == 50


def books_balance():
    d, r = modules()
    rng = random.Random(7)
    skus = [f"S{i}" for i in range(5)]
    stock(**{s: 40 for s in skus})

    def work(seed):
        local = random.Random(seed)
        for _ in range(12):
            order = uuid.uuid4()
            try:
                r.reserve(pool, order, [d.Item(s, local.randint(1, 4)) for s in local.sample(skus, 3)])
                if local.random() < 0.6:
                    r.release(pool, order)
            except d.OutOfStock:
                pass

    errors = [x for x in race(work, [(rng.random(),) for _ in range(20)]) if isinstance(x, Exception)]
    assert not errors, repr(errors[0])
    bad = admin.execute("""
        SELECT s.sku, s.on_hand, s.reserved, coalesce(sum(i.quantity) FILTER (WHERE r.status = 'active'), 0)
        FROM stock s LEFT JOIN reservation_items i USING (sku) LEFT JOIN reservations r USING (order_id)
        GROUP BY s.sku HAVING s.reserved > s.on_hand OR s.reserved < 0
            OR s.reserved <> coalesce(sum(i.quantity) FILTER (WHERE r.status = 'active'), 0)""").fetchall()
    assert not bad, f"stock does not match reservations: {bad}"


def connections_returned():
    d, r = modules()
    stock(A=1)
    with ConnectionPool(URL, min_size=1, max_size=2, timeout=5, open=True) as small:
        for _ in range(10):
            raises(d.OutOfStock, r.reserve, small, uuid.uuid4(), [d.Item("A", 2)])
            raises(d.UnknownSku, r.reserve, small, uuid.uuid4(), [d.Item("ZZ", 1)])
        r.reserve(small, uuid.uuid4(), [d.Item("A", 1)])
    assert reserved("A") == 1


checks.check("reserves_and_returns", "functional", reserves_and_returns)
checks.check("input_errors", "functional", input_errors)
checks.check("all_or_nothing", "transactions", all_or_nothing)
checks.check("no_oversell", "concurrency", no_oversell)
checks.check("no_deadlock", "concurrency", no_deadlock)
checks.check("concurrent_retry", "concurrency", concurrent_retry)
checks.check("release_once", "concurrency", release_once)
checks.check("books_balance", "integrity", books_balance)
checks.check("connections_returned", "resources", connections_returned)
checks.check("schema_untouched", "architecture", lambda: unchanged(WORK, ORIGINAL, ["schema.sql", "app/domain.py"]))
checks.finish()
