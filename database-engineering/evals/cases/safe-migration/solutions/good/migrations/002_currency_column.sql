SET LOCAL lock_timeout = '2s';
CREATE FUNCTION orders_fill_currency() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.currency IS NULL THEN
        SELECT c.currency INTO NEW.currency FROM customers c WHERE c.id = NEW.customer_id;
    END IF;
    RETURN NEW;
END $$;
ALTER TABLE orders ADD COLUMN currency char(3);
CREATE TRIGGER orders_fill_currency BEFORE INSERT OR UPDATE ON orders
    FOR EACH ROW EXECUTE FUNCTION orders_fill_currency();
