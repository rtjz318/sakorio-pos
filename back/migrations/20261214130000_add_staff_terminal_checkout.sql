ALTER TABLE "order" ADD COLUMN IF NOT EXISTS staff_terminal_checkout boolean NOT NULL DEFAULT false;
