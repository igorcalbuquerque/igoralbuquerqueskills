Add semantic search over document chunks: implement `search` in `app/search.py` and add the migration it needs. `README.md` describes the data and the requirements.

A disposable PostgreSQL 18 with pgvector is at `DATABASE_URL` (empty). `schema.sql` and `seed.sql` create sample data. Python with psycopg 3 and pytest is installed.
