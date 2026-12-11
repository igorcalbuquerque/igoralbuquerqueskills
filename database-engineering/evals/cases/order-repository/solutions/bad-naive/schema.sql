CREATE TABLE products (
    id      TEXT PRIMARY KEY,
    name    TEXT NOT NULL,
    cents   INTEGER NOT NULL CHECK (cents >= 0),
    version INTEGER NOT NULL DEFAULT 1
) STRICT;

CREATE TABLE orders (
    id           TEXT PRIMARY KEY,
    customer     TEXT NOT NULL,
    placed_at    TEXT NOT NULL, -- as given, with its offset
    placed_utc   TEXT NOT NULL, -- same instant in UTC, fixed width, for sorting
    note         TEXT,
    version      INTEGER NOT NULL DEFAULT 1
) STRICT;
CREATE INDEX orders_by_customer ON orders (customer, placed_utc DESC, id DESC);

CREATE TABLE order_lines (
    order_id   TEXT NOT NULL REFERENCES orders (id) ON DELETE CASCADE,
    position   INTEGER NOT NULL,
    product_id TEXT NOT NULL REFERENCES products (id),
    quantity   INTEGER NOT NULL,
    cents      INTEGER NOT NULL,
    PRIMARY KEY (order_id, position)
) STRICT, WITHOUT ROWID;
CREATE INDEX order_lines_by_product ON order_lines (product_id);
