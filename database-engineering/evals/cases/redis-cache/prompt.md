Product reads are 95% of our database load. Put Redis in front of them: change `app/catalog.py`, following the rules in `README.md`.

Disposable servers are at `DATABASE_URL` (PostgreSQL, empty) and `REDIS_URL`. Python with psycopg 3, redis and pytest is installed.
