"""Vincula o app à conversa privada após validar as duas pontas."""

import hashlib
import hmac
import os
import re
import secrets
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Form, Request
from fastapi.templating import Jinja2Templates
from psycopg2.errors import UniqueViolation

from auth import authenticate_full
from telegram_store import transaction


router = APIRouter()
templates = Jinja2Templates(directory="templates")
DEFAULT_APP_URL = "https://controle-financeiro-martins-2-0.vercel.app"
TOKEN_FORMAT = re.compile(r"[A-Za-z0-9_-]{32}")
CODE_FORMAT = re.compile(r"[0-9]{8}")


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def code_hash(challenge, code):
    key = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip().encode()
    return hmac.digest(key, f"{challenge}:{code}".encode(), "sha256").hex()


def app_base_url():
    base = os.getenv("TELEGRAM_APP_URL", DEFAULT_APP_URL).strip().rstrip("/")
    parts = urlsplit(base)
    if parts.scheme != "https" or not parts.hostname or parts.path or parts.query or parts.fragment:
        return DEFAULT_APP_URL
    return base


def issue_link(bot_id, telegram_id, *, renew=False):
    base = app_base_url()
    token = secrets.token_urlsafe(24)
    with transaction() as cur:
        cur.execute("DELETE FROM telegram_link_challenges WHERE expires_at < NOW() - INTERVAL '1 day'")
        cur.execute(
            """
            INSERT INTO telegram_link_challenges (bot_id, telegram_id, token_hash, issued_at, expires_at)
            VALUES (%s, %s, %s, NOW(), NOW() + INTERVAL '10 minutes')
            ON CONFLICT (bot_id, telegram_id) DO UPDATE
            SET token_hash = EXCLUDED.token_hash, issued_at = EXCLUDED.issued_at,
                expires_at = EXCLUDED.expires_at, user_id = NULL, code_hash = NULL,
                login_attempts = 0, code_attempts = 0
            WHERE telegram_link_challenges.expires_at <= NOW()
               OR (%s AND telegram_link_challenges.issued_at <= NOW() - INTERVAL '30 seconds')
            RETURNING telegram_id
            """,
            (bot_id, telegram_id, token_hash(token), renew),
        )
        if cur.fetchone() is None:
            return None
    return f"{base}/telegram/vincular?{urlencode({'chave': token})}"


def accept_code(bot_id, telegram_id, code):
    if not CODE_FORMAT.fullmatch(code):
        return False
    try:
        with transaction() as cur:
            cur.execute(
                """
                SELECT token_hash, user_id, code_hash FROM telegram_link_challenges
                WHERE bot_id = %s AND telegram_id = %s AND expires_at > NOW()
                  AND code_hash IS NOT NULL AND code_attempts < 5
                FOR UPDATE
                """,
                (bot_id, telegram_id),
            )
            challenge = cur.fetchone()
            if challenge is None:
                return False
            if not hmac.compare_digest(challenge["code_hash"], code_hash(challenge["token_hash"], code)):
                cur.execute(
                    """
                    UPDATE telegram_link_challenges SET code_attempts = code_attempts + 1
                    WHERE bot_id = %s AND telegram_id = %s
                    """,
                    (bot_id, telegram_id),
                )
                return False
            cur.execute(
                """
                UPDATE users AS u SET telegram_id = %s, telegram_verified_at = NOW()
                WHERE id = %s AND NOT COALESCE(is_superuser, FALSE)
                  AND (telegram_id IS NULL OR telegram_id = %s)
                  AND NOT EXISTS (SELECT 1 FROM users other WHERE other.telegram_id = %s AND other.id <> u.id)
                RETURNING id
                """,
                (telegram_id, challenge["user_id"], telegram_id, telegram_id),
            )
            if cur.fetchone() is None:
                return False
            cur.execute(
                "DELETE FROM telegram_link_challenges WHERE bot_id = %s AND telegram_id = %s",
                (bot_id, telegram_id),
            )
            return True
    except UniqueViolation:
        return False


def render(request, *, token="", error="", code=""):
    return templates.TemplateResponse(
        request, "telegram_link.html", {"token": token, "error": error, "code": code},
        headers={
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "DENY", "X-Robots-Tag": "noindex, nofollow",
        },
    )


def get_challenge(token, *, reserve_attempt=False):
    if not TOKEN_FORMAT.fullmatch(token):
        return None
    digest = token_hash(token)
    with transaction() as cur:
        if reserve_attempt:
            cur.execute(
                """
                UPDATE telegram_link_challenges SET login_attempts = login_attempts + 1
                WHERE token_hash = %s AND expires_at > NOW() AND user_id IS NULL AND login_attempts < 5
                RETURNING token_hash
                """,
                (digest,),
            )
        else:
            cur.execute(
                """
                SELECT token_hash FROM telegram_link_challenges
                WHERE token_hash = %s AND expires_at > NOW() AND user_id IS NULL AND login_attempts < 5
                """,
                (digest,),
            )
        return cur.fetchone()


@router.get("/telegram/vincular", include_in_schema=False)
def link_form(request: Request, chave: str = ""):
    if get_challenge(chave) is None:
        return render(request, error="Volte ao bot e envie “novo link” para tentar novamente.")
    return render(request, token=chave)


@router.post("/telegram/vincular", include_in_schema=False)
def verify_account(
    request: Request, chave: str = Form(""), username: str = Form(""), password: str = Form(""),
):
    challenge = get_challenge(chave, reserve_attempt=True)
    if challenge is None:
        return render(request, error="Volte ao bot e envie “novo link” para tentar novamente.")
    user = None
    if username.strip() and password and len(username) <= 128 and len(password.encode()) <= 72:
        user = authenticate_full(username, password)
    if not user or user["is_superuser"]:
        return render(request, token=chave, error="Não consegui validar a conta. Confira o usuário e a senha.")
    code = f"{secrets.randbelow(100000000):08d}"
    digest = challenge["token_hash"]
    with transaction() as cur:
        cur.execute(
            """
            UPDATE telegram_link_challenges SET user_id = %s, code_hash = %s
            WHERE token_hash = %s AND user_id IS NULL AND expires_at > NOW()
            RETURNING telegram_id
            """,
            (user["id"], code_hash(digest, code), digest),
        )
        if cur.fetchone() is None:
            return render(request, error="Volte ao bot e envie “novo link” para tentar novamente.")
    return render(request, code=code)
