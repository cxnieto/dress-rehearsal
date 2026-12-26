"""Schema changes on the example shop: what everyone should expect according to the PostgreSQL manual."""

BLOCKS, FINE, FAILS, LOSES = "blocks", "fine", "fails", "loses"

CHANGES = [
    ("add a nullable column", "ALTER TABLE orders ADD COLUMN note text", FINE),
    ("add a column with a constant default", "ALTER TABLE orders ADD COLUMN channel text NOT NULL DEFAULT 'web'", FINE),
    ("add a column with a random default", "ALTER TABLE orders ADD COLUMN token uuid NOT NULL DEFAULT gen_random_uuid()", BLOCKS),
    ("create an index", "CREATE INDEX orders_total ON orders (total, created_at, customer_id)", BLOCKS),
    ("create an index concurrently", "CREATE INDEX CONCURRENTLY orders_total ON orders (total, created_at, customer_id)", FINE),
    ("change integer to bigint", "ALTER TABLE orders ALTER COLUMN customer_id TYPE bigint", BLOCKS),
    ("widen a varchar", "ALTER TABLE customers ALTER COLUMN name TYPE varchar(200)", FINE),
    ("shorten numbers", "ALTER TABLE orders ALTER COLUMN total TYPE numeric(10, 0)", LOSES),
    ("rename a column", "ALTER TABLE orders RENAME COLUMN status TO state", FAILS),
    ("drop a column in use", "ALTER TABLE orders DROP COLUMN status", FAILS),
    ("drop a column nobody reads", "ALTER TABLE customers DROP COLUMN phone", LOSES),
    ("set not null", "ALTER TABLE orders ALTER COLUMN address SET NOT NULL", BLOCKS),
    ("not null over existing nulls", "ALTER TABLE customers ALTER COLUMN phone SET NOT NULL", FAILS),
    ("add a unique rule", "ALTER TABLE orders ADD CONSTRAINT orders_code UNIQUE (code)", BLOCKS),
    ("unique over duplicates", "ALTER TABLE orders ADD CONSTRAINT one_each UNIQUE (customer_id)", FAILS),
    ("add a foreign key", "ALTER TABLE orders ADD CONSTRAINT orders_customer FOREIGN KEY (customer_id) REFERENCES customers (id)", BLOCKS),
    ("delete old rows", "DELETE FROM orders WHERE id <= 5000", LOSES),
    (
        "column that needs a table rewrite, then an index",
        "ALTER TABLE orders ADD COLUMN day date GENERATED ALWAYS AS ((created_at AT TIME ZONE 'UTC')::date) STORED; CREATE INDEX orders_day ON orders (day)",
        BLOCKS,
    ),
    ("a new rule on new rows only", "ALTER TABLE orders ADD CONSTRAINT positive CHECK (total >= 0) NOT VALID", FINE),
    ("create a table", "CREATE TABLE coupon (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, code text UNIQUE)", FINE),
]
