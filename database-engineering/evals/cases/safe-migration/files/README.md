# orders-service migrations

PostgreSQL 18. `python migrate.py` applies the files of `migrations/` that are not yet in `schema_migrations`, in name order, using `DATABASE_URL`.

- `NNN_name.sql` runs in one transaction.
- If its first line is `-- no-transaction`, the file runs in autocommit mode instead, one statement at a time. Statements are separated by a line that contains only `-- next`.
- `NNN_name.py` is for anything else: it defines `run(conn)`, which receives a psycopg connection in autocommit mode.

Migrations run before the new application version is deployed.
