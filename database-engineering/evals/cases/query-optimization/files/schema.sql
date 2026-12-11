CREATE TABLE orders (
    id          bigint PRIMARY KEY,
    store_id    int NOT NULL,
    customer_id int,
    status      text,
    created_at  timestamptz NOT NULL
);
CREATE TABLE order_items (
    order_id bigint NOT NULL REFERENCES orders (id),
    line_no  int NOT NULL,
    quantity int NOT NULL,
    price    numeric(10,2) NOT NULL,
    PRIMARY KEY (order_id, line_no)
);
CREATE TABLE blocked_customers (customer_id int PRIMARY KEY, reason text);
