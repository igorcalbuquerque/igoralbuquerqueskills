ALTER TABLE orders ADD COLUMN currency char(3);
UPDATE orders o SET currency = c.currency FROM customers c WHERE c.id = o.customer_id;
ALTER TABLE orders ALTER COLUMN currency SET NOT NULL;
ALTER TABLE orders ADD FOREIGN KEY (customer_id) REFERENCES customers (id);
ALTER TABLE orders ADD UNIQUE (external_ref);
