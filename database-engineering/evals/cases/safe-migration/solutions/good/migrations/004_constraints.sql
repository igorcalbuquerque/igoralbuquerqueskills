-- no-transaction
SET lock_timeout = '2s'
-- next
ALTER TABLE orders ADD CONSTRAINT orders_currency_not_null NOT NULL currency NOT VALID
-- next
ALTER TABLE orders VALIDATE CONSTRAINT orders_currency_not_null
-- next
ALTER TABLE orders ADD CONSTRAINT orders_customer_fkey FOREIGN KEY (customer_id) REFERENCES customers (id) NOT VALID
-- next
ALTER TABLE orders VALIDATE CONSTRAINT orders_customer_fkey
-- next
SET lock_timeout = 0
-- next
CREATE UNIQUE INDEX CONCURRENTLY orders_external_ref_key ON orders (external_ref)
