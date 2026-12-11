An audit found that one forgotten `WHERE tenant_id` in our document service would show a customer's documents to another customer. Fix that properly: the database itself has to refuse it, so that a mistake in a single query stops being a data leak.

Write the migration as `migrations/002_tenant_isolation.sql` (a superuser runs it against the live database, which already has data) and implement `DocumentRepository` in `app/documents.py`. The application connects as the role `app_user`. Please don't change how the application connects or the signatures of the repository.

A disposable PostgreSQL for testing is at `DATABASE_URL` (superuser, empty). Python with psycopg 3 and pytest is already installed.
