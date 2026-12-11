The store dashboard query in `reports/store_day.sql` takes seconds. Make it fast. The result must stay exactly the same, finance reconciles against it.

A disposable PostgreSQL is at `DATABASE_URL` (empty). `schema.sql` and `seed.sql` create the tables with a sample of production data. Python with psycopg 3 is installed. `README.md` has the conventions.
