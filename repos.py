from database import get_connection
from datetime import datetime
from decimal import Decimal

from psycopg2.extras import execute_values

# ================= DEFAULT CATEGORIES =================

DEFAULT_CATEGORIES = [
    "Aluguel",
    "Condomínio",
    "Água",
    "Luz",
    "Internet",
    "Plano celular",
    "Mercado",
    "Cartão de crédito",
    "Outros"
]


# ================= USERS (REMEMBER ME) =================

def get_user_by_token(token):
    conn = get_connection()
    cur = conn.cursor()

    cur.execute(
        "SELECT id, username FROM users WHERE remember_token = %s",
        (token,)
    )

    row = cur.fetchone()

    cur.close()
    conn.close()

    return row


def save_remember_token(user_id, token):
    conn = get_connection()
    cur = conn.cursor()

    cur.execute(
        "UPDATE users SET remember_token = %s WHERE id = %s",
        (token, user_id)
    )

    conn.commit()
    cur.close()
    conn.close()


def clear_remember_token(user_id):
    conn = get_connection()
    cur = conn.cursor()

    cur.execute(
        "UPDATE users SET remember_token = NULL WHERE id = %s",
        (user_id,)
    )

    conn.commit()
    cur.close()
    conn.close()


# ================= CATEGORIES =================

def seed_default_categories(user_id):
    """Insere todas as categorias padrão em uma única ida ao banco."""
    conn = get_connection()
    cur = conn.cursor()

    try:
        cur.execute(
            """
            INSERT INTO categories (user_id, name, created_at)
            SELECT %s, category_name, NOW()
            FROM unnest(%s::text[]) AS categories_to_add(category_name)
            ON CONFLICT (user_id, name) DO NOTHING
            """,
            (user_id, DEFAULT_CATEGORIES)
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def list_categories(user_id):
    conn = get_connection()
    cur = conn.cursor()

    cur.execute(
        "SELECT id, name FROM categories WHERE user_id = %s ORDER BY name",
        (user_id,)
    )

    rows = cur.fetchall()

    cur.close()
    conn.close()

    return rows


def create_category(user_id, name):
    conn = get_connection()
    cur = conn.cursor()

    cur.execute(
        "INSERT INTO categories (user_id, name, created_at) VALUES (%s, %s, %s)",
        (user_id, name, datetime.now())
    )

    conn.commit()
    cur.close()
    conn.close()


def delete_category(user_id, category_id):
    conn = get_connection()
    cur = conn.cursor()

    cur.execute(
        "DELETE FROM categories WHERE id = %s AND user_id = %s",
        (category_id, user_id)
    )

    conn.commit()
    cur.close()
    conn.close()


# ================= PAYMENTS =================

def add_payment(
    user_id,
    description,
    amount,
    purchase_date,
    due_date,
    month,
    year,
    category_id=None,
    is_credit=False,
    installments=1,
    parcel_type="total"
):
    """Cadastra uma compra e suas parcelas com um único INSERT em lote."""
    conn = get_connection()
    cur = conn.cursor()

    try:
        insert_payment_installments(
            cur, user_id, description, amount, purchase_date, due_date, category_id,
            is_credit, installments, parcel_type, int(datetime.now().timestamp()),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def payment_installment_amounts(amount, installments, is_credit, parcel_type, *, preserve_total=False):
    cent = Decimal("0.01")
    if is_credit and installments > 1 and parcel_type == "total":
        if preserve_total:
            cents, remainder = divmod(int(amount / cent), installments)
            return [(cents + (index < remainder)) * cent for index in range(installments)]
        amount /= installments
    return [amount.quantize(cent)] * installments


def insert_payment_installments(
    cur, user_id, description, amount, purchase_date, due_date, category_id,
    is_credit, installments, parcel_type, credit_group, *, preserve_total=False,
):
    """Insere as parcelas na transação do chamador."""
    amount = Decimal(str(amount))
    installments = max(1, int(installments))

    parcel_amounts = payment_installment_amounts(
        amount, installments, is_credit, parcel_type, preserve_total=preserve_total
    )

    base_due = datetime.fromisoformat(str(due_date)).date()
    purchase_dt = (
        datetime.fromisoformat(str(purchase_date)).date()
        if purchase_date else None
    )

    values = []

    for index, parcel_value in enumerate(parcel_amounts, start=1):
        parcel_due = _add_months_safe(base_due, index - 1)
        parcel_description = (
            f"{description} ({index}/{installments})"
            if installments > 1 else description
        )

        values.append(
            (
                user_id,
                parcel_description,
                category_id,
                parcel_value,
                purchase_dt,
                parcel_due,
                parcel_due.month,
                parcel_due.year,
                False,
                None,
                bool(is_credit),
                installments,
                index,
                credit_group,
            )
        )

    execute_values(
        cur,
        """
        INSERT INTO payments (
            user_id,
            description,
            category_id,
            amount,
            purchase_date,
            due_date,
            month,
            year,
            paid,
            paid_date,
            created_at,
            is_credit,
            installments,
            installment_index,
            credit_group
        ) VALUES %s
        """,
        values,
        template="(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW(),%s,%s,%s,%s)",
        page_size=100,
    )


def get_month_snapshot(user_id, month, year, include_categories=False):
    """
    Busca os dados necessários da página reutilizando a mesma conexão.
    Isso evita múltiplos handshakes SSL com o PostgreSQL remoto.
    """
    conn = get_connection()
    cur = conn.cursor()

    try:
        cur.execute(
            """
            SELECT
                p.id,
                p.description,
                p.amount,
                p.purchase_date,
                p.due_date,
                p.paid,
                p.paid_date,
                p.category_id,
                c.name AS category,
                p.is_credit,
                p.installments,
                p.installment_index,
                p.credit_group
            FROM payments p
            LEFT JOIN categories c
              ON c.id = p.category_id
             AND c.user_id = p.user_id
            WHERE p.user_id = %s
              AND p.month = %s
              AND p.year = %s
            ORDER BY p.due_date, p.id
            """,
            (user_id, month, year),
        )
        rows = cur.fetchall()

        cur.execute(
            """
            SELECT income, expense_goal
            FROM budgets
            WHERE user_id = %s AND month = %s AND year = %s
            """,
            (user_id, month, year),
        )
        budget_row = cur.fetchone()

        categories = []
        if include_categories:
            cur.execute(
                """
                SELECT id, name
                FROM categories
                WHERE user_id = %s
                ORDER BY name
                """,
                (user_id,),
            )
            categories = cur.fetchall()

        budget = {
            "income": float(budget_row["income"]) if budget_row else 0.0,
            "expense_goal": float(budget_row["expense_goal"]) if budget_row else 0.0,
        }

        return {
            "rows": rows,
            "budget": budget,
            "categories": categories,
        }
    finally:
        cur.close()
        conn.close()


def build_expenses_report(rows):
    """Agrupa as despesas já carregadas, sem executar uma consulta adicional."""
    grouped = {}

    for row in rows or []:
        name = row.get("category") or row.get("description") or "Sem categoria"
        amount = float(row.get("amount") or 0)
        item = grouped.setdefault(
            name,
            {"name": name, "total": 0.0, "paid_total": 0.0, "open_total": 0.0},
        )
        item["total"] += amount
        if bool(row.get("paid")):
            item["paid_total"] += amount
        else:
            item["open_total"] += amount

    return [grouped[key] for key in sorted(grouped, key=str.casefold)]

def list_payments(user_id, month, year):
    conn = get_connection()
    cur = conn.cursor()

    cur.execute(
        """
        SELECT
            p.id,
            p.description,
            p.amount,
            p.purchase_date,
            p.due_date,
            p.paid,
            p.paid_date,
            p.category_id,
            c.name AS category,
            p.is_credit,
            p.installments,
            p.installment_index,
            p.credit_group
        FROM payments p
        LEFT JOIN categories c ON c.id = p.category_id
        WHERE p.user_id = %s
        AND p.month = %s
        AND p.year = %s
        ORDER BY p.due_date
        """,
        (user_id, month, year)
    )

    rows = cur.fetchall()

    cur.close()
    conn.close()

    return rows


def search_payments_by_description(user_id, term, month=None, *, pending_only=False):
    """Busca por trecho do nome na conta, incluindo total e quantidade do filtro."""
    period_sql = "AND p.month = %s AND p.year = %s" if month else ""
    status_sql = "AND NOT COALESCE(p.paid, FALSE)" if pending_only else ""
    params = (user_id, term, month.month, month.year) if month else (user_id, term)
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT p.id, p.description, p.amount, p.due_date, p.paid, c.name AS category,
                       COUNT(*) OVER () AS match_count, SUM(p.amount) OVER () AS match_total
                FROM payments p
                LEFT JOIN categories c ON c.id = p.category_id AND c.user_id = p.user_id
                WHERE p.user_id = %s
                  AND strpos(translate(lower(p.description),
                        'áàâãäéèêëíìîïóòôõöúùûüçñ', 'aaaaaeeeeiiiiooooouuuucn'), %s) > 0
                  {period_sql}
                  {status_sql}
                ORDER BY p.due_date DESC, p.id DESC
                LIMIT 8
                """,
                params,
            )
            return cur.fetchall()
    finally:
        conn.close()


def mark_paid(user_id, payment_id, paid):
    conn = get_connection()
    cur = conn.cursor()

    cur.execute(
        "UPDATE payments SET paid = %s, paid_date = %s WHERE id = %s AND user_id = %s",
        (bool(paid), datetime.now() if paid else None, payment_id, user_id)
    )

    conn.commit()
    cur.close()
    conn.close()


def _get_period_payment_totals(conn, user_id, month, year):
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            COALESCE(SUM(p.amount), 0) AS total,
            COALESCE(SUM(CASE WHEN p.paid = TRUE THEN p.amount ELSE 0 END), 0) AS paid_total,
            COALESCE(SUM(CASE WHEN p.paid = FALSE THEN p.amount ELSE 0 END), 0) AS open_total,
            COALESCE(SUM(
                CASE
                    WHEN p.paid = FALSE
                     AND LOWER(COALESCE(c.name, '')) LIKE %s
                    THEN p.amount
                    ELSE 0
                END
            ), 0) AS credit_open_total,
            COALESCE((
                SELECT b.income
                FROM budgets b
                WHERE b.user_id = %s
                  AND b.month = %s
                  AND b.year = %s
                LIMIT 1
            ), 0) AS income
        FROM payments p
        LEFT JOIN categories c
          ON c.id = p.category_id
         AND c.user_id = p.user_id
        WHERE p.user_id = %s
          AND p.month = %s
          AND p.year = %s
        """,
        ('%cart%', user_id, month, year, user_id, month, year),
    )
    row = cur.fetchone() or {}
    cur.close()
    return row


def _get_credit_invoice_state(conn, user_id, month, year):
    """Retorna os totais da fatura e o estado de cada cartão do período."""
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            c.id,
            c.name,
            COALESCE(SUM(
                CASE WHEN p.paid = FALSE THEN p.amount ELSE 0 END
            ), 0) AS open_total,
            COALESCE(SUM(
                CASE WHEN p.paid = TRUE THEN p.amount ELSE 0 END
            ), 0) AS paid_total,
            COUNT(p.id) AS payment_count
        FROM categories c
        LEFT JOIN payments p
          ON p.category_id = c.id
         AND p.user_id = c.user_id
         AND p.month = %s
         AND p.year = %s
        WHERE c.user_id = %s
          AND LOWER(c.name) LIKE %s
        GROUP BY c.id, c.name
        HAVING COUNT(p.id) > 0
        ORDER BY LOWER(c.name)
        """,
        (month, year, user_id, '%cart%'),
    )
    rows = cur.fetchall() or []
    cur.close()

    options = []
    credit_open_total = Decimal('0')
    credit_paid_total = Decimal('0')

    for row in rows:
        open_total = row.get('open_total') or Decimal('0')
        paid_total = row.get('paid_total') or Decimal('0')
        credit_open_total += open_total
        credit_paid_total += paid_total
        options.append({
            'id': row.get('id'),
            'name': row.get('name'),
            'open_total': open_total,
            'paid_total': paid_total,
            'has_open': open_total > 0,
            'has_paid': paid_total > 0,
        })

    return {
        'credit_open_total': credit_open_total,
        'credit_paid_total': credit_paid_total,
        'invoice_options': options,
    }


def _get_category_payment_state(conn, user_id, month, year, category_id):
    if not category_id:
        return {
            "category_id": None,
            "category_name": None,
            "category_open_total": Decimal("0"),
            "category_paid_total": Decimal("0"),
            "is_card_category": False,
        }

    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            c.id AS category_id,
            c.name AS category_name,
            COALESCE(SUM(
                CASE WHEN p.paid = FALSE THEN p.amount ELSE 0 END
            ), 0) AS category_open_total,
            COALESCE(SUM(
                CASE WHEN p.paid = TRUE THEN p.amount ELSE 0 END
            ), 0) AS category_paid_total
        FROM categories c
        LEFT JOIN payments p
          ON p.category_id = c.id
         AND p.user_id = c.user_id
         AND p.month = %s
         AND p.year = %s
        WHERE c.user_id = %s
          AND c.id = %s
        GROUP BY c.id, c.name
        """,
        (month, year, user_id, category_id),
    )
    row = cur.fetchone() or {}
    cur.close()

    category_name = row.get("category_name")
    return {
        "category_id": row.get("category_id") or category_id,
        "category_name": category_name,
        "category_open_total": row.get("category_open_total") or Decimal("0"),
        "category_paid_total": row.get("category_paid_total") or Decimal("0"),
        "is_card_category": bool(
            category_name and "cart" in str(category_name).lower()
        ),
    }


def mark_paid_with_summary(user_id, payment_id, paid, month, year):
    """Atualiza uma despesa e devolve os totais do mês na mesma conexão."""
    conn = get_connection()
    conn.autocommit = False
    cur = conn.cursor()

    try:
        cur.execute(
            """
            UPDATE payments
            SET paid = %s,
                paid_date = %s
            WHERE id = %s
              AND user_id = %s
            RETURNING id, category_id
            """,
            (bool(paid), datetime.now() if paid else None, payment_id, user_id),
        )
        updated = cur.fetchone()

        if not updated:
            raise ValueError("Despesa não encontrada.")

        totals = dict(_get_period_payment_totals(conn, user_id, month, year))
        totals.update(
            _get_category_payment_state(
                conn, user_id, month, year, updated.get("category_id")
            )
        )
        totals.update(_get_credit_invoice_state(conn, user_id, month, year))
        conn.commit()
        return totals
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def update_payment(
    user_id,
    payment_id,
    description,
    amount,
    purchase_date,
    due_date,
    category_id,
    month=None,
    year=None,
):
    """Edita uma despesa e, quando informado o período, devolve o resumo atualizado."""
    conn = get_connection()
    conn.autocommit = False
    cur = conn.cursor()

    try:
        purchase_dt = (
            datetime.fromisoformat(str(purchase_date)).date()
            if purchase_date else None
        )
        due_dt = (
            datetime.fromisoformat(str(due_date)).date()
            if due_date else None
        )

        cur.execute(
            """
            UPDATE payments
            SET description = %s,
                amount = %s,
                purchase_date = %s,
                due_date = %s,
                category_id = %s
            WHERE id = %s
              AND user_id = %s
            RETURNING id, description, amount, purchase_date, due_date,
                      category_id, paid
            """,
            (
                description,
                amount,
                purchase_dt,
                due_dt,
                category_id,
                payment_id,
                user_id,
            ),
        )
        payment = cur.fetchone()
        if not payment:
            raise ValueError("Despesa não encontrada.")

        cur.execute(
            """
            SELECT p.id, p.description, p.amount, p.purchase_date, p.due_date,
                   p.category_id, p.paid, c.name AS category
            FROM payments p
            LEFT JOIN categories c
              ON c.id = p.category_id
             AND c.user_id = p.user_id
            WHERE p.id = %s
              AND p.user_id = %s
            """,
            (payment_id, user_id),
        )
        payment = cur.fetchone() or payment

        result = {"payment": payment}
        if month is not None and year is not None:
            result.update(_get_period_payment_totals(conn, user_id, month, year))
            result.update(
                _get_category_payment_state(
                    conn, user_id, month, year, payment.get("category_id")
                )
            )
            result.update(_get_credit_invoice_state(conn, user_id, month, year))

        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def delete_payment(user_id, payment_id, month=None, year=None):
    """Exclui uma despesa e, quando informado o período, devolve o resumo atualizado."""
    conn = get_connection()
    conn.autocommit = False
    cur = conn.cursor()

    try:
        cur.execute(
            """
            DELETE FROM payments
            WHERE id = %s
              AND user_id = %s
            RETURNING id, category_id, paid
            """,
            (payment_id, user_id),
        )
        deleted = cur.fetchone()
        if not deleted:
            raise ValueError("Despesa não encontrada.")

        result = {
            "deleted_id": deleted.get("id"),
            "category_id": deleted.get("category_id"),
            "paid": bool(deleted.get("paid")),
        }
        if month is not None and year is not None:
            result.update(_get_period_payment_totals(conn, user_id, month, year))
            result.update(
                _get_category_payment_state(
                    conn, user_id, month, year, deleted.get("category_id")
                )
            )
            result.update(_get_credit_invoice_state(conn, user_id, month, year))

        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


# ================= BUDGET =================

def get_budget(user_id, month, year):

    conn = get_connection()
    cur = conn.cursor()

    cur.execute(
        "SELECT income, expense_goal FROM budgets WHERE user_id = %s AND month = %s AND year = %s",
        (user_id, month, year)
    )

    row = cur.fetchone()

    cur.close()
    conn.close()

    if not row:
        return {"income": 0.0, "expense_goal": 0.0}

    return {
        "income": float(row["income"]),
        "expense_goal": float(row["expense_goal"])
    }


def upsert_budget(user_id, month, year, income, expense_goal):

    conn = get_connection()
    cur = conn.cursor()

    cur.execute(
        """
        INSERT INTO budgets (user_id, month, year, income, expense_goal, created_at)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (user_id, month, year)
        DO UPDATE SET income = %s, expense_goal = %s
        """,
        (user_id, month, year, income, expense_goal, datetime.now(), income, expense_goal)
    )

    conn.commit()
    cur.close()
    conn.close()


# ================= FATURA DO CARTÃO =================

def _get_card_category_ids(conn, user_id):

    cur = conn.cursor()

    cur.execute(
        """
        SELECT id
        FROM categories
        WHERE user_id = %s
        AND LOWER(name) LIKE %s
        """,
        (user_id, '%cart%')
    )

    rows = cur.fetchall()

    cur.close()

    return [r["id"] for r in rows] if rows else []


def mark_credit_invoice_paid_with_summary(user_id, month, year, category_id=None):
    """Paga uma fatura específica (categoria de cartão) e retorna os totais."""
    conn = get_connection()
    conn.autocommit = False
    cur = conn.cursor()

    try:
        card_ids = _get_card_category_ids(conn, user_id)

        if not card_ids:
            raise ValueError("Nenhuma categoria de cartão foi encontrada.")

        selected_ids = card_ids
        selected_category_id = None
        category_name = "Todas as faturas"

        if category_id is not None:
            selected_category_id = int(category_id)
            if selected_category_id not in card_ids:
                raise ValueError("A fatura selecionada não é válida.")

            selected_ids = [selected_category_id]
            cur.execute(
                """
                SELECT name
                FROM categories
                WHERE id = %s
                  AND user_id = %s
                """,
                (selected_category_id, user_id),
            )
            category_row = cur.fetchone()
            if category_row:
                category_name = category_row.get("name") or category_name

        cur.execute(
            """
            UPDATE payments
            SET paid = TRUE,
                paid_date = CURRENT_DATE
            WHERE user_id = %s
              AND month = %s
              AND year = %s
              AND category_id = ANY(%s)
              AND paid = FALSE
            RETURNING id
            """,
            (user_id, month, year, selected_ids),
        )
        updated_ids = [row["id"] for row in (cur.fetchall() or [])]

        totals = dict(_get_period_payment_totals(conn, user_id, month, year))
        category_state = _get_category_payment_state(
            conn, user_id, month, year, selected_category_id
        )
        totals.update(category_state)
        totals.update(_get_credit_invoice_state(conn, user_id, month, year))
        totals.update({
            "updated_ids": updated_ids,
            "category_id": selected_category_id,
            "category_name": category_name,
            "is_card_category": True,
        })

        conn.commit()
        return totals
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def mark_credit_invoice_paid(user_id, month, year, category_id=None):
    return mark_credit_invoice_paid_with_summary(
        user_id, month, year, category_id=category_id
    )


def unmark_credit_invoice_paid_with_summary(user_id, month, year, category_id=None):
    """Desfaz todas as faturas pagas ou somente o cartão selecionado."""
    conn = get_connection()
    conn.autocommit = False
    cur = conn.cursor()

    try:
        card_ids = _get_card_category_ids(conn, user_id)

        if not card_ids:
            raise ValueError("Nenhuma categoria de cartão foi encontrada.")

        selected_ids = card_ids
        selected_category_id = None
        category_name = "Todas as faturas"

        if category_id is not None:
            selected_category_id = int(category_id)
            if selected_category_id not in card_ids:
                raise ValueError("A fatura selecionada não é válida.")

            selected_ids = [selected_category_id]
            cur.execute(
                """
                SELECT name
                FROM categories
                WHERE id = %s
                  AND user_id = %s
                """,
                (selected_category_id, user_id),
            )
            category_row = cur.fetchone()
            if category_row:
                category_name = category_row.get("name") or category_name

        cur.execute(
            """
            UPDATE payments
            SET paid = FALSE,
                paid_date = NULL
            WHERE user_id = %s
              AND month = %s
              AND year = %s
              AND category_id = ANY(%s)
              AND paid = TRUE
            RETURNING id
            """,
            (user_id, month, year, selected_ids),
        )
        updated_ids = [row["id"] for row in (cur.fetchall() or [])]

        totals = dict(_get_period_payment_totals(conn, user_id, month, year))
        totals.update(
            _get_category_payment_state(
                conn, user_id, month, year, selected_category_id
            )
        )
        totals.update(_get_credit_invoice_state(conn, user_id, month, year))
        totals.update({
            "updated_ids": updated_ids,
            "category_id": selected_category_id,
            "category_name": category_name,
            "is_card_category": True,
        })

        conn.commit()
        return totals
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def unmark_credit_invoice_paid(user_id, month, year, category_id=None):
    return unmark_credit_invoice_paid_with_summary(
        user_id, month, year, category_id=category_id
    )


# ================= EXCLUIR COMPRA PARCELADA =================

def delete_credit_group(user_id, credit_group, only_open=True):

    conn = get_connection()
    cur = conn.cursor()

    if only_open:

        cur.execute(
            """
            DELETE FROM payments
            WHERE user_id = %s
            AND credit_group = %s
            AND paid = FALSE
            """,
            (user_id, credit_group)
        )

    else:

        cur.execute(
            """
            DELETE FROM payments
            WHERE user_id = %s
            AND credit_group = %s
            """,
            (user_id, credit_group)
        )

    conn.commit()
    cur.close()
    conn.close()


# ================= EDITAR COMPRA PARCELADA =================

def _clean_installment_description(description):
    """
    Remove o final da descrição quando estiver assim:
    Nome da compra (1/3)
    Nome da compra (2/3)
    """
    import re

    return re.sub(r"\s*\(\d+\/\d+\)\s*$", "", str(description or "")).strip()


def _add_months_safe(dt, months_to_add):
    """
    Soma meses sem quebrar quando o mês não tem o mesmo dia.
    Exemplo:
    31/01 + 1 mês vira 28/02 ou 29/02.
    """
    import calendar

    month = dt.month - 1 + int(months_to_add)
    year = dt.year + month // 12
    month = month % 12 + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])

    return dt.replace(year=year, month=month, day=day)


def update_credit_group_installments(user_id, credit_group, new_installments):
    """
    Atualiza a quantidade de parcelas de uma compra parcelada.

    Funcionamento:
    - Se aumentar, cria novas parcelas nos meses seguintes.
    - Se diminuir, exclui somente parcelas futuras/em aberto.
    - Não deixa diminuir abaixo da última parcela já paga.
    - Atualiza o texto da descrição para (1/N), (2/N), etc.
    """

    new_installments = int(new_installments)

    if new_installments < 1:
        raise ValueError("Quantidade de parcelas inválida.")

    conn = get_connection()
    conn.autocommit = False
    cur = conn.cursor()

    try:
        cur.execute(
            """
            SELECT
                id,
                description,
                category_id,
                amount,
                purchase_date,
                due_date,
                month,
                year,
                paid,
                installments,
                installment_index,
                credit_group
            FROM payments
            WHERE user_id = %s
              AND credit_group = %s
            ORDER BY installment_index ASC, due_date ASC, id ASC
            """,
            (user_id, credit_group)
        )

        rows = cur.fetchall()

        if not rows:
            raise ValueError("Compra parcelada não encontrada.")

        rows = sorted(
            rows,
            key=lambda r: (
                int(r.get("installment_index") or 999999),
                str(r.get("due_date") or ""),
                int(r.get("id") or 0)
            )
        )

        paid_indexes = [
            int(r.get("installment_index") or 0)
            for r in rows
            if bool(r.get("paid"))
        ]

        max_paid_index = max(paid_indexes) if paid_indexes else 0

        if new_installments < max_paid_index:
            raise ValueError(
                f"Não é possível reduzir para {new_installments} parcelas, "
                f"pois já existe parcela paga até a {max_paid_index}ª."
            )

        first = rows[0]

        base_description = _clean_installment_description(first.get("description"))
        category_id = first.get("category_id")
        purchase_date = first.get("purchase_date")
        credit_group_value = first.get("credit_group")
        parcel_value = float(first.get("amount") or 0)

        base_due = first.get("due_date")

        if not base_due:
            raise ValueError("A compra parcelada não possui data de vencimento base.")

        if isinstance(base_due, str):
            base_due = datetime.fromisoformat(base_due).date()

        existing_by_index = {
            int(r.get("installment_index") or 0): r
            for r in rows
            if int(r.get("installment_index") or 0) > 0
        }

        # Atualiza as parcelas que devem existir
        for idx in range(1, new_installments + 1):
            new_due = _add_months_safe(base_due, idx - 1)

            if new_installments > 1:
                new_description = f"{base_description} ({idx}/{new_installments})"
            else:
                new_description = base_description

            if idx in existing_by_index:
                r = existing_by_index[idx]

                cur.execute(
                    """
                    UPDATE payments
                    SET description = %s,
                        due_date = %s,
                        month = %s,
                        year = %s,
                        installments = %s,
                        installment_index = %s,
                        is_credit = %s
                    WHERE id = %s
                      AND user_id = %s
                    """,
                    (
                        new_description,
                        new_due,
                        new_due.month,
                        new_due.year,
                        new_installments,
                        idx,
                        True if new_installments > 1 else False,
                        r.get("id"),
                        user_id
                    )
                )

            else:
                cur.execute(
                    """
                    INSERT INTO payments (
                        user_id,
                        description,
                        category_id,
                        amount,
                        purchase_date,
                        due_date,
                        month,
                        year,
                        paid,
                        paid_date,
                        created_at,
                        is_credit,
                        installments,
                        installment_index,
                        credit_group
                    )
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW(),%s,%s,%s,%s)
                    """,
                    (
                        user_id,
                        new_description,
                        category_id,
                        parcel_value,
                        purchase_date,
                        new_due,
                        new_due.month,
                        new_due.year,
                        False,
                        None,
                        True if new_installments > 1 else False,
                        new_installments,
                        idx,
                        credit_group_value
                    )
                )

        # Remove parcelas acima do novo limite, mas somente se estiverem em aberto
        cur.execute(
            """
            DELETE FROM payments
            WHERE user_id = %s
              AND credit_group = %s
              AND installment_index > %s
              AND paid = FALSE
            """,
            (user_id, credit_group, new_installments)
        )

        # Segurança: se existir parcela paga acima do novo limite, bloqueia
        cur.execute(
            """
            SELECT COUNT(*) AS total
            FROM payments
            WHERE user_id = %s
              AND credit_group = %s
              AND installment_index > %s
              AND paid = TRUE
            """,
            (user_id, credit_group, new_installments)
        )

        check = cur.fetchone()

        if check and int(check.get("total") or 0) > 0:
            raise ValueError(
                "Não foi possível reduzir: existem parcelas pagas acima do novo limite."
            )

        conn.commit()

    except Exception:
        conn.rollback()
        raise

    finally:
        cur.close()
        conn.close()


# ================= RELATÓRIO DE DESPESAS =================

def get_expenses_report(user_id, month, year):

    conn = get_connection()
    cur = conn.cursor()

    cur.execute(
        """
        SELECT
            COALESCE(c.name, p.description) AS name,
            SUM(p.amount) AS total,
            SUM(CASE WHEN p.paid = TRUE THEN p.amount ELSE 0 END) AS paid_total,
            SUM(CASE WHEN p.paid = FALSE THEN p.amount ELSE 0 END) AS open_total
        FROM payments p
        LEFT JOIN categories c ON c.id = p.category_id
        WHERE p.user_id = %s
        AND p.month = %s
        AND p.year = %s
        GROUP BY COALESCE(c.name, p.description)
        ORDER BY COALESCE(c.name, p.description)
        """,
        (user_id, month, year)
    )

    rows = cur.fetchall()

    cur.close()
    conn.close()

    return rows
