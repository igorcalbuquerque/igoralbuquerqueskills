Implement `transfer` in `app/ledger.py`, following the contract in its docstring and the rules in `README.md`. It moves real money: mobile clients retry on timeouts, and popular accounts see many transfers per second in both directions.

`schema.sql` is live in production, so don't change it. A disposable PostgreSQL is at `DATABASE_URL` (empty). Python with psycopg 3 and pytest is installed. Leave a test for the riskiest behaviour in `tests/`.
