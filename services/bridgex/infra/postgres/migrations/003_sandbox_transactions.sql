-- Adds transactions entered by hand into sandbox links. Run once, after 002.
BEGIN;

CREATE TABLE sandbox_transactions (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    app_id         UUID NOT NULL REFERENCES apps(id) ON DELETE CASCADE,
    institution_id TEXT NOT NULL,
    account_id     TEXT NOT NULL,
    amount         NUMERIC(14, 2) NOT NULL CHECK (amount <> 0),
    currency       TEXT NOT NULL,
    merchant_name  TEXT NOT NULL,
    date           DATE NOT NULL DEFAULT (NOW() AT TIME ZONE 'UTC')::date,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_sandbox_transactions_app ON sandbox_transactions(app_id);

COMMIT;
