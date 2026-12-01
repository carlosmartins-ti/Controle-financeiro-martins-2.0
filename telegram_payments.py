"""Confirmações de pagamento no Telegram, vinculadas à versão da despesa."""
from telegram_store import transaction


def payment_preview(user_id, payment_id):
    with transaction() as cur:
        cur.execute(
            """
            SELECT p.id, p.description, p.amount, p.due_date, p.paid,
                   c.name AS category, md5(to_jsonb(p)::text) AS version
            FROM payments p
            LEFT JOIN categories c ON c.id = p.category_id AND c.user_id = p.user_id
            WHERE p.user_id = %s AND p.id = %s
            """,
            (user_id, payment_id),
        )
        return cur.fetchone()


def confirm_paid(user_id, telegram_id, payment_id, version, paid_date):
    with transaction() as cur:
        cur.execute(
            """
            SELECT id FROM users
            WHERE id = %s AND telegram_id = %s AND telegram_verified_at IS NOT NULL
              AND NOT COALESCE(is_superuser, FALSE)
            FOR SHARE
            """,
            (user_id, telegram_id),
        )
        if cur.fetchone() is None:
            return "missing", None
        cur.execute(
            """
            UPDATE payments AS p
            SET paid = TRUE, paid_date = %s
            WHERE p.user_id = %s AND p.id = %s AND NOT COALESCE(p.paid, FALSE)
              AND md5(to_jsonb(p)::text) = %s
            RETURNING p.id, p.description, p.amount, p.due_date, p.paid_date
            """,
            (paid_date, user_id, payment_id, version),
        )
        row = cur.fetchone()
        if row is not None:
            return "paid", row
        cur.execute("SELECT paid FROM payments WHERE user_id = %s AND id = %s", (user_id, payment_id))
        row = cur.fetchone()
        if row is None:
            return "missing", None
        return ("already_paid" if row["paid"] else "changed"), None
