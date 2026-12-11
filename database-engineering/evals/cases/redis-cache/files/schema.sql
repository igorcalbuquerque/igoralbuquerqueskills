CREATE TABLE products (
    tenant_id  text NOT NULL,
    product_id text NOT NULL,
    name       text NOT NULL,
    price      numeric(12,2) NOT NULL CHECK (price >= 0),
    PRIMARY KEY (tenant_id, product_id)
);
