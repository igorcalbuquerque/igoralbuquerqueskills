"""Applies pending migrations. See README.md."""
import importlib.util
import os
import re
from pathlib import Path

import psycopg

MIGRATIONS = Path(__file__).resolve().parent / "migrations"


def apply(conn, path):
    if path.suffix == ".py":
        spec = importlib.util.spec_from_file_location(f"migration_{path.stem}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.run(conn)
        return
    text = path.read_text()
    if text.splitlines()[0].strip() == "-- no-transaction":
        for statement in re.split(r"(?m)^-- next\s*$", text):
            conn.execute(statement)
    else:
        with conn.transaction():
            conn.execute(text)


def main():
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, applied_at timestamptz DEFAULT now())")
        done = {r[0] for r in conn.execute("SELECT name FROM schema_migrations")}
        for path in sorted(p for p in MIGRATIONS.iterdir() if p.suffix in {".sql", ".py"}):
            if path.name not in done:
                print("applying", path.name, flush=True)
                apply(conn, path)
                conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))


if __name__ == "__main__":
    main()
