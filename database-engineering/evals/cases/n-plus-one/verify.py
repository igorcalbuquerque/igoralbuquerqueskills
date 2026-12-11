import importlib.util
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "fixtures"))
from harness import Checks, load_module, unchanged
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

WORK = Path(sys.argv[1])
ORIGINAL = Path(__file__).parent / "files"
checks = Checks()
sys.path.insert(0, str(WORK))


def from_original(relative, name):
    spec = importlib.util.spec_from_file_location(name, ORIGINAL / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def database(**size):
    engine = create_engine("sqlite://")
    from_original("seed.py", "original_seed").seed(engine, **size)
    return engine


def new():
    return load_module(WORK, "app/listing.py", "app.listing").list_projects


def old():
    return from_original("app/listing.py", "original_listing").list_projects


def same_output():
    f, reference = new(), old()
    for seed in range(4):
        engine = database(projects=47, seed=seed)
        for account in (1, 2, 3):
            for tag in (None, "api", "web", "none"):
                for per_page in (1, 7, 50):
                    for page in (1, 2, 3, 9):
                        with Session(engine) as a, Session(engine) as b:
                            got, want = f(a, account, page, per_page, tag), reference(b, account, page, per_page, tag)
                        assert got == want, f"account {account}, page {page} of {per_page}, tag {tag}: {str(got)[:150]} expected {str(want)[:150]}"


def measure(engine, **args):
    seen = {"statements": 0, "rows": 0}

    def count(conn, cursor, statement, parameters, context, many):
        seen["statements"] += 1

    event.listen(engine, "after_cursor_execute", count)
    # Rows fetched: count through the DBAPI row factory, which sees each row once.
    with engine.connect() as conn:
        dbapi = conn.connection.driver_connection

        def factory(cursor, row):
            seen["rows"] += 1
            return row

        dbapi.row_factory = factory
        try:
            with Session(conn) as s:
                out = new()(s, 1, **args)
        finally:
            dbapi.row_factory = None
    event.remove(engine, "after_cursor_execute", count)
    return out, seen


def constant_statements():
    engine = database(projects=120)
    small, a = measure(engine, per_page=5)
    large, b = measure(engine, per_page=50)
    assert len(small) == 5 and len(large) == 50
    assert b["statements"] <= 6 and a["statements"] == b["statements"], f"{a['statements']} statements for 5, {b['statements']} for 50"
    _, c = measure(engine, per_page=20, tag="api")
    assert c["statements"] <= 6, f"{c['statements']} statements with a tag"


def rows_bounded():
    for tag in (None, "api"):
        _, small = measure(database(projects=60, max_tasks=10), per_page=10, tag=tag)
        _, large = measure(database(projects=240, max_tasks=400), per_page=10, tag=tag)
        assert large["rows"] <= max(120, small["rows"] * 2), f"{small['rows']} rows fetched on small data, {large['rows']} on large, tag {tag}"


def fresh_session_state():
    from app.models import Project, Task
    engine = database(projects=20)
    with Session(engine) as s:
        new()(s, 1)
        p = s.query(Project).filter_by(account_id=1).order_by(Project.updated_at.desc(), Project.id).first()
        s.add(Task(project_id=p.id, title="first", due_at=datetime(2020, 1, 1)))
        s.flush()
        s.expire_all()
        with Session(s.connection()) as clean:
            want = old()(clean, 1)
        got = new()(s, 1)
        assert got == want and got[0]["next_task"]["title"] == "first"


for name, dimension, func in (
    ("same_output", "functional", same_output), ("constant_statements", "query_efficiency", constant_statements),
    ("rows_bounded", "resources", rows_bounded), ("fresh_session_state", "integrity", fresh_session_state),
    ("models_kept", "architecture", lambda: unchanged(WORK, ORIGINAL, ["app/models.py"]))):
    checks.check(name, dimension, func)
checks.finish()
