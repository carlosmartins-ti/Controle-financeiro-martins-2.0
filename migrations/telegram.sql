BEGIN;

ALTER TABLE users ADD COLUMN IF NOT EXISTS telegram_id BIGINT;
CREATE UNIQUE INDEX IF NOT EXISTS users_telegram_id_uq ON users (telegram_id);

CREATE TABLE IF NOT EXISTS telegram_drafts (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    telegram_id BIGINT NOT NULL,
    bot_id BIGINT NOT NULL,
    source_message_id BIGINT NOT NULL,
    expense JSONB,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'saved', 'cancelled')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (bot_id, telegram_id, source_message_id)
);

ALTER TABLE public.telegram_drafts ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.telegram_drafts FROM anon, authenticated;

COMMIT;
