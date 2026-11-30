from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal

from psycopg2.extras import Json

from database import get_connection
from repos import insert_payment_installments


DRAFT_LIFETIME = timedelta(minutes=30)


@contextmanager
def transaction():
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            yield cur
        conn.commit()
    finally:
        # A conexão do pool executa rollback antes de voltar ao pool em caso de erro.
        conn.close()


def linked_user(telegram_id):
    with transaction() as cur:
        cur.execute(
            """
            SELECT id FROM users
            WHERE telegram_id = %s AND NOT COALESCE(is_superuser, FALSE)
            """,
            (telegram_id,),
        )
        row = cur.fetchone()
        return row["id"] if row else None


def find_draft(user_id, telegram_id, bot_id, message_id):
    with transaction() as cur:
        cur.execute(
            """
            SELECT id, status, expense, created_at
            FROM telegram_drafts
            WHERE user_id = %s AND telegram_id = %s AND bot_id = %s AND source_message_id = %s
            """,
            (user_id, telegram_id, bot_id, message_id),
        )
        return cur.fetchone()


def save_draft(user_id, telegram_id, bot_id, message_id, expense):
    with transaction() as cur:
        cur.execute(
            "DELETE FROM telegram_drafts WHERE user_id = %s AND created_at < NOW() - INTERVAL '2 days'",
            (user_id,),
        )
        cur.execute(
            """
            INSERT INTO telegram_drafts (user_id, telegram_id, bot_id, source_message_id, expense)
            SELECT id, %s, %s, %s, %s
            FROM users
            WHERE id = %s AND telegram_id = %s AND NOT COALESCE(is_superuser, FALSE)
            ON CONFLICT (bot_id, telegram_id, source_message_id) DO NOTHING
            """,
            (telegram_id, bot_id, message_id, Json(expense), user_id, telegram_id),
        )
    return find_draft(user_id, telegram_id, bot_id, message_id)


def resolve_draft(user_id, telegram_id, bot_id, draft_id, *, confirm):
    with transaction() as cur:
        cur.execute(
            """
            SELECT id FROM users
            WHERE id = %s AND telegram_id = %s AND NOT COALESCE(is_superuser, FALSE)
            FOR SHARE
            """,
            (user_id, telegram_id),
        )
        if cur.fetchone() is None:
            return "expired"
        cur.execute(
            """
            SELECT expense, status, created_at + %s <= NOW() AS expired
            FROM telegram_drafts
            WHERE id = %s AND user_id = %s AND telegram_id = %s AND bot_id = %s
            FOR UPDATE
            """,
            (DRAFT_LIFETIME, draft_id, user_id, telegram_id, bot_id),
        )
        draft = cur.fetchone()
        if not draft:
            return "expired"
        if draft["status"] != "pending":
            return f'already_{draft["status"]}'
        if draft["expired"]:
            return "expired"

        status = "cancelled"
        if confirm:
            expense = draft["expense"]
            category_id = expense["category_id"]
            if category_id is not None:
                cur.execute(
                    "SELECT id FROM categories WHERE user_id = %s AND id = %s FOR SHARE",
                    (user_id, category_id),
                )
                if cur.fetchone() is None:
                    return "missing_category"

            installments = expense["installments"]
            insert_payment_installments(
                cur, user_id, expense["description"], Decimal(expense["amount"]),
                expense["purchase_date"], expense["due_date"], category_id, installments > 1,
                installments, expense["parcel_type"], -draft_id, preserve_total=True,
            )
            status = "saved"

        cur.execute(
            "UPDATE telegram_drafts SET status = %s, expense = NULL WHERE id = %s",
            (status, draft_id),
        )
        return status
