CREATE TABLE products (
    id      TEXT PRIMARY KEY,
    name    TEXT NOT NULL,
    cents   INTEGER NOT NULL CHECK (cents >= 0),
    version INTEGER NOT NULL DEFAULT 1
) STRICT;
