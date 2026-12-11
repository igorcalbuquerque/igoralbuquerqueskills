# shop

Python 3 and SQLite through the standard library, no ORM. Several worker processes share the database file.

- `shop/domain.py`: entities, errors and ports. It does not import anything from storage.
- `shop/db.py`: `connect()` and the `UnitOfWork`. **Repositories never commit.** The use case owns the transaction.
- `shop/sqlite_products.py`: the product repository.
- `schema.sql`: applied to new databases.

Money is stored as integer cents and is a `Decimal` in the domain. Repositories raise domain errors, never `sqlite3` errors.
