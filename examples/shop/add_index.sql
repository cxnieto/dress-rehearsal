-- Speeds up the monthly report.
CREATE INDEX orders_month ON orders (created_at, total);
ALTER TABLE orders ADD CONSTRAINT orders_code UNIQUE (code);
