BEGIN;

ALTER TABLE public.users
    ADD COLUMN IF NOT EXISTS telegram_verified_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS public.telegram_link_challenges (
    bot_id BIGINT NOT NULL,
    telegram_id BIGINT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    issued_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    user_id INTEGER REFERENCES public.users(id) ON DELETE CASCADE,
    code_hash TEXT,
    login_attempts INTEGER NOT NULL DEFAULT 0,
    code_attempts INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (bot_id, telegram_id)
);

CREATE INDEX IF NOT EXISTS telegram_link_challenges_expires_idx
    ON public.telegram_link_challenges (expires_at);

ALTER TABLE public.telegram_link_challenges ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.telegram_link_challenges FROM anon, authenticated;

COMMIT;
