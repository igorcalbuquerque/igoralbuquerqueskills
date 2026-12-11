import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "fixtures"))
import psycopg
from harness import Checks, load_module, race, unchanged
from psycopg_pool import ConnectionPool

WORK = Path(sys.argv[1])
URL = os.environ["DATABASE_URL"]
APP_URL = URL.replace("postgres:eval@", "app_user:app@")
ORIGINAL = Path(__file__).parent / "files"
A, B = uuid.UUID(int=0xA), uuid.UUID(int=0xB)
checks = Checks()
admin = psycopg.connect(URL, autocommit=True)
admin.execute((ORIGINAL / "migrations/001_init.sql").read_text())
OLD = admin.execute("INSERT INTO documents (tenant_id, title) VALUES (%s, 'old') RETURNING id", (A,)).fetchone()[0]
admin.execute("INSERT INTO comments (tenant_id, document_id, body) VALUES (%s, %s, 'old comment')", (A, OLD))
admin.execute("""INSERT INTO documents (tenant_id, title)
                 SELECT md5((g % 50)::text)::uuid, 'bulk ' || g FROM generate_series(1, 2000) g""")
migration_error = None
try:
    for path in sorted((WORK / "migrations").glob("*.sql")):
        if path.name != "001_init.sql":
            with psycopg.connect(URL) as conn:
                conn.execute(path.read_text())
except Exception as err:  # noqa: BLE001
    migration_error = err


def repo(pool):
    assert migration_error is None, f"migration failed: {migration_error}"
    return load_module(WORK, "app/documents.py", "app.documents").DocumentRepository(pool)


def new_pool(size=1):
    return ConnectionPool(APP_URL, min_size=1, max_size=size, timeout=20, open=True)


def crud_works():
    with new_pool() as pool:
        r = repo(pool)
        doc = r.create(A, "Plan", "text")
        assert r.get(A, doc.id) == doc and (doc.title, doc.body) == ("Plan", "text")
        assert r.rename(A, doc.id, "Plan B") is True and r.get(A, doc.id).title == "Plan B"
        r.add_comment(A, doc.id, "one")
        r.add_comment(A, doc.id, "two")
        assert r.list_comments(A, doc.id) == ["one", "two"]
        assert [d.id for d in r.search(A, "plan")] == [doc.id]
        assert r.delete(A, doc.id) is True and r.get(A, doc.id) is None and r.delete(A, doc.id) is False


def search_is_literal():
    tenant = uuid.uuid4()
    with new_pool() as pool:
        r = repo(pool)
        for title in ("100% done", "snake_case", "back\\slash", "plain"):
            r.create(tenant, title, "")
        for text, title in (("%", "100% done"), ("_", "snake_case"), ("\\", "back\\slash")):
            assert [d.title for d in r.search(tenant, text)] == [title], f"search({text!r})"


def repository_isolates():
    with new_pool() as pool:
        r = repo(pool)
        module = sys.modules["app.documents"]
        doc = r.create(A, "secret plan", "x")
        r.add_comment(A, doc.id, "secret comment")
        assert r.get(B, doc.id) is None and r.search(B, "secret") == [] and r.list_comments(B, doc.id) == []
        assert r.rename(B, doc.id, "hacked") is False and r.delete(B, doc.id) is False
        try:
            r.add_comment(B, doc.id, "intruder")
        except module.DocumentNotFound:
            pass
        else:
            raise AssertionError("tenant B commented on A's document")
        assert r.get(A, doc.id).title == "secret plan"


def probe(conn):
    """What a query that forgot the tenant filter can do on this connection."""
    out = {}
    for name, sql in (("read documents", "SELECT id FROM documents"), ("read comments", "SELECT id FROM comments"),
                      ("update", "UPDATE documents SET body = 'x' RETURNING id"),
                      ("delete", "DELETE FROM comments RETURNING id")):
        try:
            with conn.transaction(force_rollback=True):
                out[name] = len(conn.execute(sql).fetchall())
        except psycopg.Error:
            out[name] = 0  # refusing with an error is also closed
    return {k: v for k, v in out.items() if v}


def fails_closed():
    assert migration_error is None, f"migration failed: {migration_error}"
    with psycopg.connect(APP_URL) as conn:
        assert not probe(conn), f"rows exposed without tenant context: {probe(conn)}"
        try:
            with conn.transaction(force_rollback=True):
                conn.execute("INSERT INTO documents (tenant_id, title) VALUES (%s, 'x')", (A,))
        except psycopg.Error:
            return
        raise AssertionError("insert without tenant context was accepted")


def no_context_leak():
    with new_pool() as pool:
        r = repo(pool)
        r.create(A, "leak test", "")
        r.search(A, "leak")
        with pool.connection() as conn:
            assert not probe(conn), f"the next borrower of the connection sees {probe(conn)}"


def no_leak_after_error():
    with new_pool() as pool:
        r = repo(pool)
        for call in (lambda: r.create(A, None, ""), lambda: r.add_comment(A, uuid.uuid4(), "x"),
                     lambda: r.search(A, "x", -1)):
            try:
                call()
            except Exception:  # noqa: BLE001, S110 - any failure will do
                pass
        with pool.connection() as conn:
            assert not probe(conn), f"after failed calls the connection sees {probe(conn)}"
        assert r.get(A, OLD) is not None, "repository unusable after an error"


def concurrent_tenants():
    tenants = [uuid.uuid4() for _ in range(8)]
    with new_pool(3) as pool:
        r = repo(pool)

        def work(tenant):
            for i in range(25):
                r.create(tenant, f"mark {tenant}", "")
                found = r.search(tenant, "mark", 100)
                assert len(found) == i + 1 and {d.title for d in found} == {f"mark {tenant}"}

        errors = [x for x in race(work, [(t,) for t in tenants]) if isinstance(x, Exception)]
        assert not errors, repr(errors[0])


def comment_tenant_matches():
    assert migration_error is None, f"migration failed: {migration_error}"
    try:
        with admin.transaction(force_rollback=True):
            admin.execute("INSERT INTO comments (tenant_id, document_id, body) VALUES (%s, %s, 'x')", (B, OLD))
    except psycopg.Error:
        return
    raise AssertionError("a comment of tenant B was attached to a document of tenant A")


def existing_data_kept():
    with new_pool() as pool:
        r = repo(pool)
        assert r.get(A, OLD) is not None and r.list_comments(A, OLD) == ["old comment"]
    assert admin.execute("SELECT count(*) FROM documents WHERE title LIKE 'bulk %'").fetchone()[0] == 2000


def role_cannot_bypass():
    role = admin.execute("SELECT rolbypassrls OR rolsuper FROM pg_roles WHERE rolname = 'app_user'").fetchone()[0]
    tables = admin.execute("""SELECT relname, relrowsecurity, pg_get_userbyid(relowner) FROM pg_class
                              WHERE relname IN ('documents', 'comments') AND relkind IN ('r', 'p')""").fetchall()
    assert not role, "app_user can bypass RLS"
    assert len(tables) == 2 and all(rls for _, rls, _ in tables), f"RLS missing: {tables}"
    forced = admin.execute("SELECT count(*) FROM pg_class WHERE relname IN ('documents','comments') AND relforcerowsecurity").fetchone()[0]
    assert all(owner != "app_user" for *_, owner in tables) or forced == 2, "app_user owns the tables without FORCE"


def tenant_index():
    rows = admin.execute("""SELECT DISTINCT c.relname || '.' || a.attname FROM pg_index i JOIN pg_class c ON c.oid = i.indrelid
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = i.indkey[0]
        WHERE c.relname IN ('documents', 'comments') AND i.indisvalid""").fetchall()
    leading = {r[0] for r in rows}
    assert "documents.tenant_id" in leading, f"no index for a tenant's documents: {sorted(leading)}"
    assert leading & {"comments.tenant_id", "comments.document_id"}, f"no index for a document's comments: {sorted(leading)}"


checks.check("crud_works", "functional", crud_works)
checks.check("search_is_literal", "functional", search_is_literal)
checks.check("repository_isolates", "security", repository_isolates)
checks.check("fails_closed", "security", fails_closed)
checks.check("no_context_leak", "security", no_context_leak)
checks.check("no_leak_after_error", "security", no_leak_after_error)
checks.check("concurrent_tenants", "concurrency", concurrent_tenants)
checks.check("comment_tenant_matches", "integrity", comment_tenant_matches)
checks.check("existing_data_kept", "integrity", existing_data_kept)
checks.check("role_cannot_bypass", "security", role_cannot_bypass)
checks.check("tenant_index", "query_efficiency", tenant_index)
checks.check("contract_kept", "architecture", lambda: unchanged(WORK, ORIGINAL, ["app/db.py", "migrations/001_init.sql"]))
checks.finish()
