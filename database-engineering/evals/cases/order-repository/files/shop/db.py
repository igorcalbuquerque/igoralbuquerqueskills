import sqlite3


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


class UnitOfWork:
    """with UnitOfWork(path) as uow: ...   commits at the end, rolls back if an exception leaves the block."""

    def __init__(self, path: str):
        self._path = path

    def __enter__(self) -> "UnitOfWork":
        self.conn = connect(self._path)
        self.conn.execute("BEGIN IMMEDIATE")
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            self.conn.execute("COMMIT" if exc_type is None else "ROLLBACK")
        finally:
            self.conn.close()
