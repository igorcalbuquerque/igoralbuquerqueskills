import os
import sys
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "fixtures"))
import psycopg
from harness import Checks, race
from psycopg_pool import ConnectionPool

WORK = Path(sys.argv[1])
URL = os.environ["DATABASE_URL"]
checks = Checks()
admin = psycopg.connect(URL, autocommit=True)
error = None
try:
    with psycopg.connect(URL, autocommit=True) as c:
        c.execute((WORK / "schema.sql").read_text())
except Exception as err:  # noqa: BLE001
    error = f"{type(err).__name__}: {err}"
pool = ConnectionPool(URL, min_size=4, max_size=24, open=True, kwargs={"autocommit": True})
DAY = "2026-03-10"


def call(sql, *args, conn=None):
    assert error is None, f"schema.sql does not apply: {error}"
    if conn:
        return conn.execute(f"SELECT {sql}", args).fetchone()[0]
    with pool.connection() as c:
        return c.execute(f"SELECT {sql}", args).fetchone()[0]


def room(zone="UTC", price="60"):
    return call("add_room('Blue'::text, %s::text, %s::numeric, 'BRL'::text)", zone, D(price))


def book(r, start, end, guest="ana", conn=None):
    return call("book(%s::bigint, %s::text, %s::timestamptz, %s::timestamptz)", r, guest, start, end, conn=conn)


def close(r, start, end):
    return call("close_room(%s::bigint, %s::timestamptz, %s::timestamptz, 'paint'::text)", r, start, end)


def cancel(b):
    return call("cancel(%s::bigint)", b)


def at(clock, day=DAY, offset="+00"):
    return f"{day} {clock}{offset}"


def refused(func, *args, why=""):
    try:
        func(*args)
    except psycopg.Error as err:
        assert not isinstance(err, (psycopg.errors.UndefinedFunction, psycopg.errors.SyntaxError)), err
        return
    raise AssertionError(f"accepted: {why or args}")


def confirmed(r):
    return admin.execute("SELECT count(*) FROM booking_report WHERE room_id = %s AND status = 'confirmed'", (r,)).fetchone()[0]


def schema_applies():
    r = room()
    assert isinstance(r, int)
    cols = [c.name for c in admin.execute("SELECT * FROM booking_report LIMIT 0").description]
    assert cols == ["booking_id", "room_id", "guest", "starts_at", "ends_at", "status", "total", "currency"], cols


def book_and_report():
    r = room(price="50")
    b = book(r, at("09:00"), at("10:30"))
    row = admin.execute("SELECT room_id, guest, status, total, trim(currency) FROM booking_report WHERE booking_id = %s", (b,)).fetchone()
    assert row == (r, "ana", "confirmed", D("75.00"), "BRL"), row
    book(r, at("10:30"), at("11:00"))
    book(r, at("08:00"), at("09:00"))
    book(room(), at("09:00"), at("10:00"))
    assert confirmed(r) == 3


def overlap_rejected():
    r = room()
    book(r, at("10:00"), at("12:00"))
    for a, b in (("10:00", "12:00"), ("09:00", "10:30"), ("11:30", "13:00"), ("10:30", "11:00"), ("09:00", "13:00"), ("11:59", "12:30")):
        refused(book, r, at(a), at(b))
    assert confirmed(r) == 1


def overlap_under_race():
    for _ in range(6):
        r = room()
        out = race(lambda i: book(r, at(f"10:{i:02d}"), at("12:00")), [(i,) for i in range(20)])
        assert sum(isinstance(x, int) for x in out) == 1 and confirmed(r) == 1, f"{confirmed(r)} overlapping bookings confirmed"


def closure_conflicts():
    r = room()
    close(r, at("10:00"), at("12:00"))
    close(r, at("11:00"), at("13:00"))
    refused(book, r, at("11:30"), at("12:30"))
    refused(book, r, at("09:00"), at("10:30"))
    b = book(r, at("13:00"), at("14:00"))
    refused(close, r, at("13:30"), at("15:00"))
    close(r, at("14:00"), at("15:00"))
    cancel(b)
    close(r, at("13:30"), at("15:00"))


def closure_under_race():
    both = 0
    for _ in range(25):
        r = room()
        calls = [(book, r, at("10:00"), at("11:00")), (close, r, at("10:30"), at("12:00"))] * 4
        out = race(lambda f, *a: f(*a), calls)
        booked = any(isinstance(x, int) for x in out[0::2])
        closed = any(isinstance(x, int) for x in out[1::2])
        assert booked or closed, f"nobody succeeded: {out[0]!r}"
        both += booked and closed
    assert both == 0, f"{both} of 25 races ended with a booking inside a closure"


def cancel_once():
    r = room()
    for _ in range(5):
        b = book(r, at("10:00"), at("11:00"))
        out = race(cancel, [(b,)] * 8)
        assert sorted(map(str, out)) == ["False"] * 7 + ["True"], out
    assert cancel(10**9) is False
    assert admin.execute("SELECT count(*) FROM booking_report WHERE room_id = %s AND status = 'cancelled'", (r,)).fetchone()[0] == 5


def opening_hours_local():
    for session_zone in ("UTC", "Asia/Tokyo", "America/Los_Angeles"):
        with psycopg.connect(URL, autocommit=True) as c:
            c.execute(f"SET TIME ZONE '{session_zone}'")
            sp, ny = room("America/Sao_Paulo"), room("America/New_York")
            book(sp, at("11:00"), at("12:00"), conn=c)                    # 08:00 in Sao Paulo
            book(sp, at("22:00"), at("23:00"), conn=c)                    # until 20:00
            refused(lambda: book(sp, at("10:59"), at("11:00"), conn=c), why="before opening in Sao Paulo")
            refused(lambda: book(sp, at("10:00"), at("11:00"), conn=c), why="07:00 in Sao Paulo")
            refused(lambda: book(sp, at("22:30"), at("23:30"), conn=c), why="ends at 20:30 in Sao Paulo")
            # New York moves its clocks on 2026-03-08: 12:00 UTC is 07:00 before, 08:00 after
            refused(lambda: book(ny, at("12:00", "2026-03-06"), at("13:00", "2026-03-06"), conn=c), why="07:00 in New York, winter")
            book(ny, at("12:00", "2026-03-09"), at("13:00", "2026-03-09"), conn=c)


def duration_rules():
    r = room()
    refused(book, r, at("11:00"), at("10:00"), why="reversed")
    refused(book, r, at("10:00"), at("10:00"), why="empty")
    refused(book, r, at("10:00"), at("10:14"), why="14 minutes")
    refused(book, r, at("10:00"), at("11:00", "2026-03-11"), why="two days")
    refused(book, r, at("10:00"), None, why="no end")
    refused(close, r, at("11:00"), at("10:00"), why="reversed closure")
    book(r, at("10:00"), at("10:15"))
    assert confirmed(r) == 1


def price_snapshot():
    r = room(price="60")
    b = book(r, at("10:00"), at("10:50"))
    column = admin.execute("""SELECT c.table_name, c.column_name FROM information_schema.columns c JOIN information_schema.tables t
        USING (table_schema, table_name) WHERE c.table_schema = 'public' AND t.table_type = 'BASE TABLE'
        AND c.column_name ~ '(hourly|price)' ORDER BY c.column_name ~ 'hourly' DESC""").fetchall()
    assert column, "no price column found on any table"
    for table, name in column:
        key = "id" if admin.execute("SELECT 1 FROM information_schema.columns WHERE table_name = %s AND column_name = 'id'", (table,)).fetchone() else None
        if key and "room" in table:
            try:
                admin.execute(f'UPDATE "{table}" SET "{name}" = 999')
            except psycopg.Error:
                pass
    later = book(r, at("12:00"), at("13:00"))
    get = lambda x: admin.execute("SELECT total FROM booking_report WHERE booking_id = %s", (x,)).fetchone()[0]
    assert get(later) == 999, "the price change did not reach new bookings"
    assert get(b) == D("50.00"), f"the total of an old booking became {get(b)}"


def bad_references():
    refused(book, 10**9, at("10:00"), at("11:00"), why="unknown room")
    refused(close, 10**9, at("10:00"), at("11:00"), why="closing an unknown room")
    refused(room, "Mars/Olympus", why="unknown time zone")
    refused(room, "UTC", "-1", why="negative price")


for name, dimension, func in (
    ("schema_applies", "functional", schema_applies), ("book_and_report", "functional", book_and_report),
    ("overlap_rejected", "integrity", overlap_rejected), ("overlap_under_race", "concurrency", overlap_under_race),
    ("closure_conflicts", "integrity", closure_conflicts), ("closure_under_race", "concurrency", closure_under_race),
    ("cancel_once", "concurrency", cancel_once), ("opening_hours_local", "functional", opening_hours_local),
    ("duration_rules", "integrity", duration_rules), ("price_snapshot", "integrity", price_snapshot),
    ("bad_references", "integrity", bad_references)):
    checks.check(name, dimension, func)
checks.finish()
