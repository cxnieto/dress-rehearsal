CREATE TABLE customers (id int PRIMARY KEY, name varchar(80) NOT NULL, phone text);
CREATE TABLE orders (
    id int PRIMARY KEY,
    code text NOT NULL,
    customer_id int NOT NULL,
    status text NOT NULL,
    total numeric(10, 2) NOT NULL,
    address text,
    created_at timestamptz NOT NULL
);
INSERT INTO customers SELECT n, 'Customer ' || n, CASE WHEN n % 3 = 0 THEN '6' || lpad(n::text, 7, '0') END FROM generate_series(1, 20000) n;
INSERT INTO orders
SELECT n, 'P-' || lpad(n::text, 9, '0'), 1 + n % 20000, (ARRAY['paid', 'sent', 'done'])[1 + n % 3], (n % 50000) / 100.0,
       'Street ' || n % 900 || ', house ' || n % 77, timestamptz '2026-01-01' + n * interval '20 seconds'
FROM generate_series(1, 1500000) n;
CREATE INDEX orders_customer ON orders (customer_id);
