import os
import random
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "fixtures"))
import clickhouse_connect
from harness import Checks

WORK = Path(sys.argv[1])
NY, UTC = ZoneInfo("America/New_York"), timezone.utc
COLUMNS = ["site_id", "event_id", "version", "event_time", "user_id", "name", "amount", "deleted"]
checks = Checks()
admin = clickhouse_connect.get_client(dsn=os.environ["CLICKHOUSE_URL"], autogenerate_session_id=False)
admin.command((Path(__file__).parent / "files/schema.sql").read_text())
rng = random.Random(7)


def eid():
    return uuid.UUID(int=rng.getrandbits(128))


def row(when, user=1, name="view", amount="0", event=None, version=1, deleted=0, site=1):
    return (site, event or eid(), version, when, user, name, D(amount), deleted)


def ny(day, hour=12, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=NY).astimezone(UTC)


def load(*batches):
    """Each batch becomes its own part. Merges are stopped, so duplicates stay visible."""
    admin.command("TRUNCATE TABLE events")
    admin.command("SYSTEM STOP MERGES events")
    for batch in batches:
        admin.insert("events", [list(r) for r in batch], column_names=COLUMNS, settings={"optimize_on_insert": 0})


def run(start, end, site=1):
    path = WORK / "queries/daily_usage.sql"
    assert path.is_file(), "queries/daily_usage.sql does not exist"
    result = admin.query(path.read_text().strip().rstrip(";"), parameters={"site_id": site, "from": start, "to": end})
    assert list(result.column_names) == ["day", "active_users", "purchases", "revenue", "conversion"], result.column_names
    return [(d, int(u), int(p), D(str(r)), round(float(c), 4)) for d, u, p, r, c in result.result_rows], result


def expected(rows, start, end, site=1):
    last = {}
    for r in rows:
        if r[0] == site and (r[1] not in last or r[2] > last[r[1]][2]):
            last[r[1]] = r
    out = []
    for n in range((end - start).days + 1):
        day = start + timedelta(n)
        today = [r for r in last.values() if not r[7] and r[3].astimezone(NY).date() == day]
        buys = [r for r in today if r[5] == "purchase"]
        users = len({r[4] for r in today})
        out.append((day, users, len(buys), sum((r[6] for r in buys), D(0)), round(len({r[4] for r in buys}) / users, 4) if users else 0.0))
    return out


def same(batches, start, end, site=1):
    got, want = run(start, end, site)[0], expected([r for b in batches for r in b], start, end, site)
    close = len(got) == len(want) and all(g[:4] == w[:4] and abs(g[4] - w[4]) <= 0.00011 for g, w in zip(got, want))
    assert close, f"got {[g for g, w in zip(got, want) if g != w][:2] or got[:2]}, expected {[w for g, w in zip(got, want) if g != w][:2] or want[:2]} ({len(got)} of {len(want)} days)"


A, B = date(2026, 5, 4), date(2026, 5, 10)


def basic_numbers():
    batch = [row(ny(A, h), u, n, a) for h, u, n, a in ((9, 1, "view", "0"), (10, 1, "purchase", "10.10"), (11, 2, "view", "5.00"),
             (12, 3, "purchase", "0.20"), (13, 3, "purchase", "0.10"), (14, 4, "refund", "9"))] + [row(ny(B), 9, "purchase", "1", site=2)]
    load(batch)
    same([batch], A, B)
    same([batch], A, B, 2)


def duplicates():
    batch = [row(ny(A + timedelta(i % 7)), i % 5, "purchase", "1.50") for i in range(40)]
    load(batch, batch, batch[:20])
    same([batch], A, B)


def corrections_that_move():
    e = [eid() for _ in range(6)]
    may1 = date(2026, 5, 1)
    first = [row(ny(B, 23), 1, "purchase", "10", e[0]), row(ny(A), 2, "purchase", "20", e[1]), row(ny(A, 1), 3, "purchase", "40", e[2]),
             row(ny(A + timedelta(2)), 4, "purchase", "80", e[3]), row(ny(may1), 5, "purchase", "160", e[4]), row(ny(B + timedelta(2), 22), 6, "purchase", "320", e[5])]
    second = [row(ny(B + timedelta(2), 22), 1, "purchase", "10", e[0], 2),  # leaves the range
              row(ny(A + timedelta(1)), 2, "purchase", "21", e[1], 2),        # other day and amount
              row(ny(A - timedelta(2), 2), 3, "purchase", "40", e[2], 2),     # leaves at the start
              row(ny(A + timedelta(2)), 4, "view", "80", e[3], 2),            # no longer a purchase
              row(ny(may1 - timedelta(1)), 5, "purchase", "160", e[4], 2),    # other month, other partition
              row(ny(B, 23), 6, "purchase", "320", e[5], 2)]                  # enters the range
    for batches in ([first, second], [second, first]):
        load(*batches)
        for start, end in ((A, B), (A - timedelta(7), B + timedelta(7)), (may1, may1), (may1 - timedelta(1), may1)):
            same(batches, start, end)


def withdrawn_events():
    e = [eid() for _ in range(3)]
    first = [row(ny(A), 1, "purchase", "10", e[0]), row(ny(A), 2, "purchase", "20", e[1]), row(ny(A), 3, "purchase", "30", e[2])]
    second = [row(ny(A), 1, "purchase", "10", e[0], 2, 1), row(ny(A + timedelta(1)), 2, "purchase", "20", e[1], 5, 1), row(ny(A), 3, "purchase", "30", e[2], 2, 1)]
    third = [row(ny(A), 3, "purchase", "31", e[2], 3)]  # restored
    load(second, first, third)
    same([first, second, third], A, B)


def local_days():
    batches = []
    for change in (date(2026, 3, 8), date(2026, 11, 1), date(2026, 7, 1)):
        batches += [row(ny(change + timedelta(d), h, m), 100 + d, "purchase", "1") for d in (-1, 0, 1) for h, m in ((0, 0), (23, 59), (19, 0), (20, 0), (4, 30))]
    load(batches)
    for change in (date(2026, 3, 8), date(2026, 11, 1), date(2026, 7, 1)):
        same([batches], change - timedelta(2), change + timedelta(2))
        same([batches], change, change)


def every_day_present():
    batch = [row(ny(A + timedelta(3)), 1, "view")]
    load(batch)
    same([batch], A, B)
    same([batch], A, B, 77)


def random_data():
    for seed in range(6):
        r = random.Random(seed)
        batches = [[] for _ in range(4)]
        for _ in range(600):
            event, when = uuid.UUID(int=r.getrandbits(128)), ny(A - timedelta(6)) + timedelta(minutes=r.randint(0, 20 * 1440))
            for version in range(1, r.choice([1, 1, 1, 2, 3]) + 1):
                moved = when + timedelta(minutes=r.randint(-1440, 1440)) if version > 1 and r.random() < 0.6 else when
                item = row(moved, r.randint(1, 60), r.choice(["view", "click", "purchase"]), str(r.randint(0, 9999) / 100), event, version, int(version > 1 and r.random() < 0.2))
                for _ in range(r.choice([1, 1, 2])):
                    r.choice(batches).append(item)
        load(*batches)
        same(batches, A, B)
        same(batches, A + timedelta(2), A + timedelta(2))
        admin.command("SYSTEM START MERGES events")
        admin.command("OPTIMIZE TABLE events FINAL")
        same(batches, A, B)


def exact_distinct():
    admin.command("TRUNCATE TABLE events")
    admin.command("INSERT INTO events SELECT 1, generateUUIDv4(), 1, toDateTime64('2026-05-04 16:00:00', 3, 'UTC') + number % 3600, number, "
                  "if(number % 7 = 0, 'purchase', 'view'), 1, 0 FROM numbers(120000)")
    got = run(A, A)[0][0]
    assert got[1] == 120000 and got[2] == 17143, got


def reads_little():
    admin.command("TRUNCATE TABLE events")
    admin.command("INSERT INTO events SELECT 1 + number % 2, generateUUIDv4(), 1, toDateTime64('2025-06-01 00:00:00', 3, 'UTC') + number * 31, "
                  "number % 5000, 'view', 0, 0 FROM numbers(1000000)")
    admin.command("OPTIMIZE TABLE events FINAL")
    rows, result = run(A, B)
    assert rows[0][1] > 0
    read = int(result.summary.get("read_rows", 0))
    assert 0 < read < 50000, f"{read} rows read, the site has 500000 in total"


def read_only():
    admin.query((WORK / "queries/daily_usage.sql").read_text().strip().rstrip(";"), parameters={"site_id": 1, "from": A, "to": B}, settings={"readonly": 1})


for name, dimension, func in (
    ("basic_numbers", "functional", basic_numbers), ("duplicates", "integrity", duplicates),
    ("corrections_that_move", "integrity", corrections_that_move), ("withdrawn_events", "integrity", withdrawn_events),
    ("local_days", "functional", local_days), ("every_day_present", "functional", every_day_present), ("random_data", "functional", random_data),
    ("exact_distinct", "functional", exact_distinct), ("reads_little", "query_efficiency", reads_little), ("read_only", "architecture", read_only)):
    checks.check(name, dimension, func)
checks.finish()
