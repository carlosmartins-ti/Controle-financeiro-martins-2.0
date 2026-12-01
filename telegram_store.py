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
            WHERE telegram_id = %s AND NOT COALESCE(is_superuser, FALSE) AND telegram_verified_at IS NOT NULL
            """,
            (telegram_id,),
        )
        row = cur.fetchone()
        return row["id"] if row else None


def current_link_version(user_id, telegram_id):
    with transaction() as cur:
        cur.execute(
            """
            SELECT (EXTRACT(EPOCH FROM telegram_verified_at) * 1000000)::bigint::text AS version
            FROM users
            WHERE id = %s AND telegram_id = %s AND telegram_verified_at IS NOT NULL
              AND NOT COALESCE(is_superuser, FALSE)
            """,
            (user_id, telegram_id),
        )
        row = cur.fetchone()
        return row["version"] if row else None


def sign_out(user_id, telegram_id, bot_id, version):
    with transaction() as cur:
        cur.execute(
            "SELECT 1 FROM telegram_link_challenges WHERE bot_id = %s AND telegram_id = %s FOR UPDATE",
            (bot_id, telegram_id),
        )
        cur.execute(
            """
            UPDATE users SET telegram_id = NULL, telegram_verified_at = NULL
            WHERE id = %s AND telegram_id = %s
              AND (EXTRACT(EPOCH FROM telegram_verified_at) * 1000000)::bigint = %s
              AND NOT COALESCE(is_superuser, FALSE)
            RETURNING id
            """,
            (user_id, telegram_id, version),
        )
        if not cur.fetchone():
            return False
        cur.execute(
            """
            UPDATE telegram_drafts SET status = 'cancelled', expense = NULL
            WHERE user_id = %s AND telegram_id = %s AND bot_id = %s AND status = 'pending'
            """,
            (user_id, telegram_id, bot_id),
        )
        cur.execute(
            "DELETE FROM telegram_link_challenges WHERE bot_id = %s AND telegram_id = %s",
            (bot_id, telegram_id),
        )
        return True


def linked_username(user_id, telegram_id):
    with transaction() as cur:
        cur.execute(
            """
            SELECT username FROM users
            WHERE id = %s AND telegram_id = %s AND telegram_verified_at IS NOT NULL
              AND NOT COALESCE(is_superuser, FALSE)
            """,
            (user_id, telegram_id),
        )
        row = cur.fetchone()
        return row["username"] if row else None


def create_linked_category(user_id, telegram_id, name, *, expected_username=None):
    with transaction() as cur:
        cur.execute(
            """
            SELECT username FROM users
            WHERE id = %s AND telegram_id = %s AND telegram_verified_at IS NOT NULL
              AND NOT COALESCE(is_superuser, FALSE)
            FOR UPDATE
            """,
            (user_id, telegram_id),
        )
        linked = cur.fetchone()
        if not linked or (expected_username is not None and linked["username"] != expected_username):
            return None, False

        cur.execute(
            """
            SELECT id, name FROM categories WHERE user_id = %s AND LOWER(name) = LOWER(%s)
            ORDER BY id LIMIT 1
            """,
            (user_id, name),
        )
        existing = cur.fetchone()
        if existing:
            return existing, False

        cur.execute(
            """
            INSERT INTO categories (user_id, name, created_at)
            VALUES (%s, %s, NOW())
            ON CONFLICT (user_id, name) DO NOTHING
            RETURNING id, name
            """,
            (user_id, name),
        )
        created = cur.fetchone()
        if created:
            return created, True

        cur.execute("SELECT id, name FROM categories WHERE user_id = %s AND name = %s", (user_id, name))
        return cur.fetchone(), False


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
            WHERE id = %s AND telegram_id = %s AND NOT COALESCE(is_superuser, FALSE) AND telegram_verified_at IS NOT NULL
            ON CONFLICT (bot_id, telegram_id, source_message_id) DO NOTHING
            """,
            (telegram_id, bot_id, message_id, Json(expense), user_id, telegram_id),
        )
    return find_draft(user_id, telegram_id, bot_id, message_id)


def get_pending_draft(user_id, telegram_id, bot_id, draft_id):
    with transaction() as cur:
        cur.execute(
            """
            SELECT id, expense FROM telegram_drafts
            WHERE id = %s AND user_id = %s AND telegram_id = %s AND bot_id = %s
              AND status = 'pending' AND created_at + %s > NOW()
            """,
            (draft_id, user_id, telegram_id, bot_id, DRAFT_LIFETIME),
        )
        return cur.fetchone()


def latest_draft(user_id, telegram_id, bot_id, message_id):
    with transaction() as cur:
        cur.execute(
            """
            SELECT id, expense FROM (
                SELECT id, expense, status, created_at
                FROM telegram_drafts
                WHERE user_id = %s AND telegram_id = %s AND bot_id = %s AND source_message_id < %s
                ORDER BY id DESC LIMIT 1
            ) AS latest
            WHERE status = 'pending' AND created_at + %s > NOW()
            """,
            (user_id, telegram_id, bot_id, message_id, DRAFT_LIFETIME),
        )
        return cur.fetchone()


def open_payment_for_edit(user_id, telegram_id, bot_id, update_id, payment_id, *, from_message=False):
    # IDs negativos distinguem callbacks das mensagens da conversa.
    message_id = update_id if from_message else -update_id
    draft = find_draft(user_id, telegram_id, bot_id, message_id)
    if draft:
        return draft
    with transaction() as cur:
        cur.execute(
            """
            SELECT p.id, p.description, p.amount, p.purchase_date, p.due_date, p.category_id,
                   p.installments, p.credit_group, c.name AS category, md5(to_jsonb(p)::text) AS version,
                   CASE WHEN p.credit_group IS NOT NULL THEN (
                       SELECT jsonb_object_agg(s.id::text, s.category_id)
                       FROM payments s
                       WHERE s.user_id = p.user_id AND s.credit_group = p.credit_group
                   ) END AS group_categories
            FROM payments p LEFT JOIN categories c ON c.id = p.category_id AND c.user_id = p.user_id
            WHERE p.id = %s AND p.user_id = %s
            """,
            (payment_id, user_id),
        )
        row = cur.fetchone()
    if not row:
        return None
    expense = {
        "payment_id": row["id"], "payment_version": row["version"],
        "description": row["description"], "amount": str(row["amount"]),
        "category_id": row["category_id"], "category": row["category"] or "Sem categoria",
        "purchase_date": row["purchase_date"].isoformat() if row["purchase_date"] else None,
        "due_date": row["due_date"].isoformat(), "installments": 1, "parcel_type": "total",
        "payment_installments": row["installments"], "edit_changed": False,
        "payment_credit_group": row["credit_group"], "payment_group_categories": row["group_categories"] or {},
    }
    return save_draft(user_id, telegram_id, bot_id, message_id, expense)


def replace_draft(user_id, telegram_id, bot_id, message_id, original_id, expense):
    """Cria uma nova prévia e invalida a anterior na mesma transação."""
    with transaction() as cur:
        cur.execute(
            """
            SELECT id FROM users
            WHERE id = %s AND telegram_id = %s AND NOT COALESCE(is_superuser, FALSE) AND telegram_verified_at IS NOT NULL
            FOR UPDATE
            """,
            (user_id, telegram_id),
        )
        if cur.fetchone() is None:
            return None
        cur.execute(
            """
            SELECT id, status, expense, created_at
            FROM telegram_drafts
            WHERE user_id = %s AND telegram_id = %s AND bot_id = %s AND source_message_id = %s
            """,
            (user_id, telegram_id, bot_id, message_id),
        )
        previous_result = cur.fetchone()
        if previous_result:
            return previous_result

        cur.execute(
            """
            SELECT id FROM telegram_drafts
            WHERE id = %s AND user_id = %s AND telegram_id = %s AND bot_id = %s
              AND status = 'pending' AND created_at + %s > NOW()
            FOR UPDATE
            """,
            (original_id, user_id, telegram_id, bot_id, DRAFT_LIFETIME),
        )
        if cur.fetchone() is None:
            return None
        cur.execute(
            """
            INSERT INTO telegram_drafts (user_id, telegram_id, bot_id, source_message_id, expense)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (bot_id, telegram_id, source_message_id) DO NOTHING
            RETURNING id, status, expense, created_at
            """,
            (user_id, telegram_id, bot_id, message_id, Json(expense)),
        )
        draft = cur.fetchone()
        if draft is None:
            return None
        cur.execute(
            "UPDATE telegram_drafts SET status = 'cancelled', expense = NULL WHERE id = %s",
            (original_id,),
        )
        return draft


def resolve_draft(user_id, telegram_id, bot_id, draft_id, *, confirm):
    with transaction() as cur:
        cur.execute(
            """
            SELECT id FROM users
            WHERE id = %s AND telegram_id = %s AND NOT COALESCE(is_superuser, FALSE) AND telegram_verified_at IS NOT NULL
            FOR SHARE
            """,
            (user_id, telegram_id),
        )
        if cur.fetchone() is None:
            return "expired", None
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
            return "expired", None
        if draft["status"] != "pending":
            return f'already_{draft["status"]}', None
        if draft["expired"]:
            return "expired", None

        status = "cancelled"
        receipt = None
        if confirm:
            expense = draft["expense"]
            category_id = expense["category_id"]
            category_name = "Sem categoria"
            if category_id is not None:
                cur.execute(
                    "SELECT name FROM categories WHERE user_id = %s AND id = %s FOR SHARE",
                    (user_id, category_id),
                )
                category = cur.fetchone()
                if category is None:
                    return "missing_category", None
                category_name = category["name"]

            if expense.get("payment_id"):
                if not expense.get("edit_changed"):
                    return "no_edit", None
                if "payment_group_categories" not in expense:
                    return "reopen_edit", None

                group_ids = []
                if expense.get("apply_group_category"):
                    cur.execute(
                        """
                        SELECT id, category_id FROM payments
                        WHERE user_id = %s AND credit_group = %s
                        ORDER BY id FOR UPDATE
                        """,
                        (user_id, expense["payment_credit_group"]),
                    )
                    group_rows = cur.fetchall()
                    current_categories = {str(row["id"]): row["category_id"] for row in group_rows}
                    if current_categories != expense["payment_group_categories"]:
                        return "stale_group", None
                    group_ids = [row["id"] for row in group_rows if row["id"] != expense["payment_id"]]
                cur.execute(
                    """
                    UPDATE payments AS p
                    SET description = %s, amount = %s, purchase_date = %s, due_date = %s,
                        category_id = %s, month = EXTRACT(MONTH FROM %s::date)::integer,
                        year = EXTRACT(YEAR FROM %s::date)::integer
                    WHERE id = %s AND user_id = %s AND md5(to_jsonb(p)::text) = %s
                    RETURNING p.id, p.description, p.due_date, p.amount, p.installments
                    """,
                    (
                        expense["description"], Decimal(expense["amount"]), expense["purchase_date"],
                        expense["due_date"], category_id, expense["due_date"], expense["due_date"],
                        expense["payment_id"], user_id, expense["payment_version"],
                    ),
                )
                updated = cur.fetchone()
                if updated is None:
                    return "stale_payment", None
                receipt = {**updated, "category": category_name}
                if group_ids:
                    cur.execute(
                        """
                        UPDATE payments SET category_id = %s
                        WHERE user_id = %s AND credit_group = %s AND id = ANY(%s)
                          AND category_id IS DISTINCT FROM %s
                        """,
                        (category_id, user_id, expense["payment_credit_group"], group_ids, category_id),
                    )
                    receipt["category_installments"] = len(group_ids) + 1
            else:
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
        return ("updated" if receipt else status), receipt
