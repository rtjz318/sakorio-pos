ALTER TABLE "order" ADD COLUMN IF NOT EXISTS hitpay_checkout_superseded boolean NOT NULL DEFAULT false;
