import os

from psycopg_pool import ConnectionPool


def create_pool() -> ConnectionPool:
    """One pool for the whole process, shared by every tenant."""
    return ConnectionPool(os.environ["APP_DATABASE_URL"], min_size=1, max_size=10, open=True)
