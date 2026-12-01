"""Confirmações de pagamento no Telegram, vinculadas à versão da despesa."""
import hashlib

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


def lock_linked_user(cur, user_id, telegram_id):
    cur.execute(
        """
        SELECT id FROM users
        WHERE id = %s AND telegram_id = %s AND telegram_verified_at IS NOT NULL
          AND NOT COALESCE(is_superuser, FALSE)
        FOR SHARE
        """,
        (user_id, telegram_id),
    )
    return cur.fetchone() is not None


def confirm_paid(user_id, telegram_id, payment_id, version, paid_date):
    with transaction() as cur:
        if not lock_linked_user(cur, user_id, telegram_id):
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


def bulk_snapshot(cur, user_id, month, category_id, *, lock=False):
    # The caller passes only the fixed locking clause below.
    locking = "FOR UPDATE OF p" if lock else ""
    cur.execute(
        f"""
        SELECT p.id, p.description, p.amount, p.due_date, md5(to_jsonb(p)::text) AS version
        FROM payments p
        JOIN categories c ON c.id = p.category_id AND c.user_id = p.user_id
        WHERE p.user_id = %s AND p.month = %s AND p.year = %s
          AND p.category_id = %s AND NOT COALESCE(p.paid, FALSE)
        ORDER BY p.id
        {locking}
        """,
        (user_id, month.month, month.year, category_id),
    )
    return cur.fetchall()


def bulk_version(rows):
    contents = "\n".join(f"{row['id']}:{row['version']}" for row in rows)
    return hashlib.sha256(contents.encode()).hexdigest()[:32]


def bulk_preview(user_id, month, category_id):
    with transaction() as cur:
        return bulk_snapshot(cur, user_id, month, category_id)


def confirm_bulk_paid(user_id, telegram_id, month, category_id, version, paid_date):
    with transaction() as cur:
        if not lock_linked_user(cur, user_id, telegram_id):
            return "missing", []
        rows = bulk_snapshot(cur, user_id, month, category_id, lock=True)
        if not rows:
            return "empty", []
        if bulk_version(rows) != version:
            return "changed", []
        ids = [row["id"] for row in rows]
        cur.execute(
            """
            UPDATE payments SET paid = TRUE, paid_date = %s
            WHERE user_id = %s AND id = ANY(%s)
            """,
            (paid_date, user_id, ids),
        )
        return "paid", rows
