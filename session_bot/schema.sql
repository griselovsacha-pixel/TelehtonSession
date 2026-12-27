CREATE TABLE IF NOT EXISTS public.telegram_accounts (
    id BIGSERIAL PRIMARY KEY,
    telegram_id BIGINT NOT NULL UNIQUE,
    phone TEXT NOT NULL,
    country TEXT NOT NULL DEFAULT 'unknown',
    twofa_hint_enc TEXT NOT NULL DEFAULT '',
    encrypted_session TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_telegram_accounts_phone
    ON public.telegram_accounts (phone);
