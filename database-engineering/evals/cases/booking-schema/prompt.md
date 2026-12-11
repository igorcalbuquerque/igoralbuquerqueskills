Design the database for our meeting room booking service and write it in `schema.sql` (PostgreSQL 18, applied to an empty database). `README.md` has the rules.

Several services in different languages will write to this database, so the rules have to hold in the database itself, also when requests arrive at the same moment. The services only use the four functions listed in the README, so please implement those with exactly these signatures. The tables behind them are yours to design.

A disposable PostgreSQL is at `DATABASE_URL` (superuser, empty). Python with psycopg 3 is installed.
