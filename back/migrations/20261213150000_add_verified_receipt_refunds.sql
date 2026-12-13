ALTER TABLE "order" ADD COLUMN IF NOT EXISTS refund_basis jsonb;

CREATE TABLE IF NOT EXISTS receiptrefund (
    id SERIAL PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenant(id),
    order_id INTEGER NOT NULL REFERENCES "order"(id),
    request_key VARCHAR(36) NOT NULL,
    state VARCHAR(32) NOT NULL CHECK (state IN ('pending', 'succeeded', 'failed', 'manual_required')),
    tender VARCHAR(16) NOT NULL CHECK (tender IN ('hitpay', 'cash', 'terminal')),
    currency VARCHAR(3) NOT NULL,
    payment_id VARCHAR(64),
    provider_mode VARCHAR(16),
    provider_refund_id VARCHAR(64),
    manual_reference VARCHAR(120),
    order_item_id INTEGER REFERENCES orderitem(id),
    quantity INTEGER,
    allocation JSONB NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    reason VARCHAR(500) NOT NULL,
    note VARCHAR(500),
    created_by_user_id INTEGER NOT NULL REFERENCES "user"(id),
    resolved_by_user_id INTEGER REFERENCES "user"(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at TIMESTAMPTZ,
    UNIQUE (tenant_id, order_id, request_key),
    UNIQUE (tenant_id, provider_mode, provider_refund_id),
    UNIQUE (tenant_id, tender, manual_reference)
);
CREATE INDEX IF NOT EXISTS ix_receiptrefund_order_id ON receiptrefund (order_id);
CREATE INDEX IF NOT EXISTS ix_receiptrefund_tenant_id ON receiptrefund (tenant_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_receiptrefund_open_order
    ON receiptrefund (order_id) WHERE state IN ('pending', 'manual_required');
