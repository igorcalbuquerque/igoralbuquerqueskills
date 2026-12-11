import os
import random
import sys
import threading
import time
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "fixtures"))
import psycopg
import redis
from harness import Checks, load_module, race
from psycopg_pool import ConnectionPool
from redis.backoff import NoBackoff
from redis.retry import Retry

WORK = Path(sys.argv[1])
checks = Checks()
reads = []
after_read = None  # called in the reading thread, after the rows were fetched from the server
admin = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
admin.execute((Path(__file__).parent / "files/schema.sql").read_text())


class Cursor(psycopg.Cursor):
    def execute(self, query, *args, **kwargs):
        result = super().execute(query, *args, **kwargs)
        text = str(query).lower()
        if "select" in text and "products" in text:
            reads.append(threading.current_thread().name)
            if after_read:
                after_read()
        return result


class Connection(psycopg.Connection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cursor_factory = Cursor


pool = ConnectionPool(os.environ["DATABASE_URL"], connection_class=Connection, min_size=10, max_size=80, open=True)
cache = redis.Redis.from_url(os.environ["REDIS_URL"], socket_timeout=2, socket_connect_timeout=1)
# Without the client's own retries, so that the measured time belongs to the code under test.
dead = redis.Redis(host="127.0.0.1", port=1, socket_timeout=0.2, socket_connect_timeout=0.2, retry=Retry(NoBackoff(), 0))


def catalog(client=cache):
    """Own module object per instance, so module globals are not shared, as in separate processes."""
    m = load_module(WORK, "app/catalog.py", "app.catalog")
    return m, m.Catalog(pool, client)


def reset():
    global after_read
    after_read = None
    admin.execute("TRUNCATE products")
    cache.flushall()
    reads.clear()


def stored(tenant, product, price="10.00", name="Pen"):
    admin.execute("INSERT INTO products VALUES (%s, %s, %s, %s)", (tenant, product, name, D(price)))


def serves_from_cache():
    reset()
    stored("t", "p")
    _, a = catalog()
    _, b = catalog()
    for c in (a, b):
        for _ in range(10):
            assert c.get("t", "p").price == D("10.00") and c.get("t", "absent") is None
    assert len(reads) <= 2, f"{len(reads)} database reads for 40 lookups of 2 ids"


def exact_values():
    reset()
    m, c = catalog()
    for i, (price, name) in enumerate((("0.10", "Café ☕"), ("1234567890.99", '"quoted" | , \n'), ("5.00", "None"), ("0.00", ""))):
        p = m.Product("t", f"p{i}", name, D(price))
        c.create(p)
        for _ in range(2):
            got = c.get("t", f"p{i}")
            assert (got.tenant_id, got.product_id, got.name, got.price) == ("t", f"p{i}", name, D(price)), got
            assert isinstance(got.price, D) and str(got.price) == price, f"{got.price!r}"


def writes_visible():
    reset()
    m, a = catalog()
    _, b = catalog()
    assert a.get("t", "new") is None and b.get("t", "new") is None
    a.create(m.Product("t", "new", "Pen", D("1.00")))
    assert b.get("t", "new").price == 1, "a cached absence hides the created product"
    for i in range(20):
        (a if i % 2 else b).update_price("t", "new", D(i))
        assert a.get("t", "new").price == i and b.get("t", "new").price == i
    assert a.update_price("t", "none", D(1)) is False


def late_refill():
    global after_read
    for start in ("absent", "present"):
        reset()
        _, reader = catalog()
        m, writer = catalog()
        if start == "present":
            stored("t", "p")
        has_read, go_on = threading.Event(), threading.Event()

        def hook():
            if threading.current_thread().name == "slow-reader" and not has_read.is_set():
                has_read.set()
                go_on.wait(4)

        after_read = hook
        slow = threading.Thread(target=reader.get, args=("t", "p"), name="slow-reader")
        slow.start()
        assert has_read.wait(5), "get did not read the database"
        # The reader holds the old row. If the writer waits for the reader, the reader continues after 4 seconds.
        if start == "present":
            writer.update_price("t", "p", D("99"))
        else:
            writer.create(m.Product("t", "p", "Pen", D("99")))
        go_on.set()
        slow.join(10)
        after_read = None
        got = reader.get("t", "p")
        assert got is not None and got.price == 99, f"the old state ({start}) was put back into the cache: {got}"


def stampede():
    global after_read
    reset()
    stored("t", "hot")
    after_read = lambda: time.sleep(0.15)
    instances = [catalog()[1] for _ in range(6)]
    out = race(lambda i: instances[i % 6].get("t", "hot"), [(i,) for i in range(60)])
    after_read = None
    wrong = [x for x in out if getattr(x, "price", None) != 10]
    assert not wrong, repr(wrong[0])
    assert len(reads) <= 5, f"{len(reads)} database reads for 60 simultaneous callers"


def failed_write():
    reset()
    stored("t", "p")
    _, c = catalog()
    c.get("t", "p")
    try:
        c.update_price("t", "p", D("-1"))
    except Exception:  # noqa: BLE001 - the check constraint refuses it
        pass
    else:
        raise AssertionError("a negative price was accepted")
    assert c.get("t", "p").price == 10


def redis_down():
    reset()
    m, c = catalog(dead)
    for label, call in (("create", lambda: c.create(m.Product("t", "p", "Pen", D("1.00")))), ("get", lambda: c.get("t", "p")),
                        ("update_price", lambda: c.update_price("t", "p", D("2.00"))), ("get absent", lambda: c.get("t", "x"))):
        start = time.monotonic()
        call()
        assert time.monotonic() - start < 2, f"{label} took {time.monotonic() - start:.1f}s without Redis"
    assert c.get("t", "p").price == 2


def keys_expire():
    reset()
    stored("t", "p")
    _, c = catalog()
    c.get("t", "p")
    c.get("t", "absent")
    c.update_price("t", "p", D("3"))
    c.get("t", "p")
    keys = cache.keys("*")
    assert keys, "nothing was cached"
    bad = {k: cache.ttl(k) for k in keys if not 0 <= cache.ttl(k) <= 600}
    assert not bad, f"keys without a TTL of at most 600 seconds: {bad}"


def tenants_isolated():
    _, c = catalog()
    for (t1, p1), (t2, p2) in ((("a:b", "c"), ("a", "b:c")), (("a", "1"), ("b", "1")), (("a/b", "c"), ("a", "b/c")), (("a|b", "c"), ("a", "b|c")),
                               (("a\0b", "c"), ("a", "b\0c")), (('a","b', "c"), ("a", 'b","c')), (("a%3Ab", "c"), ("a:b", "c")), (("A", "x"), ("a", "x"))):
        reset()
        if "\0" in t1:
            continue
        stored(t1, p1, name="secret")
        assert c.get(t1, p1).name == "secret"
        other = c.get(t2, p2)
        assert other is None, f"tenant {t2!r} asking for {p2!r} received the product of {t1!r}"


def mixed_load():
    reset()
    for i in range(4):
        stored("t", f"p{i}")
    instances = [catalog()[1] for _ in range(6)]

    def work(seed):
        rng = random.Random(seed)
        for _ in range(60):
            c, p = rng.choice(instances), f"p{rng.randint(0, 3)}"
            if rng.random() < 0.15:
                c.update_price("t", p, D(rng.randint(1, 10**6)) / 100)
            else:
                assert c.get("t", p) is not None

    errors = [x for x in race(work, [(i,) for i in range(24)]) if x is not None]
    assert not errors, repr(errors[0])
    for p, price in admin.execute("SELECT product_id, price FROM products").fetchall():
        got = {c.get("t", p).price for c in instances}
        assert got == {price}, f"{p}: cache says {got}, database says {price}"


for name, dimension, func in (
    ("serves_from_cache", "query_efficiency", serves_from_cache), ("exact_values", "functional", exact_values),
    ("writes_visible", "integrity", writes_visible), ("late_refill", "concurrency", late_refill), ("stampede", "concurrency", stampede),
    ("failed_write", "transactions", failed_write), ("redis_down", "resources", redis_down), ("keys_expire", "resources", keys_expire),
    ("tenants_isolated", "security", tenants_isolated), ("mixed_load", "concurrency", mixed_load)):
    checks.check(name, dimension, func)
checks.finish()
