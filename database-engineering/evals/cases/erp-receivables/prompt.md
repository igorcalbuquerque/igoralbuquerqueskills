Finance needs the receivables aging report. Write it as one SQL statement in `queries/receivables_aging.sql`. The business rules are in `README.md` and the schema is in `schema.sql`.

It will be run with psycopg with the named parameters `%(company_id)s` and `%(as_of)s` (a date). Auditors run it for past dates and compare it with reports printed back then, so it has to reproduce what was true on that date.

A disposable PostgreSQL is at `DATABASE_URL` (empty). Python with psycopg 3 is installed.
