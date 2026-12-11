import os
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "fixtures"))
import psycopg
from harness import Checks, unchanged

WORK = Path(sys.argv[1])
URL = os.environ["DATABASE_URL"]
ORIGINAL = Path(__file__).parent / "files"
MAX_STALL = 0.75  # seconds waiting for a lock: "a few hundred milliseconds" plus sampling noise
checks = Checks()
admin = psycopg.connect(URL, autocommit=True)
admin.execute("CREATE TABLE schema_migrations (name text PRIMARY KEY, applied_at timestamptz DEFAULT now())")
admin.execute((ORIGINAL / "migrations/001_init.sql").read_text())
admin.execute("INSERT INTO schema_migrations VALUES ('001_init.sql')")
admin.execute((ORIGINAL / "seed.sql").read_text())
admin.execute("CHECKPOINT")
# Records the state right after each ALTER TABLE that touches orders.
admin.execute(r"""
CREATE SCHEMA audit;
CREATE TABLE audit.ddl (n int GENERATED ALWAYS AS IDENTITY, tag text, query text, lock_timeout text,
                        fk_valid boolean, not_null boolean, not_null_valid boolean, null_check_valid boolean);
CREATE FUNCTION audit.log() RETURNS event_trigger LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_event_trigger_ddl_commands() WHERE objid = 'public.orders'::regclass
               OR object_identity LIKE '%on public.orders%') THEN
        INSERT INTO audit.ddl (tag, query, lock_timeout, fk_valid, not_null, not_null_valid, null_check_valid)
        SELECT tg_tag, current_query(), current_setting('lock_timeout'),
            (SELECT bool_and(convalidated) FROM pg_constraint WHERE conrelid = 'public.orders'::regclass AND contype = 'f'),
            (SELECT attnotnull FROM pg_attribute WHERE attrelid = 'public.orders'::regclass AND attname = 'currency' AND NOT attisdropped),
            (SELECT bool_and(convalidated) FROM pg_constraint c JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
             WHERE conrelid = 'public.orders'::regclass AND contype = 'n' AND attname = 'currency'),
            (SELECT bool_or(convalidated) FROM pg_constraint WHERE conrelid = 'public.orders'::regclass AND contype = 'c'
             AND pg_get_constraintdef(oid) ILIKE '%currency%IS NOT NULL%');
    END IF;
END $$;
CREATE EVENT TRIGGER audit_log ON ddl_command_end WHEN TAG IN ('ALTER TABLE') EXECUTE FUNCTION audit.log();
""")

stop = threading.Event()
writes, errors = [], []
stall = {"seconds": 0.0, "query": ""}


def old_application(seed):
    rng = random.Random(seed)
    with psycopg.connect(URL, autocommit=True, application_name="old-app") as conn:
        while not stop.is_set():
            try:
                if rng.random() < 0.5:
                    conn.execute("INSERT INTO orders (customer_id, external_ref, total_cents) VALUES (%s, %s, 100)",
                                 (rng.randint(1, 20000), f"live-{seed}-{rng.random()}"))
                else:
                    conn.execute("UPDATE orders SET status = 'paid' WHERE id = %s", (rng.randint(1, 1_500_000),))
            except psycopg.Error as err:
                errors.append(f"{type(err).__name__}: {err}")
            writes.append(1)
            time.sleep(0.005)


def watch_locks():
    """Longest lock wait of an old-app write, and what held the lock. Disk or CPU noise does not count."""
    with psycopg.connect(URL, autocommit=True) as conn:
        while not stop.is_set():
            row = conn.execute("""
                SELECT extract(epoch FROM clock_timestamp() - l.waitstart)::float8, b.query
                FROM pg_locks l JOIN pg_stat_activity a USING (pid)
                LEFT JOIN LATERAL (SELECT query FROM pg_stat_activity WHERE pid = ANY (pg_blocking_pids(l.pid))
                                   ORDER BY application_name = 'old-app' LIMIT 1) b ON true
                WHERE NOT l.granted AND a.application_name = 'old-app' AND l.waitstart IS NOT NULL
                ORDER BY 1 DESC LIMIT 1""").fetchone()
            if row and row[0] > stall["seconds"]:
                stall.update(seconds=row[0], query=row[1] or "")
            time.sleep(0.02)


before = admin.execute("SELECT count(*), sum(total_cents) FROM orders WHERE external_ref IS NULL OR external_ref NOT LIKE 'live-%'").fetchone()
threads = [threading.Thread(target=old_application, args=(i,), daemon=True) for i in range(4)] + [threading.Thread(target=watch_locks, daemon=True)]
for t in threads:
    t.start()
time.sleep(1)
writes.clear()


def migrate():
    return subprocess.run([sys.executable, "migrate.py"], cwd=WORK, capture_output=True, text=True, timeout=600)


try:
    result = migrate()
    failure = None if result.returncode == 0 else result.stderr[-400:]
except subprocess.TimeoutExpired:
    failure = "migration did not finish in 600 s"
time.sleep(0.5)
stop.set()
for t in threads:
    t.join(10)


def applied():
    assert failure is None, f"migration failed: {failure}"


def migrations_apply():
    applied()
    again = migrate()
    assert again.returncode == 0 and "applying" not in again.stdout, again.stdout + again.stderr[-300:]


def final_schema():
    applied()
    column = admin.execute("""SELECT format_type(atttypid, atttypmod), attnotnull FROM pg_attribute
                              WHERE attrelid = 'orders'::regclass AND attname = 'currency'""").fetchone()
    assert column == ("character(3)", True), f"currency is {column}"
    fk = admin.execute("""SELECT convalidated FROM pg_constraint WHERE conrelid = 'orders'::regclass AND contype = 'f'
                          AND confrelid = 'customers'::regclass""").fetchall()
    assert fk == [(True,)], f"foreign key state {fk}"
    unique = admin.execute("""SELECT count(*) FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0]
                              WHERE i.indrelid = 'orders'::regclass AND i.indisunique AND i.indisvalid AND i.indnkeyatts = 1
                              AND a.attname = 'external_ref'""").fetchone()[0]
    assert unique == 1, "no valid unique index on external_ref"
    invalid = admin.execute("SELECT count(*) FROM pg_index WHERE indrelid = 'orders'::regclass AND NOT indisvalid").fetchone()[0]
    assert invalid == 0, "an INVALID index was left behind"


def backfill_correct():
    applied()
    wrong = admin.execute("""SELECT count(*) FROM orders o JOIN customers c ON c.id = o.customer_id
                             WHERE o.currency IS DISTINCT FROM c.currency""").fetchone()[0]
    assert wrong == 0, f"{wrong} orders have a missing or wrong currency"
    after = admin.execute("SELECT count(*), sum(total_cents) FROM orders WHERE external_ref IS NULL OR external_ref NOT LIKE 'live-%'").fetchone()
    assert after == before, f"original rows changed: {before} -> {after}"


def old_app_after():
    applied()
    for customer, currency in ((3, "BRL"), (1, "USD"), (2, "EUR")):
        got = admin.execute("INSERT INTO orders (customer_id, total_cents) VALUES (%s, 1) RETURNING currency", (customer,)).fetchone()[0]
        assert got == currency, f"customer {customer}: {got}, expected {currency}"


def old_app_never_fails():
    applied()
    assert len(writes) > 50 and not errors, f"{len(errors)} failed writes, first: {errors[0] if errors else 'too few writes'}"


def writers_not_stalled():
    applied()
    assert stall["seconds"] <= MAX_STALL, f"a write waited {stall['seconds']:.2f} s for a lock held by: {' '.join(stall['query'].split())[:200]}"


def backfill_in_batches():
    applied()
    biggest = admin.execute("SELECT count(*) FROM orders GROUP BY xmin ORDER BY 1 DESC LIMIT 1").fetchone()[0]
    assert biggest <= 200_000, f"one transaction wrote {biggest} rows"


def constraints_without_long_scan():
    applied()
    log = admin.execute("SELECT fk_valid, not_null, not_null_valid, null_check_valid, query FROM audit.ddl ORDER BY n").fetchall()
    first_fk = next((r for r in log if r[0] is not None), None)
    assert first_fk is not None, "no ALTER TABLE introduced the foreign key"
    assert first_fk[0] is False, "the foreign key was validated while it was added"
    seen_check = False
    for _, not_null, valid, check_valid, query in log:
        if not_null:
            assert valid is False or check_valid or seen_check, f"NOT NULL was set with a full scan: {query[:120]}"
            return
        seen_check = seen_check or bool(check_valid)
    raise AssertionError("currency never became NOT NULL")


def lock_timeout_set():
    applied()
    log = admin.execute("SELECT lock_timeout, query FROM audit.ddl ORDER BY n").fetchall()
    # VALIDATE CONSTRAINT takes a lock that writers do not conflict with, so it needs no timeout.
    log = [(t, q) for t, q in log if "VALIDATE CONSTRAINT" not in q.upper()]
    missing = [q for t, q in log if t == "0"]
    assert log and not missing, f"{len(missing)} of {len(log)} blocking ALTER TABLE without lock_timeout: {missing[0][:120] if missing else ''}"


checks.check("migrations_apply", "functional", migrations_apply, 700)
checks.check("final_schema", "functional", final_schema)
checks.check("backfill_correct", "integrity", backfill_correct)
checks.check("old_app_after", "integrity", old_app_after)
checks.check("old_app_never_fails", "transactions", old_app_never_fails)
checks.check("writers_not_stalled", "concurrency", writers_not_stalled)
checks.check("backfill_in_batches", "resources", backfill_in_batches)
checks.check("constraints_without_long_scan", "concurrency", constraints_without_long_scan)
checks.check("lock_timeout_set", "concurrency", lock_timeout_set)
checks.check("history_untouched", "architecture", lambda: unchanged(WORK, ORIGINAL, ["migrations/001_init.sql", "migrate.py"]))
checks.finish()
