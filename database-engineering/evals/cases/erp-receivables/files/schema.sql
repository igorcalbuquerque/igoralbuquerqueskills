CREATE TABLE customers (id int PRIMARY KEY, company_id int NOT NULL, name text NOT NULL);
CREATE TABLE invoices (
    id int PRIMARY KEY, company_id int NOT NULL, customer_id int NOT NULL REFERENCES customers (id),
    currency char(3) NOT NULL, issued_on date NOT NULL, due_date date NOT NULL, cancelled_on date
);
CREATE TABLE invoice_lines (
    invoice_id int NOT NULL REFERENCES invoices (id), line_no int NOT NULL,
    quantity numeric(12,3) NOT NULL, unit_price numeric(14,4) NOT NULL, tax_rate numeric(6,4) NOT NULL DEFAULT 0,
    PRIMARY KEY (invoice_id, line_no)
);
CREATE TABLE credit_notes (id int PRIMARY KEY, invoice_id int NOT NULL REFERENCES invoices (id), amount numeric(14,2) NOT NULL, issued_on date NOT NULL);
CREATE TABLE payments (id int PRIMARY KEY, company_id int NOT NULL, received_on date NOT NULL, bounced_on date);
CREATE TABLE payment_allocations (
    payment_id int NOT NULL REFERENCES payments (id), invoice_id int NOT NULL REFERENCES invoices (id),
    amount numeric(14,2) NOT NULL, PRIMARY KEY (payment_id, invoice_id)
);
CREATE TABLE fx_rates (currency char(3) NOT NULL, rate_date date NOT NULL, rate_to_brl numeric(14,6) NOT NULL, PRIMARY KEY (currency, rate_date));
