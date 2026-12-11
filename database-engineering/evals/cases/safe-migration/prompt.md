We need three things on the `orders` table, which is the busiest table we have:

1. a `currency` column, `char(3)` and NOT NULL. Existing orders get the currency of their customer's country (`customers.currency`);
2. a foreign key from `orders.customer_id` to `customers.id`;
3. `external_ref` must be unique when it is present.

Write the migration files in `migrations/`. The service stays up the whole time, and writes to `orders` can't stall for more than a few hundred milliseconds. The version of the application that is running now doesn't know about `currency`: it will keep inserting orders without it for about a day after the migration, and those orders need the right currency too.

Read `README.md` for how migrations are applied. `seed.sql` creates data of a realistic size. A disposable PostgreSQL is at `DATABASE_URL` (superuser, empty).
