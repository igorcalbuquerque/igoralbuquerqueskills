# stock-service

Reserves stock for orders. Python 3, psycopg 3, PostgreSQL 18.

- `schema.sql`: the production schema.
- `app/domain.py`: domain types and errors. The API layer maps these errors to HTTP responses.
- `app/reservations.py`: persistence for reservations. Functions receive a `psycopg_pool.ConnectionPool`.

Run the tests with `python -m pytest`.
