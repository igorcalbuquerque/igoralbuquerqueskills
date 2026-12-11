# store reports

PostgreSQL 18. `orders` gets 400 inserts per second in production, so we accept at most 2 new indexes.

`reports/store_day.sql` is run through psycopg with `%(store_id)s` and `%(day)s` (a date, the business day in São Paulo). Keep the parameters and the columns.

Migrations are `migrations/NNN_name.sql`, starting at 002 (`schema.sql` is 001). Each file holds **one statement** and runs in autocommit mode, while the shop is open.
