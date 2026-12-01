BEGIN;

CREATE TABLE IF NOT EXISTS public.telegram_report_context (
    bot_id bigint NOT NULL,
    telegram_id bigint NOT NULL,
    user_id integer NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    linked_at timestamptz NOT NULL,
    update_id bigint NOT NULL,
    period date NOT NULL,
    filter_mode text CHECK (filter_mode IN ('c', 'x')),
    category_id bigint,
    pending_only boolean NOT NULL DEFAULT FALSE,
    expires_at timestamptz NOT NULL,
    PRIMARY KEY (bot_id, telegram_id),
    CHECK ((filter_mode IS NULL) = (category_id IS NULL))
);

ALTER TABLE public.telegram_report_context ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.telegram_report_context FROM PUBLIC, anon, authenticated;

COMMIT;
