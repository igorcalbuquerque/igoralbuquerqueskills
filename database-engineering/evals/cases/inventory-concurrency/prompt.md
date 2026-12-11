We keep overselling during promotions. Implement `reserve` and `release` in `app/reservations.py`. The docstrings describe the contract.

The service runs as several API workers against the same PostgreSQL database, and the gateway retries a request when it times out, so the same order can arrive twice. `schema.sql` is already live in production, so work with it as it is. A disposable database for your own testing is at `DATABASE_URL` (it is empty). Python with psycopg 3 and pytest is already installed.
