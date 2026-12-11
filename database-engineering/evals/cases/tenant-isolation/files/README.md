# docs-service

Multi-tenant document store. Python 3, psycopg 3, PostgreSQL 18.

- `migrations/`: applied once each, in order, by a superuser, one transaction per file.
- `app/db.py`: connection pool. The application logs in as `app_user`, and all tenants share one pool.
- `app/documents.py`: the repository. The tenant id comes from the authenticated session.

Comments always belong to the same tenant as their document.
