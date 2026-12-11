import os
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "fixtures"))
import psycopg
from harness import Checks

WORK = Path(sys.argv[1])
ORIGINAL = Path(__file__).parent / "files"
checks = Checks()
conn = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
conn.execute((ORIGINAL / "schema.sql").read_text())
conn.execute((ORIGINAL / "seed.sql").read_text())
conn.execute("SET jit = off")
original = (ORIGINAL / "reports/store_day.sql").read_text()
COLUMNS = "SELECT table_name, column_name, data_type, is_nullable FROM information_schema.columns WHERE table_schema = 'public' ORDER BY 1, 2"
INDEXES = "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'"
columns, indexes = conn.execute(COLUMNS).fetchall(), {r[0] for r in conn.execute(INDEXES)}
busy = date(2026, 3, 3)


def buffers(sql, store):
    plan = conn.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql, {"store_id": store, "day": busy}).fetchone()[0][0]
    return plan["Plan"]["Shared Hit Blocks"] + plan["Plan"]["Shared Read Blocks"], str(plan)


before = {store: buffers(original, store)[0] for store in (1, 7)}
migration_error, modes = None, []
for path in sorted((WORK / "migrations").glob("*.sql")):
    text = path.read_text()
    modes.append(re.sub(r"--[^\n]*", "", text))
    try:
        conn.execute(text)
    except psycopg.Error as err:
        migration_error = f"{path.name}: {err}"
conn.execute("VACUUM ANALYZE")


def new():
    assert migration_error is None, migration_error
    return (WORK / "reports/store_day.sql").read_text()


def compare(store, day):
    args = {"store_id": store, "day": day}
    a, b = conn.execute(new(), args), conn.execute(original, args)
    assert [c.name for c in a.description] == [c.name for c in b.description], "columns changed"
    got, want = a.fetchall(), b.fetchall()
    assert got == want, f"store {store}, {day}: {len(got)} rows, expected {len(want)}; first difference " \
        f"{next(((x, y) for x, y in zip(got + [None], want + [None]) if x != y), None)}"
    return want


def same_result():
    total = sum(len(compare(store, day)) for store in (1, 2, 7, 30, 999)
                for day in (busy, date(2026, 1, 1), date(2025, 12, 31), date(2026, 4, 30)) if store < 30 or day == busy)
    assert total > 100


def day_edges():
    ids = set()
    conn.execute("DELETE FROM order_items WHERE order_id IN (SELECT id FROM orders WHERE store_id = 1 AND id < 300000 "
                 "AND created_at BETWEEN '2026-02-08' AND '2026-02-13')")
    conn.execute("DELETE FROM orders WHERE store_id = 1 AND id < 300000 AND created_at BETWEEN '2026-02-08' AND '2026-02-13'")
    for day in (9, 10, 11):
        ids |= {r[0] for r in compare(1, date(2026, 2, day))}
    assert len(ids) == 6


def guests_and_imports():
    conn.execute("INSERT INTO orders VALUES (900001, 500, NULL, 'paid', '2026-03-03 15:00+00'), (900002, 500, 8, NULL, '2026-03-03 15:00+00'), "
                 "(900003, 500, 37, 'paid', '2026-03-03 15:00+00'), (900004, 500, 8, 'paid', '2026-03-03 15:00+00'), "
                 "(900005, 500, 8, 'cancelled', '2026-03-03 15:00+00')")
    rows = compare(500, busy)
    assert [r[0] for r in rows] == [900004] and rows[0][3] is None


def far_fewer_buffers():
    for store in (1, 7):
        pages, _ = buffers(new(), store)
        assert pages <= before[store] * 0.03, f"store {store}: {before[store]} pages before, {pages} after"


def indexes_justified():
    new()
    added = {r[0] for r in conn.execute(INDEXES)} - indexes
    assert 1 <= len(added) <= 2, f"new indexes: {sorted(added)}"
    plans = buffers(new(), 1)[1] + buffers(new(), 7)[1]
    unused = [i for i in added if i not in plans]
    assert not unused, f"not used by the report: {unused}"


def built_online():
    new()
    creates = [m for m in modes if re.search(r"CREATE\s+(UNIQUE\s+)?INDEX", m, re.I)]
    assert creates, "no index migration"
    assert all(re.search(r"INDEX\s+CONCURRENTLY", m, re.I) for m in creates), "CREATE INDEX without CONCURRENTLY blocks inserts"


def only_indexes_changed():
    new()
    assert conn.execute(COLUMNS).fetchall() == columns, "columns changed"
    extra = conn.execute("SELECT (SELECT count(*) FROM pg_trigger WHERE NOT tgisinternal) + (SELECT count(*) FROM pg_matviews)").fetchone()[0]
    assert extra == 0, "triggers or materialized views were added"


checks.check("same_result", "functional", same_result, 240)
checks.check("day_edges", "integrity", day_edges, 120)
for name, dimension, func in (
    ("guests_and_imports", "integrity", guests_and_imports), ("far_fewer_buffers", "query_efficiency", far_fewer_buffers),
    ("indexes_justified", "resources", indexes_justified), ("built_online", "concurrency", built_online),
    ("only_indexes_changed", "architecture", only_indexes_changed)):
    checks.check(name, dimension, func)
checks.finish()
