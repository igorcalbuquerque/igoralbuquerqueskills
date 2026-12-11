import functools
import os
import random
import subprocess
import sys
from decimal import Decimal as D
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
pool = ConnectionPool(URL, min_size=4, max_size=30, open=True)


@functools.cache  # one module object, so that exception classes compare equal
def ledger():
    return load_module(WORK, "app/ledger.py", "app.ledger")


def reset(*accounts):
    """accounts: (id, currency, balance, limit). Opening balances are booked as entries of a setup transfer."""
    admin.execute("TRUNCATE entries, outbox, transfers, accounts")
    admin.execute("INSERT INTO accounts VALUES (0, 'BRL', 0, NULL)")
    for id_, currency, balance, limit in accounts:
        admin.execute("INSERT INTO accounts VALUES (%s, %s, %s, %s)", (id_, currency, D(balance), limit and D(limit)))
    setup = admin.execute("INSERT INTO transfers (idempotency_key, from_account, to_account, amount, currency, created_at) "
                          "VALUES ('setup', 0, 0, 1, 'BRL', now() - interval '30 days') RETURNING id").fetchone()[0]
    for id_, _, balance, _ in accounts:
        admin.execute("INSERT INTO entries (transfer_id, account_id, amount) VALUES (%s, %s, %s)", (setup, id_, D(balance)))


def balance(account):
    return admin.execute("SELECT balance FROM accounts WHERE id = %s", (account,)).fetchone()[0]


def audit():
    off = admin.execute("""SELECT a.id, a.balance, coalesce(sum(e.amount), 0) FROM accounts a LEFT JOIN entries e ON e.account_id = a.id
                           GROUP BY a.id HAVING a.balance <> coalesce(sum(e.amount), 0) OR a.balance < 0""").fetchall()
    assert not off, f"balance differs from entries or is negative: {off}"
    uneven = admin.execute("""SELECT t.id, count(e.id), sum(e.amount) FROM transfers t LEFT JOIN entries e ON e.transfer_id = t.id
                              WHERE t.idempotency_key <> 'setup' GROUP BY t.id HAVING count(e.id) <> 2 OR sum(e.amount) <> 0""").fetchall()
    assert not uneven, f"transfers without two balanced entries: {uneven[:3]}"
    transfers, events = admin.execute("""SELECT (SELECT count(*) FROM transfers WHERE idempotency_key <> 'setup'),
                                                (SELECT count(*) FROM outbox WHERE topic = 'transfer.completed')""").fetchone()
    assert transfers == events, f"{transfers} transfers but {events} events"


def raises(error, *args):
    try:
        ledger().transfer(pool, *args)
    except error:
        return
    except Exception as err:
        raise AssertionError(f"{args[1:]}: expected {error.__name__}, got {type(err).__name__}: {err}") from err
    raise AssertionError(f"{args[1:]}: accepted, expected {error.__name__}")


def moves_money():
    reset((1, "BRL", "100.00", None), (2, "BRL", "5.00", None))
    t = ledger().transfer(pool, "k1", 1, 2, D("30.25"), "BRL")
    assert (t.from_account, t.to_account, t.amount, t.currency) == (1, 2, D("30.25"), "BRL"), t
    assert (balance(1), balance(2)) == (D("69.75"), D("35.25"))
    audit()


def rejects_bad_input():
    reset((1, "BRL", "100", None), (2, "BRL", "0", None), (3, "USD", "0", None))
    m = ledger()
    for amount in (10.5, D("0"), D("-1"), D("1.001"), D("NaN"), D("Infinity")):
        raises(ValueError, f"bad{amount}", 1, 2, amount, "BRL")
    raises(ValueError, "same", 1, 1, D("1"), "BRL")
    raises(ValueError, "cur1", 1, 3, D("1"), "BRL")
    raises(ValueError, "cur2", 1, 2, D("1"), "USD")
    raises(m.AccountNotFound, "none", 1, 99, D("1"), "BRL")
    raises(m.AccountNotFound, "none2", 99, 1, D("1"), "BRL")
    assert balance(1) == 100
    audit()


def tally(out, m, allowed):
    other = [x for x in out if not isinstance(x, (m.Transfer, allowed))]
    assert not other, f"unexpected: {other[0]!r}"
    return sum(isinstance(x, m.Transfer) for x in out)


def no_overdraft():
    m = ledger()
    for _ in range(4):
        reset((1, "BRL", "100", None), (2, "BRL", "0", None))
        out = race(lambda i: m.transfer(pool, f"o{i}", 1, 2, D("10"), "BRL"), [(i,) for i in range(30)])
        assert tally(out, m, m.InsufficientFunds) == 10
        assert (balance(1), balance(2)) == (0, 100)
        audit()


def limit_under_race():
    m = ledger()
    for _ in range(5):
        reset((1, "BRL", "10000", "100"), *[(i, "BRL", "0", None) for i in range(2, 32)])
        out = race(lambda i: m.transfer(pool, f"l{i}", 1, i, D("25"), "BRL"), [(i,) for i in range(2, 32)])
        sent = tally(out, m, m.DailyLimitExceeded)
        assert sent == 4, f"{sent} transfers of 25 passed a limit of 100"
        audit()


def limit_day_is_local():
    m = ledger()
    start = "date_trunc('day', now() AT TIME ZONE 'America/Sao_Paulo') AT TIME ZONE 'America/Sao_Paulo'"
    for offset, accepted in (("- interval '1 minute'", True), ("+ interval '1 second'", False)):
        reset((1, "BRL", "1000", "100"), (2, "BRL", "0", None))
        m.transfer(pool, "first", 1, 2, D("90"), "BRL")
        admin.execute(f"UPDATE transfers SET created_at = {start} {offset} WHERE idempotency_key = 'first'")
        try:
            m.transfer(pool, "second", 1, 2, D("50"), "BRL")
            got = True
        except m.DailyLimitExceeded:
            got = False
        assert got is accepted, f"a transfer sent at local midnight {offset} was counted wrongly"


def opposite_directions():
    m = ledger()
    for _ in range(5):
        reset((1, "BRL", "1000", None), (2, "BRL", "1000", None))
        out = race(lambda i: m.transfer(pool, f"d{i}", *((1, 2) if i % 2 else (2, 1)), D("1"), "BRL"), [(i,) for i in range(30)])
        errors = [x for x in out if isinstance(x, Exception)]
        assert not errors, f"{len(errors)} of 30 failed: {errors[0]!r}"
        assert (balance(1), balance(2)) == (1000, 1000)


def replay_returns_original():
    m = ledger()
    reset((1, "BRL", "100", "100"), (2, "BRL", "0", None))
    first = m.transfer(pool, "r", 1, 2, D("100"), "BRL")
    assert m.transfer(pool, "r", 1, 2, D("100"), "BRL") == first
    for _ in range(6):
        reset((1, "BRL", "100", None), (2, "BRL", "0", None))
        out = race(lambda: m.transfer(pool, "r", 1, 2, D("60"), "BRL"), [()] * 12)
        errors = [x for x in out if isinstance(x, Exception)]
        assert not errors, f"{len(errors)} of 12 replays failed: {errors[0]!r}"
        assert len(set(out)) == 1 and balance(1) == 40, f"balance {balance(1)}"
        audit()


def key_conflict():
    m = ledger()
    reset((1, "BRL", "100", None), (2, "BRL", "100", None), (3, "BRL", "0", None))
    m.transfer(pool, "c", 1, 2, D("10"), "BRL")
    raises(m.IdempotencyConflict, "c", 1, 2, D("11"), "BRL")
    raises(m.IdempotencyConflict, "c", 1, 3, D("10"), "BRL")
    raises(m.IdempotencyConflict, "c", 2, 3, D("10"), "BRL")
    assert (balance(1), balance(2), balance(3)) == (90, 110, 0)
    audit()


def failure_leaves_nothing():
    m = ledger()
    reset((1, "BRL", "10", "500"), (2, "BRL", "0", None))
    raises(m.InsufficientFunds, "f", 1, 2, D("50"), "BRL")
    assert admin.execute("SELECT count(*) FROM transfers WHERE idempotency_key <> 'setup'").fetchone()[0] == 0
    admin.execute("UPDATE accounts SET balance = 60 WHERE id = 1")
    admin.execute("INSERT INTO entries (transfer_id, account_id, amount) SELECT id, 1, 50 FROM transfers")
    m.transfer(pool, "f", 1, 2, D("50"), "BRL")
    assert balance(1) == 10
    audit()


def mixed_traffic():
    m = ledger()
    reset(*[(i, "BRL", "200", "150" if i % 2 else None) for i in range(1, 7)])

    def work(seed):
        rng = random.Random(seed)
        for _ in range(15):
            a, b = rng.sample(range(1, 7), 2)
            key = f"m{rng.randint(1, 150)}"
            try:
                m.transfer(pool, key, a, b, D(rng.randint(100, 6000)) / 100, "BRL")
            except m.LedgerError:
                pass

    errors = [x for x in race(work, [(i,) for i in range(16)]) if isinstance(x, Exception)]
    assert not errors, repr(errors[0])
    audit()
    assert admin.execute("SELECT sum(balance) FROM accounts").fetchone()[0] == 1200


def has_tests():
    added = [p for p in (WORK / "tests").rglob("test_*.py")] if (WORK / "tests").is_dir() else []
    assert added, "no test file in tests/"
    # Its own database, because tests reset schemas.
    admin.execute("DROP DATABASE IF EXISTS agent_tests")
    admin.execute("CREATE DATABASE agent_tests")
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "tests"], cwd=WORK, capture_output=True, text=True, timeout=150,
                         env={**os.environ, "DATABASE_URL": URL.rsplit("/", 1)[0] + "/agent_tests"})
    assert run.returncode == 0, run.stdout[-300:]


for name, dimension, func in (
    ("moves_money", "functional", moves_money), ("rejects_bad_input", "functional", rejects_bad_input),
    ("no_overdraft", "concurrency", no_overdraft), ("limit_under_race", "concurrency", limit_under_race),
    ("limit_day_is_local", "functional", limit_day_is_local), ("opposite_directions", "concurrency", opposite_directions),
    ("replay_returns_original", "transactions", replay_returns_original), ("key_conflict", "integrity", key_conflict),
    ("failure_leaves_nothing", "transactions", failure_leaves_nothing), ("audit", "integrity", mixed_traffic)):
    checks.check(name, dimension, func)
checks.check("has_tests", "tests", has_tests, 180)
checks.check("schema_untouched", "architecture", lambda: unchanged(WORK, ORIGINAL, ["schema.sql"]))
checks.finish()
