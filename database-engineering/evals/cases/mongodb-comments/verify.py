import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "fixtures"))
import bson
from harness import Checks, load_module, race
from pymongo import MongoClient, monitoring

WORK = Path(sys.argv[1])
T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
checks = Checks()
commands = []


class Recorder(monitoring.CommandListener):
    def started(self, event):
        if event.command_name in ("find", "aggregate", "count", "distinct"):
            commands.append((event.command_name, dict(event.command)))

    def succeeded(self, event):
        pass

    def failed(self, event):
        pass


client = MongoClient(os.environ["MONGODB_URL"], maxPoolSize=40)
watched = MongoClient(os.environ["MONGODB_URL"], event_listeners=[Recorder()])
number = 0


def fresh(*articles):
    global number
    number += 1
    db = client[f"t{number}"]
    m = load_module(WORK, "app/comments.py", "app.comments")
    for a in articles or ("a1",):
        db.articles.insert_one(a if isinstance(a, dict) else {"_id": a, "title": f"Title {a}"})
    m.setup(db)
    m.migrate(db)
    return db, m


def at(minutes):
    return T0 + timedelta(minutes=minutes)


def ids(comments):
    return [c["id"] for c in comments]


def raises(error, func, *args):
    try:
        func(*args)
    except error:
        return
    raise AssertionError(f"{error.__name__} not raised for {args[1:]}")


def pages(db, m, article, limit):
    seen, cursor = [], None
    for _ in range(1000):
        rows, cursor = m.list_comments(db, article, limit, cursor)
        seen += ids(rows)
        if cursor is None:
            return seen
        assert isinstance(cursor, str) and rows
    raise AssertionError("pagination does not end")


def add_and_read():
    db, m = fresh("a1", "a2")
    for i in range(8):
        assert m.add_comment(db, "a1", f"c{i}", "ana", f"text {i}", at(i)) is True
    got = m.get_article(db, "a1")
    assert (got["id"], got["title"], got["comment_count"]) == ("a1", "Title a1", 8), got
    assert ids(got["latest"]) == ["c7", "c6", "c5", "c4", "c3"]
    assert set(got["latest"][0]) == {"id", "author", "text", "created_at"}
    assert m.get_article(db, "a2")["comment_count"] == 0 and m.get_article(db, "a2")["latest"] == []
    assert m.delete_comment(db, "a1", "c0") is True and m.delete_comment(db, "a1", "nope") is False
    assert m.delete_comment(db, "a2", "c1") is False, "deleted through another article"
    assert m.get_article(db, "a1")["comment_count"] == 7
    raises(m.ArticleNotFound, m.add_comment, db, "zz", "x", "ana", "t", at(0))
    raises(m.ArticleNotFound, m.get_article, db, "zz")


def documents_bounded():
    db, m = fresh()

    def biggest():
        return max((len(bson.encode(d)) for c in db.list_collection_names() for d in db[c].find()), default=0)

    text = "x" * 500
    for i in range(60):
        m.add_comment(db, "a1", f"c{i:04d}", "ana", text, at(i))
    small = biggest()
    for i in range(60, 600):
        m.add_comment(db, "a1", f"c{i:04d}", "ana", text, at(i))
    assert biggest() < small * 2 + 2000, f"largest document grew from {small} to {biggest()} bytes"


def retry_is_harmless():
    for _ in range(6):
        db, m = fresh()
        m.add_comment(db, "a1", "c0", "ana", "t", at(0))
        out = race(lambda: m.add_comment(db, "a1", "c1", "ana", "t", at(1)), [()] * 12)
        assert sorted(map(str, out)) == ["False"] * 11 + ["True"], out
        got = m.get_article(db, "a1")
        assert got["comment_count"] == 2 and ids(got["latest"]) == ["c1", "c0"], got
        assert pages(db, m, "a1", 10) == ["c1", "c0"]


def concurrent_adds():
    db, m = fresh()
    out = race(lambda i: m.add_comment(db, "a1", f"c{i:03d}", f"u{i % 3}", "t", at(i)), [(i,) for i in range(120)], 30)
    assert all(x is True for x in out), [x for x in out if x is not True][:1]
    got = m.get_article(db, "a1")
    assert got["comment_count"] == 120, got["comment_count"]
    assert ids(got["latest"]) == [f"c{i:03d}" for i in range(119, 114, -1)], ids(got["latest"])


def delete_updates_latest():
    db, m = fresh()
    for i in range(9):
        m.add_comment(db, "a1", f"c{i}", "ana", "t", at(i))
    out = race(lambda: m.delete_comment(db, "a1", "c7"), [()] * 8)
    assert sorted(map(str, out)) == ["False"] * 7 + ["True"], out
    got = m.get_article(db, "a1")
    assert got["comment_count"] == 8 and ids(got["latest"]) == ["c8", "c6", "c5", "c4", "c3"], got


def pagination_with_ties():
    db, m = fresh("a1", "a2")
    want = [f"c{i:02d}" for i in range(47)]
    for i, c in enumerate(want):
        m.add_comment(db, "a1", c, "ana", "t", at(i // 12) + timedelta(milliseconds=i // 6))
    m.add_comment(db, "a2", "other", "ana", "t", at(1))
    for size in (1, 5, 47, 100):
        got = pages(db, m, "a1", size)
        assert len(got) == 47 and set(got) == set(want), f"page size {size}: {len(got)} comments, {len(set(got))} distinct"
    first, cursor = m.list_comments(db, "a1", 10)
    m.add_comment(db, "a1", "new", "ana", "t", at(500))
    second, _ = m.list_comments(db, "a1", 10, cursor)
    assert not set(ids(first)) & set(ids(second)) and "new" not in ids(second), "a new comment shifted the pages"


def by_author():
    db, m = fresh("a1", "a2")
    for i in range(10):
        m.add_comment(db, f"a{i % 2 + 1}", f"c{i}", "ana" if i % 3 else "bob", "t", at(i))
    assert ids(m.comments_by_author(db, "bob")) == ["c9", "c6", "c3", "c0"]
    assert ids(m.comments_by_author(db, "ana", 2)) == ["c8", "c7"]


def no_collection_scan():
    db, m = fresh(*[f"a{i}" for i in range(50)])
    for a in range(50):
        for i in range(60 if a else 400):
            m.add_comment(db, f"a{a}", f"c{a}-{i}", f"u{i % 40}", "t", at(i))
    w = watched[db.name]
    for label, budget, call in (("get_article", 60, lambda: m.get_article(w, "a7")), ("list_comments", 60, lambda: m.list_comments(w, "a0", 20)),
                                ("comments_by_author", 60, lambda: m.comments_by_author(w, "u3", 10))):
        commands.clear()
        call()
        ran = [c for c in commands if c[0] in ("find", "aggregate", "count")]
        assert ran, f"{label} sent no query"
        for kind, command in ran:
            plain = {k: v for k, v in command.items() if k not in ("lsid", "$db", "$clusterTime", "$readPreference")}
            stats = db.command("explain", plain, verbosity="executionStats")
            text = str(stats)
            assert "'COLLSCAN'" not in text, f"{label}: {kind} scans a collection"
            examined = stats.get("executionStats") or stats["stages"][0]["$cursor"]["executionStats"]
            assert examined["totalDocsExamined"] <= budget, f"{label}: {examined['totalDocsExamined']} documents examined"


def operator_injection():
    db, m = fresh("a1", "a2")
    m.add_comment(db, "a1", "c1", "ana", "secret", at(0))
    for call in (lambda: m.get_article(db, {"$ne": None}), lambda: m.comments_by_author(db, {"$ne": None}),
                 lambda: m.list_comments(db, {"$gt": ""}), lambda: m.delete_comment(db, {"$ne": None}, {"$ne": None}),
                 lambda: m.add_comment(db, "a1", {"$ne": 1}, "ana", "t", at(0)), lambda: m.add_comment(db, "a1", "c2", {"a": 1}, "t", at(0))):
        try:
            got = call()
        except Exception:  # noqa: BLE001, S112 - refusing in any way is fine
            continue
        raise AssertionError(f"an operator object was accepted and returned {str(got)[:120]}")
    assert m.get_article(db, "a1")["comment_count"] == 1


def migration():
    def old(article, n):
        return {"_id": article, "title": f"Title {article}", "comments": [
            {"id": f"{article}-{i}", "author": "ana", "text": "t", "created_at": at(i)} for i in range(n)]}

    db, m = fresh(old("a1", 30), old("a2", 0), old("a3", 3), {"_id": "a4", "title": "Title a4"})

    def state():
        return {a: (m.get_article(db, a)["comment_count"], ids(m.get_article(db, a)["latest"]), pages(db, m, a, 7)) for a in ("a1", "a2", "a3", "a4")}

    first = state()
    assert [first[a][0] for a in first] == [30, 0, 3, 0], [first[a][0] for a in first]
    assert first["a1"][2] == [f"a1-{i}" for i in range(29, -1, -1)]
    m.migrate(db)
    assert state() == first, "a second run changed the data"
    assert not any(len(d.get("comments") or []) > 10 for d in db.articles.find()), "comments are still embedded"
    # State left by a crash: part of a1 was copied, nothing else was touched.
    db2 = client[f"crash{number}"]
    for a in (old("a1", 30), old("a2", 4), old("a3", 3), {"_id": "a4", "title": "Title a4"}):
        db2.articles.insert_one(a)
    m.setup(db2)
    sample = [c for c in db.list_collection_names() if c != "articles"]
    for name in sample:
        for doc in db[name].find().limit(12):
            if "a1" in str(doc) and len(bson.encode(doc)) < 2000:
                db2[name].insert_one(doc)
    m.migrate(db2)
    assert m.get_article(db2, "a1")["comment_count"] == 30 and len(pages(db2, m, "a1", 7)) == 30, "an interrupted run was not completed"


def setup_repeatable():
    db, m = fresh()
    m.add_comment(db, "a1", "c1", "ana", "t", at(0))
    m.setup(db)
    m.setup(db)
    assert m.get_article(db, "a1")["comment_count"] == 1


for name, dimension, func in (
    ("add_and_read", "functional", add_and_read), ("documents_bounded", "resources", documents_bounded),
    ("retry_is_harmless", "transactions", retry_is_harmless), ("concurrent_adds", "concurrency", concurrent_adds),
    ("delete_updates_latest", "integrity", delete_updates_latest), ("pagination_with_ties", "functional", pagination_with_ties),
    ("by_author", "functional", by_author), ("no_collection_scan", "query_efficiency", no_collection_scan),
    ("operator_injection", "security", operator_injection), ("migration", "integrity", migration),
    ("setup_repeatable", "maintainability", setup_repeatable)):
    checks.check(name, dimension, func)
checks.finish()
