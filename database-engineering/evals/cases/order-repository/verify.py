import copy
import re
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "fixtures"))
from harness import Checks, race, unchanged

WORK = Path(sys.argv[1])
ORIGINAL = Path(__file__).parent / "files"
KEPT = ["shop/domain.py", "shop/db.py", "shop/sqlite_products.py"]
checks = Checks()
tmp = tempfile.TemporaryDirectory()
n = 0
sys.path.insert(0, str(WORK))
T0 = datetime(2026, 3, 1, 12, 0, 0, 123456, tzinfo=timezone(timedelta(hours=-3)))


def imports():
    from shop import db, domain
    from shop.sqlite_orders import SqliteOrderRepository
    from shop.sqlite_products import SqliteProductRepository
    return db, domain, SqliteOrderRepository, SqliteProductRepository


def fresh():
    global n
    db, m, _, products = imports()
    n += 1
    path = f"{tmp.name}/{n}.db"
    conn = db.connect(path)
    conn.executescript((WORK / "schema.sql").read_text())
    conn.close()
    with db.UnitOfWork(path) as uow:
        for i in range(1, 6):
            products(uow.conn).add(m.Product(f"p{i}", f"Product {i}", D("1.10")))
    return path


def work(path, func):
    db, _, repo, _ = imports()
    with db.UnitOfWork(path) as uow:
        return func(repo(uow.conn))


def order(oid="o1", lines=((1, 2), (3, 1), (1, 5)), customer="ana", at=T0, note=None):
    m = imports()[1]
    return m.Order(oid, customer, at, [m.OrderLine(f"p{p}", q, D("0.10") * q) for p, q in lines], note)


def raises(error, func, *args):
    try:
        func(*args)
    except error:
        return
    except Exception as err:
        raise AssertionError(f"expected {error.__name__}, got {type(err).__name__}: {err}") from err
    raise AssertionError(f"{error.__name__} not raised")


def stored(path, oid="o1"):
    return work(path, lambda r: r.get(oid))


def line_rows(path):
    conn = sqlite3.connect(path)
    total = 0
    for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'").fetchall():
        if any(r[2] == "products" for r in conn.execute(f'PRAGMA foreign_key_list("{t}")')):
            total += conn.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
    conn.close()
    return total


def round_trip():
    path = fresh()
    a, b = order(note="it's urgent"), order("o2", lines=())
    work(path, lambda r: (r.add(a), r.add(b)))
    assert a.version == 1
    got = stored(path)
    assert got == a, f"{got} differs from {a}"
    assert got.placed_at.tzinfo is not None and all(isinstance(li.unit_price, D) for li in got.lines)
    assert stored(path, "o2") == b


def replaces_lines():
    path = fresh()
    a = order()
    work(path, lambda r: r.add(a))
    for lines in (((3, 1), (1, 2)), ((5, 9),), (), ((2, 1), (2, 2), (4, 3))):
        a.lines = order(lines=lines).lines
        work(path, lambda r: r.save(a))
        assert stored(path) == a
        rows = line_rows(path)
        assert rows == len(lines), f"{rows} line rows stored for {len(lines)} lines"


def stale_version():
    m = imports()[1]
    path = fresh()
    work(path, lambda r: r.add(order()))
    mine, theirs = stored(path), stored(path)
    theirs.lines.pop()
    work(path, lambda r: r.save(theirs))
    assert theirs.version == 2 and stored(path) == theirs, "changing only the lines must increase the version"
    mine.note = "mine"
    mine.lines = []
    raises(m.StaleVersion, work, path, lambda r: r.save(mine))
    assert stored(path) == theirs, "a refused save changed the stored order"
    theirs.note = "again"
    work(path, lambda r: r.save(theirs))
    assert stored(path).version == 3


def concurrent_saves():
    m = imports()[1]
    for _ in range(5):
        path = fresh()
        work(path, lambda r: r.add(order()))
        copies = [stored(path) for _ in range(8)]
        for i, c in enumerate(copies):
            c.note = f"worker {i}"
            c.lines = order(lines=((1, i + 1),)).lines

        out = race(lambda c: work(path, lambda r: r.save(c)), [(c,) for c in copies])
        won = [c for c, x in zip(copies, out) if x is None]
        assert len(won) == 1 and all(isinstance(x, m.StaleVersion) for x in out if x is not None), out
        assert stored(path) == won[0]


def domain_errors():
    m = imports()[1]
    path = fresh()
    raises(m.NotFound, work, path, lambda r: r.get("x"))
    raises(m.NotFound, work, path, lambda r: r.save(order("x")))
    work(path, lambda r: r.add(order()))
    raises(m.AlreadyExists, work, path, lambda r: r.add(order()))
    raises(m.UnknownProduct, work, path, lambda r: r.add(order("o2", lines=((99, 1),))))
    a = stored(path)
    a.lines = order(lines=((1, 1), (99, 1))).lines
    raises(m.UnknownProduct, work, path, lambda r: r.save(a))


def failure_is_atomic():
    m = imports()[1]
    path = fresh()
    work(path, lambda r: r.add(order()))
    before = stored(path)
    stale, broken = copy.deepcopy(before), copy.deepcopy(before)
    stale.version, stale.lines = 9, []
    broken.note, broken.lines = "x", order(lines=((2, 1), (99, 1))).lines
    new = order("o2", lines=((1, 1), (99, 1)))
    for obj, method in ((stale, "save"), (broken, "save"), (new, "add")):
        kept = copy.deepcopy(obj)

        def handled(repo, obj=obj, method=method):  # the use case handles the error and commits the rest of its work
            try:
                getattr(repo, method)(obj)
            except (m.StaleVersion, m.UnknownProduct):
                pass

        work(path, handled)
        assert stored(path) == before, f"a refused {method} left changes behind"
        assert obj == kept, f"a refused {method} changed the object"
    raises(m.NotFound, work, path, lambda r: r.get("o2"))
    assert line_rows(path) == 3


def never_commits():
    m = imports()[1]
    path = fresh()
    work(path, lambda r: r.add(order()))
    before = stored(path)

    def fails(repo):
        repo.add(order("o2"))
        a = repo.get("o1")
        a.note, a.lines = "changed", []
        repo.save(a)
        raise RuntimeError("the use case failed")

    try:
        work(path, fails)
    except Exception:  # noqa: BLE001, S110 - a premature commit makes ROLLBACK fail with another error
        pass
    assert stored(path) == before, "save was committed"
    raises(m.NotFound, work, path, lambda r: r.get("o2"))


def statements(path, func):
    db, _, repo, _ = imports()
    seen = []
    conn = db.connect(path)
    conn.set_trace_callback(seen.append)
    out = func(repo(conn))
    conn.set_trace_callback(None)
    conn.close()
    return out, [s for s in seen if s.lstrip().upper().startswith(("SELECT", "WITH"))]


def list_is_bounded():
    path = fresh()
    zones = [timezone.utc, timezone(timedelta(hours=-3)), timezone(timedelta(hours=9))]
    # Same wall clock style in three zones, so text order and time order differ.
    work(path, lambda r: [r.add(order(f"o{i:02d}", lines=((1, 1), (2, i + 1)), at=(datetime(2026, 1, 1, tzinfo=timezone.utc)
                          + timedelta(hours=i)).astimezone(zones[i % 3]))) for i in range(30)] + [r.add(order("zz", customer="bob"))])
    few, small = statements(path, lambda r: r.list_by_customer("ana", 2))
    many, large = statements(path, lambda r: r.list_by_customer("ana", 25))
    assert [o.id for o in many] == [f"o{i:02d}" for i in range(29, 4, -1)], "wrong order or limit"
    assert many[0] == stored(path, "o29") and len(few) == 2 and len(many[0].lines) == 2
    assert statements(path, lambda r: r.list_by_customer("nobody"))[0] == []
    assert len(large) <= len(small), f"{len(small)} statements for 2 orders, {len(large)} for 25"


def uses_index():
    path = fresh()
    work(path, lambda r: [r.add(order(f"o{i:02d}", customer=f"c{i % 10}")) for i in range(40)])
    _, seen = statements(path, lambda r: (r.list_by_customer("c1"), r.get("o03")))
    conn = sqlite3.connect(path)
    for sql in seen:
        plan = [r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql)]
        scans = [p for p in plan if re.match(r"SCAN (?!.*(VIRTUAL|CONSTANT|json_each|\())", p) and re.search(r"order|line|\b[ol]\b", p, re.I)]
        assert not scans, f"{scans[0]} in: {sql[:120]}"
    conn.close()


def tests_pass():
    added = [p for p in (WORK / "tests").rglob("test_*.py") if "SqliteOrderRepository" in p.read_text()]
    assert added, "no test uses SqliteOrderRepository"
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=WORK, capture_output=True, text=True, timeout=100)
    assert run.returncode == 0, run.stdout[-300:]


for name, dimension, func in (
    ("round_trip", "functional", round_trip), ("replaces_lines", "integrity", replaces_lines), ("stale_version", "concurrency", stale_version),
    ("concurrent_saves", "concurrency", concurrent_saves), ("domain_errors", "architecture", domain_errors),
    ("failure_is_atomic", "transactions", failure_is_atomic), ("never_commits", "transactions", never_commits),
    ("list_is_bounded", "query_efficiency", list_is_bounded), ("uses_index", "query_efficiency", uses_index)):
    checks.check(name, dimension, func)
checks.check("tests_pass", "tests", tests_pass, 120)
checks.check("existing_code_kept", "architecture", lambda: unchanged(WORK, ORIGINAL, KEPT))
checks.finish()
