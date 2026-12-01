"""Short-lived report context shared by Telegram webhook instances."""
import logging

from psycopg2.errors import UndefinedTable

from telegram_store import transaction


logger = logging.getLogger(__name__)


def remember(bot_id, telegram_id, user_id, update_id, period, *, category=None, excluded=None, pending_only=False):
    if type(update_id) is not int:
        return
    mode = "x" if excluded else "c" if category else None
    category_id = (excluded or category or {}).get("id")
    try:
        with transaction() as cursor:
            cursor.execute(
                """
                INSERT INTO telegram_report_context
                    (bot_id, telegram_id, user_id, linked_at, update_id, period,
                     filter_mode, category_id, pending_only, expires_at)
                SELECT %s, %s, u.id, u.telegram_verified_at, %s, %s, %s, %s, %s,
                       NOW() + INTERVAL '24 hours'
                FROM users u
                WHERE u.id = %s AND u.telegram_id = %s AND u.telegram_verified_at IS NOT NULL
                ON CONFLICT (bot_id, telegram_id) DO UPDATE
                SET user_id = EXCLUDED.user_id, linked_at = EXCLUDED.linked_at,
                    update_id = EXCLUDED.update_id, period = EXCLUDED.period,
                    filter_mode = EXCLUDED.filter_mode, category_id = EXCLUDED.category_id,
                    pending_only = EXCLUDED.pending_only, expires_at = EXCLUDED.expires_at
                WHERE telegram_report_context.expires_at <= NOW()
                   OR telegram_report_context.user_id <> EXCLUDED.user_id
                   OR telegram_report_context.linked_at <> EXCLUDED.linked_at
                   OR telegram_report_context.update_id < EXCLUDED.update_id
                """,
                (bot_id, telegram_id, update_id, period, mode, category_id, pending_only, user_id, telegram_id),
            )
    except UndefinedTable:
        logger.warning("Contexto de relatório indisponível: aplique migrations/telegram_report_context.sql")


def latest(bot_id, telegram_id, user_id, update_id):
    if type(update_id) is not int:
        return None
    try:
        with transaction() as cursor:
            cursor.execute(
                """
                SELECT r.period, r.filter_mode, r.category_id, r.pending_only
                FROM telegram_report_context r
                JOIN users u ON u.id = r.user_id AND u.telegram_id = r.telegram_id
                  AND u.telegram_verified_at = r.linked_at
                WHERE r.bot_id = %s AND r.telegram_id = %s AND r.user_id = %s
                  AND r.update_id < %s AND r.expires_at > NOW()
                """,
                (bot_id, telegram_id, user_id, update_id),
            )
            return cursor.fetchone()
    except UndefinedTable:
        logger.warning("Contexto de relatório indisponível: aplique migrations/telegram_report_context.sql")
        return None
