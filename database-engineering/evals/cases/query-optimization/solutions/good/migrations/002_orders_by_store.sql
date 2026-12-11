CREATE INDEX CONCURRENTLY orders_store_created_idx ON orders (store_id, created_at DESC, id);
