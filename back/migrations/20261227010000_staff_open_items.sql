-- Open items carry their own name, price and tax snapshot, with no menu product.
ALTER TABLE orderitem ALTER COLUMN product_id DROP NOT NULL;
