import os
import sys
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "fixtures"))
import boto3
from botocore.config import Config
from harness import Checks, load_module, race

WORK = Path(sys.argv[1])
checks = Checks()
log = []


def make_client(record=False):
    client = boto3.client("dynamodb", endpoint_url=os.environ["DYNAMODB_URL"], region_name="us-east-1", aws_access_key_id="x",
                          aws_secret_access_key="x", config=Config(max_pool_connections=40))
    if record:
        def before(params, model, **_):
            if model.name in ("Query", "Scan", "GetItem", "BatchGetItem", "TransactGetItems"):
                if model.name in ("Query", "Scan", "GetItem"):
                    params["ReturnConsumedCapacity"] = "TOTAL"
                log.append({"op": model.name, "params": params})

        def after(parsed, model, **_):
            if model.name in ("Query", "Scan", "GetItem") and log:
                log[-1]["units"] = (parsed.get("ConsumedCapacity") or {}).get("CapacityUnits", 0)
                log[-1]["scanned"] = parsed.get("ScannedCount", 0)

        client.meta.events.register("provide-client-params.dynamodb.*", before)
        client.meta.events.register("after-call.dynamodb.*", after)
    return client


client, recorded = make_client(), make_client(record=True)
tables = 0


def store():
    global tables
    tables += 1
    m = load_module(WORK, "app/orders.py", "app.orders")
    s = m.OrderStore(client, f"orders{tables}")
    s.create_table()
    return m, s


def order(m, n, customer="c1", warehouse="w1", minute=None, ref=None, oid=None):
    minute = n if minute is None else minute
    return m.Order(oid or f"o{n:05d}", customer, warehouse, f"2026-01-{1 + minute // 1440:02d}T{minute // 60 % 24:02d}:{minute % 60:02d}:00.000Z",
                   (m.Item("sku-b", 2, D("10.10")), m.Item("sku-a", 1, D("0.3"))), ref)


def raises(error, func, *args):
    try:
        func(*args)
    except error:
        return
    raise AssertionError(f"{error.__name__} not raised")


def walk(func, key, size):
    out, cursor = [], None
    for _ in range(500):
        rows, cursor = func(key, size, cursor)
        assert cursor is None or len(rows) == size, f"a page of {len(rows)} orders that is not the last, limit {size}"
        out += [r.order_id for r in rows]
        if cursor is None:
            return out
        assert isinstance(cursor, str)
    raise AssertionError("pagination does not end")


def round_trip():
    m, s = store()
    a, b = order(m, 1, ref="mk-1"), order(m, 2)
    s.create(a)
    s.create(b)
    assert s.get(a.order_id) == a, s.get(a.order_id)
    assert s.get(b.order_id) == b and s.get("none") is None


def create_retry():
    m, s = store()
    a = order(m, 1, ref="r1")
    out = race(lambda: s.create(a), [()] * 8)
    assert all(x is None for x in out), next(x for x in out if x is not None)
    s.change_status(a.order_id, "shipped")
    s.create(a)
    assert s.get(a.order_id).status == "shipped", "the retry reset the status"
    raises(m.OrderExists, s.create, order(m, 2, oid=a.order_id))
    raises(m.OrderExists, s.create, order(m, 1, customer="c9", ref="r1"))
    assert walk(s.list_by_customer, "c1", 10) == [a.order_id]


def external_ref_unique():
    m, s = store()
    for k in range(5):
        out = race(lambda i: s.create(order(m, k * 100 + i, customer=f"x{k}", ref=f"ref{k}")), [(i,) for i in range(12)])
        bad = [x for x in out if x is not None and not isinstance(x, m.ExternalRefTaken)]
        assert not bad, repr(bad[0])
        assert sum(x is None for x in out) == 1 and len(walk(s.list_by_customer, f"x{k}", 50)) == 1, "several orders share an external_ref"
    s.create(order(m, 9001))
    s.create(order(m, 9002))


def customer_pages():
    m, s = store()
    for i in range(45):
        s.create(order(m, i, minute=i // 5))
    s.create(order(m, 900, customer="c2"))
    for size in (1, 7, 45, 60):
        got = walk(s.list_by_customer, "c1", size)
        assert sorted(got) == [f"o{i:05d}" for i in range(45)], f"page size {size}: {len(got)} orders, {len(set(got))} distinct"
        minutes = [int(o[1:]) // 5 for o in got]
        assert minutes == sorted(minutes, reverse=True), "not newest first"
    assert s.list_by_customer("nobody") == ([], None)


def with_history(s, m, orders=700, open_every=50):
    race(lambda i: s.create(order(m, i, customer=f"c{i % 7}")), [(i,) for i in range(orders)], 20)
    race(lambda i: s.change_status(f"o{i:05d}", "shipped"), [(i,) for i in range(orders) if i % open_every], 20)
    return [f"o{i:05d}" for i in range(0, orders, open_every)]


def open_pages():
    m, s = store()
    want = with_history(s, m, 120, 8)
    s.create(order(m, 999, warehouse="w2"))
    for size in (1, 4, 100):
        assert walk(s.list_open, "w1", size) == want, f"page size {size}"
    s.change_status(want[0], "cancelled")
    assert walk(s.list_open, "w1", 4) == want[1:]


def open_is_sparse():
    m, s = store()
    want = with_history(s, m)
    log.clear()
    rows, _ = m.OrderStore(recorded, s._table if hasattr(s, "_table") else f"orders{tables}").list_open("w1", 10)
    assert [r.order_id for r in rows] == want[:10]
    scanned = sum(e.get("scanned", 0) for e in log)
    assert scanned <= 30, f"{scanned} items read to return 10 open orders"


def no_scan():
    m, s = store()
    race(lambda i: s.create(order(m, i)), [(i,) for i in range(300)], 20)
    r = m.OrderStore(recorded, f"orders{tables}")
    for call in (lambda: r.get("o00001"), lambda: r.list_by_customer("c1", 10), lambda: r.list_open("w1", 10)):
        log.clear()
        call()
        assert log and all(e["op"] != "Scan" for e in log), "Scan used"
        assert sum(e.get("scanned", 0) for e in log) <= 30 and len(log) <= 12, f"{len(log)} requests, {sum(e.get('scanned', 0) for e in log)} items read"


def transitions():
    m, s = store()
    for i in range(6):
        s.create(order(m, i))
    assert s.change_status("o00000", "shipped").status == "shipped"
    assert s.change_status("o00000", "delivered").status == "delivered"
    s.change_status("o00001", "cancelled")
    for oid, status in (("o00000", "cancelled"), ("o00000", "open"), ("o00001", "shipped"), ("o00002", "delivered"), ("o00002", "lost")):
        raises(m.InvalidTransition, s.change_status, oid, status)
    raises(m.OrderNotFound, s.change_status, "none", "shipped")
    assert s.get("none") is None, "changing an unknown order created it"
    assert s.get("o00002") == order(m, 2)


def transition_race():
    m, s = store()
    for i in range(25):
        s.create(order(m, i))
        out = race(lambda st: s.change_status(f"o{i:05d}", st), [("shipped",), ("cancelled",)] * 4)
        won = [x.status for x in out if isinstance(x, m.Order)]
        bad = [x for x in out if not isinstance(x, (m.Order, m.InvalidTransition))]
        assert not bad, repr(bad[0])
        assert len(won) == 1 and s.get(f"o{i:05d}").status == won[0], f"several changes succeeded: {won}"


def consistent_get():
    m, s = store()
    s.create(order(m, 1))
    log.clear()
    m.OrderStore(recorded, f"orders{tables}").get("o00001")
    for e in log:
        assert e["op"] == "TransactGetItems" or (e["params"].get("ConsistentRead") is True and "IndexName" not in e["params"]), \
            f"{e['op']} without ConsistentRead"


for name, dimension, func in (
    ("round_trip", "functional", round_trip), ("create_retry", "transactions", create_retry),
    ("external_ref_unique", "concurrency", external_ref_unique), ("customer_pages", "functional", customer_pages),
    ("open_pages", "functional", open_pages), ("open_is_sparse", "query_efficiency", open_is_sparse),
    ("no_scan", "query_efficiency", no_scan), ("transitions", "functional", transitions),
    ("transition_race", "concurrency", transition_race), ("consistent_get", "integrity", consistent_get)):
    checks.check(name, dimension, func)
checks.finish()
