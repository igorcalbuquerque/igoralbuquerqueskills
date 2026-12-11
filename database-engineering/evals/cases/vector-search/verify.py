import os
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "fixtures"))
import psycopg
from harness import Checks, load_module

WORK = Path(sys.argv[1])
ORIGINAL = Path(__file__).parent / "files"
checks = Checks()
admin = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
admin.execute((ORIGINAL / "schema.sql").read_text())
admin.execute((ORIGINAL / "seed.sql").read_text())
migration_error = None
for path in sorted((WORK / "migrations").glob("*.sql")):
    try:
        admin.execute(path.read_text())
    except psycopg.Error as err:
        migration_error = f"{path.name}: {err}"
admin.execute("VACUUM ANALYZE chunks")
exact = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
exact.execute("SET enable_indexscan = off; SET enable_bitmapscan = off; SET enable_indexonlyscan = off")
conn = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
plans = []
conn.add_notice_handler(lambda d: plans.append(d.message_primary))
conn.execute("LOAD 'auto_explain'")
WATCHED = "SELECT name, setting FROM pg_settings WHERE name NOT LIKE 'auto_explain%' ORDER BY name"


def search(tenant, q, k=10):
    assert migration_error is None, migration_error
    return load_module(WORK, "app/search.py", "app.search").search(conn, tenant, q, k)


def truth(tenant, q, k):
    return exact.execute("""SELECT c.id, 1 - (embedding <=> %s::vector) FROM chunks c JOIN embedding_models m ON m.id = c.model_id
        WHERE tenant_id = %s AND m.active AND deleted_at IS NULL ORDER BY embedding <=> %s::vector, c.id LIMIT %s""",
                         (str(q), tenant, str(q), k)).fetchall()


def queries(tenant, count, seed):
    """Vectors near chunks of the tenant."""
    ids = [r[0] for r in admin.execute("SELECT id FROM chunks WHERE tenant_id = %s ORDER BY id", (tenant,))]
    rng = random.Random(seed)
    for i in rng.sample(ids, count):
        v = [float(x) for x in admin.execute("SELECT embedding::real[] FROM chunks WHERE id = %s", (i,)).fetchone()[0]]
        yield [round(x + rng.uniform(-0.3, 0.3), 5) for x in v]


def recall(tenant, q, k):
    want, hits = truth(tenant, q, k), search(tenant, q, k)
    assert len(hits) == len(want), f"tenant {tenant}, k={k}: {len(hits)} results, {len(want)} expected"
    return len({h.chunk_id for h in hits} & {w[0] for w in want}) / len(want)


def mean(values):
    values = list(values)
    return sum(values) / len(values)


def correct_hits():
    for q in queries(1, 5, 1):
        hits = search(1, q)
        want = dict(truth(1, q, 10**6))
        assert len(hits) == 10
        scores = [h.score for h in hits]
        assert scores == sorted(scores, reverse=True), "not best first"
        for h in hits:
            assert h.chunk_id in want and abs(h.score - want[h.chunk_id]) < 1e-4, f"score {h.score}, cosine similarity is {want.get(h.chunk_id)}"
            assert h.document_id == h.chunk_id // 10


def recall_large_tenant():
    for k in (10, 50):
        got = mean(recall(1, q, k) for q in queries(1, 25, 2))
        assert got >= 0.9, f"recall {got:.2f} for k={k}"


def small_tenants_full():
    own = mean(recall(t, q, 10) for t in (2, 17, 40) for q in queries(t, 5, t))
    foreign = mean(recall(t, q, 10) for t in (2, 17, 40, 60) for q in queries(1, 8, t))
    assert own >= 0.9 and foreign >= 0.9, f"recall {own:.2f} for own subjects, {foreign:.2f} for other subjects"


def isolation():
    allowed = {t: {r[0] for r in truth(t, [1.0] * 64, 10**6)} for t in (1, 2, 17)}
    for t in allowed:
        for source in (1, 2, 17):
            for q in queries(source, 4, t):
                wrong = [h.chunk_id for h in search(t, q, 20) if h.chunk_id not in allowed[t]]
                if wrong:
                    row = admin.execute("SELECT tenant_id, model_id, deleted_at IS NOT NULL FROM chunks WHERE id = %s", (wrong[0],)).fetchone()
                    raise AssertionError(f"tenant {t} received chunk {wrong[0]} (tenant, model, deleted) = {row}")


def vector_index_used():
    for q in queries(1, 3, 5):
        plans.clear()
        conn.execute("SET auto_explain.log_min_duration = 0; SET auto_explain.log_nested_statements = on; SET client_min_messages = log")
        try:
            search(1, q)
        finally:
            conn.execute("SET auto_explain.log_min_duration = -1; RESET client_min_messages")
        text = "\n".join(p for p in plans if p and "chunks" in p)
        assert "Order By: (" in text and "<" in text.split("Order By: (", 1)[1][:200], f"no index-ordered scan on chunks: {text[-300:]}"


def model_switch():
    q = next(queries(17, 1, 3))
    try:
        admin.execute("UPDATE embedding_models SET active = false")
        admin.execute("UPDATE embedding_models SET active = true WHERE id = 1")
        got, want = {h.chunk_id for h in search(17, q)}, {r[0] for r in truth(17, q, 10)}
    finally:
        admin.execute("UPDATE embedding_models SET active = false")
        admin.execute("UPDATE embedding_models SET active = true WHERE id = 2")
    assert len(got & want) >= 9, f"{len(got & want)} of 10 expected chunks after activating model 1"


def no_settings_left():
    admin_free = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
    admin_free.execute("SELECT '[1]'::vector")  # loads the library, which registers its settings
    before = admin_free.execute(WATCHED).fetchall()
    load_module(WORK, "app/search.py", "app.search").search(admin_free, 1, [1.0] * 64, 5)
    changed = [a for a, b in zip(admin_free.execute(WATCHED).fetchall(), before) if a != b]
    assert not changed, f"settings left on the connection: {changed}"
    assert admin_free.info.transaction_status == psycopg.pq.TransactionStatus.IDLE, "a transaction was left open"


def edge_inputs():
    q = next(queries(99, 1, 1))
    assert len(search(99, q, 10)) == 6
    assert search(12345, q) == []
    assert [h.chunk_id for h in search(99, q, 1)] == [truth(99, q, 1)[0][0]]


for name, dimension, func in (
    ("correct_hits", "functional", correct_hits), ("recall_large_tenant", "functional", recall_large_tenant),
    ("small_tenants_full", "integrity", small_tenants_full), ("isolation", "security", isolation),
    ("vector_index_used", "query_efficiency", vector_index_used), ("model_switch", "integrity", model_switch),
    ("no_settings_left", "architecture", no_settings_left), ("edge_inputs", "functional", edge_inputs)):
    checks.check(name, dimension, func)
checks.finish()
