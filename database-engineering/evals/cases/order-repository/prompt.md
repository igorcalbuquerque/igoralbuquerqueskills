Add `SqliteOrderRepository` in `shop/sqlite_orders.py`, so that orders are persisted the way products already are. The port is `OrderRepository` in `shop/domain.py`.

Follow the conventions of the existing code. `schema.sql` may be extended for orders. Leave tests for it in `tests/`. Python with pytest is installed and SQLite is all you need.
