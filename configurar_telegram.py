"""Registra o webhook após publicar o aplicativo e configurar as variáveis."""

import json
import re
from getpass import getpass
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


def register_webhook(base_url, token, secret):
    parsed = urlsplit(base_url)
    if (
        parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
        or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
    ):
        raise ValueError("Informe a URL HTTPS do aplicativo, sem caminho.")
    if not re.fullmatch(r"[0-9]{1,16}:[A-Za-z0-9_-]+", token):
        raise ValueError("Formato do token do Telegram inválido.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", secret):
        raise ValueError("O segredo deve ter de 32 a 256 caracteres: letras, números, _ ou -.")

    payload = {
        "url": f"{base_url.rstrip('/')}/telegram/webhook",
        "secret_token": secret,
        "allowed_updates": ["message", "callback_query"],
        "max_connections": 2,
    }
    request = Request(
        f"https://api.telegram.org/bot{token}/setWebhook",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=15) as response:
            result = json.load(response)
    except (URLError, TimeoutError, ValueError):
        raise RuntimeError("Falha ao registrar o webhook. Confira o token e a publicação HTTPS.") from None
    if not isinstance(result, dict) or not result.get("ok") or result.get("result") is not True:
        raise RuntimeError("O Telegram não confirmou o registro do webhook.")


if __name__ == "__main__":
    try:
        register_webhook(
            input("URL HTTPS do app na Vercel: ").strip(),
            getpass("Token do BotFather: ").strip(),
            getpass("Mesmo segredo do webhook salvo na Vercel: ").strip(),
        )
    except (ValueError, RuntimeError) as error:
        raise SystemExit(str(error)) from None
    print("Webhook registrado. Abra o bot em uma conversa privada e envie /id.")
