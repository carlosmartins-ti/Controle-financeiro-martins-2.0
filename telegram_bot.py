"""Webhook privado para despesas e consultas do Controle Financeiro."""

import hmac
import json
import logging
import os
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request as WebRequest
from starlette.concurrency import run_in_threadpool

import repos
import telegram_ai
import telegram_store


router = APIRouter()
logger = logging.getLogger(__name__)
LOCAL_ZONE = ZoneInfo("America/Sao_Paulo")
HELP = (
    "Oi! Pode falar comigo por aqui.\n\n"
    "Para ver seus números, diga “me dá um resumo” ou “resumo de dezembro”.\n"
    "Para lançar uma despesa, diga “gastei R$ 45,90 no mercado ontem”.\n"
    "Se for parcelada: “comprei um celular por R$ 1.200 em 6x, vence 10/12”.\n"
    "Eu mostro a prévia antes de você decidir se quer confirmar."
)
GREETING = r"(?:oi+|ola|opa|e ai|bom dia|boa tarde|boa noite)"
GREETING_ONLY = re.compile(fr"{GREETING}(?: (?:tudo bem|tudo bom|beleza|como vai))?")
MONTH_NAMES = telegram_ai.MONTH_NAMES
MONTH_REFERENCE = re.compile(
    r"(?:(?P<number>[0-9]{1,2}) */ *(?P<numeric_year>[0-9]{1,4})|"
    rf"(?P<name>{'|'.join(MONTH_NAMES)})(?: (?:de )?(?P<named_year>[0-9]{{2,4}}))?)"
)
MONTH_MENTION = re.compile(
    rf"(?<![\w/])(?:mes (?:anterior|passado|seguinte|que vem|atual)|proximo mes|"
    rf"{MONTH_REFERENCE.pattern})(?![\w/]| */)"
)
AI_RELATIVE_PERIODS = {"current": None, "previous": "mes anterior", "next": "proximo mes"}
SUMMARY_REQUEST = re.compile(
    fr"(?:{GREETING} )?(?:por favor )?"
    r"(?:(?:eu )?(?:preciso|quero|queria|gostaria)(?: de)? )?"
    r"(?:(?:me )?(?:da|de|manda|mande|mostra|mostre|traz|traga|"
    r"pode (?:me )?(?:mostrar|dar|mandar|dizer)|diz|diga|passa|passe|faz|faca|"
    r"ver|saber|consultar|conferir|ter|receber) )?"
    r"(?:(?:um|o|as|os|meu|minha|minhas|meus) )?"
    r"(?:resumo(?: (?:financeiro|dos gastos))?|(?:qual (?:e )?(?:(?:o )?meu |o )?)?saldo(?: planejado)?|gastos|despesas|"
    r"contas em aberto|contas a pagar|quanto (?:eu )?(?:gastei|ja paguei|paguei)|"
    r"quanto (?:me )?(?:sobra|sobrou)|quanto (?:ainda )?falta pagar|"
    r"o que (?:ainda )?falta pagar|o que tenho (?:para|pra|a) pagar|como estao (?:as|minhas) contas)"
    r"(?: (?P<period>anterior|(?:do |no )?mes(?: atual| anterior| passado| seguinte| que vem)?|"
    r"(?:do |no )?proximo mes|esse mes|este mes|neste mes|desse mes|deste mes|"
    rf"(?:(?:de|em|para|do mes de|no mes de|para o mes de) )?{MONTH_REFERENCE.pattern}))?"
    r"(?: por favor)?"
)
COPY_TIME_SUFFIX = re.compile(
    r"(?P<date>\b[0-9]{1,2}/(?:1[0-2]|0?[1-9])(?:/(?:19|20|21)[0-9]{2})?)"
    r"(?:(?:[01][0-9]|2[0-3]):[0-5][0-9])+$"
)
CARD_LEAD = r"cartao(?: de credito)?(?: do| da| de)? "
CARD_ALIASES = {"bb": ("bb", "b b", "banco do brasil"), "itau": ("itau", "banco itau")}
CARD_CORRECTION = re.compile(
    r"(?:(?:despesa|categoria)(?: do| no| para o)? |"
    r"(?:(?:muda|troca|corrige)(?: a categoria)?(?: para o| pro| para)? )|"
    r"essa despesa (?:e do|e no|foi no) )?(?P<card>cartao[ a-z0-9]*)"
)
CLARIFICATIONS = {
    "amount": "Qual foi o valor? Reenvie a descrição e o valor em uma única mensagem.",
    "date": "Qual foi a data? Reenvie a despesa com a data no formato DD/MM/AAAA.",
    "one_expense": "Envie uma despesa por mensagem para conferir cada lançamento.",
    "period": "Qual mês você quer consultar? Pode dizer “resumo de dezembro” ou “resumo de 12/2026”.",
    "scope": "Consigo consultar o total de um mês inteiro. Quer o resumo de qual mês?",
    "details": "Informe a descrição e o valor. Exemplo: “Gastei R$ 45,90 no mercado ontem”.",
}
DRAFT_RESULTS = {
    "saved": "Despesa registrada em aberto. Confira na tela Despesas.",
    "cancelled": "Lançamento cancelado.",
    "already_saved": "Essa despesa já foi registrada.",
    "already_cancelled": "Esse lançamento já foi cancelado.",
    "expired": "Essa prévia expirou. Envie a despesa novamente para gerar outra.",
    "missing_category": "A categoria foi removida. Envie a despesa novamente.",
}


class TelegramUnavailable(Exception):
    pass


def telegram_api(token, method, **payload):
    request = Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=5) as response:
            body = json.load(response)
    except HTTPError as error:
        logger.warning("Telegram API %s HTTP %s", method, error.code)
        try:
            description = json.load(error).get("description", "")
        except (TypeError, ValueError):
            description = ""
        if error.code == 400 and (
            (method == "editMessageText" and "message is not modified" in description)
            or (method == "answerCallbackQuery" and "query is too old" in description)
        ):
            return None
        raise TelegramUnavailable() from None
    except (URLError, TimeoutError, ValueError) as error:
        logger.warning("Telegram API %s falha de conexao: %s", method, type(getattr(error, "reason", error)).__name__)
        raise TelegramUnavailable() from None
    if not isinstance(body, dict) or not body.get("ok"):
        raise TelegramUnavailable()
    return body.get("result")


def brl(amount):
    digits = f"{amount:,.2f}".translate(str.maketrans(",.", ".,"))
    return f"R$ {digits}"


def summary_month(today, period=None):
    current = today.replace(day=1)
    if period is None:
        return current
    period = re.sub(r"^(?:do mes de|no mes de|para o mes de|do|no|de|em|para) ", "", period)
    if period in {"anterior", "mes anterior", "mes passado"}:
        return (current - timedelta(days=1)).replace(day=1)
    if period in {"proximo mes", "mes seguinte", "mes que vem"}:
        return (current + timedelta(days=32)).replace(day=1)

    if period in {"mes", "mes atual", "esse mes", "este mes", "neste mes", "desse mes", "deste mes"}:
        return current

    reference = MONTH_REFERENCE.fullmatch(period)
    if reference is None:
        raise ValueError(CLARIFICATIONS["period"])
    month_number = (
        int(reference["number"]) if reference["number"]
        else MONTH_NAMES.index(reference["name"]) + 1
    )
    if not 1 <= month_number <= 12:
        raise ValueError("Qual mês você quer consultar? Use um número de 1 a 12 ou o nome do mês.")

    year_text = reference["numeric_year"] or reference["named_year"]
    year = current.year
    if year_text:
        if len(year_text) not in {2, 4}:
            raise ValueError(
                f"O ano ficou incompleto. Se você quis dizer {month_number:02d}/{current.year}, "
                f"mande “resumo de {month_number:02d}/{current.year}”."
            )
        year = int(year_text)
        if len(year_text) == 2:
            year += 2000
    if not 1900 <= year <= 2199:
        raise ValueError("Qual é o ano? Digite os quatro dígitos, como em “resumo de 12/2026”.")
    return date(year, month_number, 1)


def summary(user_id, month):
    snapshot = repos.get_month_snapshot(user_id, month.month, month.year)
    zero = Decimal("0.00")
    total = sum((row["amount"] for row in snapshot["rows"]), zero)
    paid = sum((row["amount"] for row in snapshot["rows"] if row["paid"]), zero)
    income = Decimal(str(snapshot["budget"]["income"]))
    return (
        f"Resumo de {month:%m/%Y}\n"
        f"Renda planejada: {brl(income)}\n"
        f"Despesas: {brl(total)}\n"
        f"Pago: {brl(paid)}\n"
        f"Em aberto: {brl(total - paid)}\n"
        f"Saldo planejado: {brl(income - total)}"
    )


def category_words(value):
    return " ".join(re.findall(r"[a-z0-9]+", telegram_ai.normalize(value)))


def card_category(categories, message, *, exact=False):
    text = category_words(message)
    match = re.fullmatch if exact else re.search
    specific_cards = []
    generic_card = None
    for category in categories:
        name = category_words(category["name"])
        if name == "cartao de credito":
            generic_card = category
            continue
        bank = re.sub(rf"^{CARD_LEAD}", "", name)
        if bank == name or not bank:
            continue
        aliases = next((names for names in CARD_ALIASES.values() if bank in names), (bank,))
        bank_pattern = "|".join(re.escape(alias) for alias in aliases)
        found = match(rf"\b{CARD_LEAD}(?:{bank_pattern})\b", text)
        if found:
            specific_cards.append((found.start(), len(found[0]), category))
    if specific_cards:
        if len({start for start, _, _ in specific_cards}) > 1:
            return None
        longest = max(length for _, length, _ in specific_cards)
        matches = [category for _, length, category in specific_cards if length == longest]
        if len(matches) == 1:
            return matches[0]
        exact_names = [category for category in matches if match(rf"\b{re.escape(category_words(category['name']))}\b", text)]
        return exact_names[0] if len(exact_names) == 1 else None
    if generic_card and match(r"\bcartao de credito\b", text):
        return generic_card
    return None


def match_category(user_id, expense, message):
    user_categories = repos.list_categories(user_id)
    categories = {category_words(row["name"]): row for row in user_categories}
    row = (
        card_category(user_categories, message)
        or categories.get(category_words(expense["description"]))
        or categories.get(category_words(expense["category"]))
        or categories.get("outros")
    )
    expense["category_id"] = row["id"] if row else None
    expense["category"] = row["name"] if row else "Sem categoria"


def send_draft(token, chat_id, draft):
    if draft is None:
        return
    if draft["status"] != "pending":
        telegram_api(token, "sendMessage", chat_id=chat_id, text=DRAFT_RESULTS[f'already_{draft["status"]}'])
        return
    if draft["created_at"] + telegram_store.DRAFT_LIFETIME <= datetime.now(LOCAL_ZONE):
        telegram_api(token, "sendMessage", chat_id=chat_id, text=DRAFT_RESULTS["expired"])
        return

    expense = draft["expense"]
    count = expense["installments"]
    amounts = repos.payment_installment_amounts(
        Decimal(expense["amount"]), count, count > 1, expense["parcel_type"], preserve_total=True,
    )
    purchase = date.fromisoformat(expense["purchase_date"])
    due = date.fromisoformat(expense["due_date"])
    value = brl(sum(amounts))
    if count > 1:
        smallest, largest = min(amounts), max(amounts)
        detail = f"{count} × {brl(smallest)}"
        if smallest != largest:
            detail = f"{count} parcelas de {brl(smallest)} a {brl(largest)}"
        value = f"{value} ({detail})"
    telegram_api(
        token, "sendMessage", chat_id=chat_id,
        text=(
            f"Confirmar despesa?\n\n{expense['description']}\n"
            f"Valor total: {value}\nCategoria: {expense['category']}\n"
            f"Compra: {purchase:%d/%m/%Y}\n"
            f"{'Primeiro vencimento' if count > 1 else 'Vencimento'}: {due:%d/%m/%Y}"
        ),
        reply_markup={"inline_keyboard": [[
            {"text": "Confirmar", "callback_data": f"save:{draft['id']}"},
            {"text": "Cancelar", "callback_data": f"cancel:{draft['id']}"},
        ]]},
    )


def process_message(token, bot_id, telegram_id, message):
    def reply(text):
        telegram_api(token, "sendMessage", chat_id=telegram_id, text=text)

    def reply_summary(today, period=None):
        try:
            month = summary_month(today, period)
        except ValueError as error:
            reply(str(error))
            return
        reply(summary(user_id, month))

    content = message.get("text")
    if not isinstance(content, str) or not content.strip():
        return
    content = COPY_TIME_SUFFIX.sub(r"\g<date>", content.strip())
    lowered = telegram_ai.normalize(content)
    if lowered == "/id":
        reply(f"Seu ID do Telegram é {telegram_id}. Use-o para vincular a conta do app.")
        return

    plain = " ".join(re.sub(r"[,!?.]+", " ", lowered).split())
    greeting = GREETING_ONLY.fullmatch(plain)
    help_requested = plain in {"/start", "/ajuda", "ajuda", "me ajuda", "como funciona"}
    user_id = telegram_store.linked_user(telegram_id)
    if user_id is None:
        if greeting or help_requested:
            reply(f"Oi! Falta vincular sua conta do Controle Financeiro. Seu ID do Telegram é {telegram_id}.")
        return
    if help_requested:
        reply(HELP)
        return

    if greeting:
        first_name = (message.get("from", {}).get("first_name") or "").strip()
        salutation = f"Olá, {first_name}!" if first_name else "Olá!"
        reply(f"{salutation} Como posso te ajudar hoje?")
        return

    now = datetime.now(LOCAL_ZONE)
    request = SUMMARY_REQUEST.fullmatch(plain.removeprefix("/"))
    if request:
        reply_summary(now.date(), request["period"])
        return
    if lowered.startswith("/"):
        reply(HELP)
        return
    if len(content) > 300:
        reply("Envie uma despesa por vez em até 300 caracteres.")
        return

    message_id, timestamp = message.get("message_id"), message.get("date")
    if type(message_id) is not int or type(timestamp) is not int:
        return
    if not 0 <= now.timestamp() - timestamp <= 24 * 60 * 60:
        return
    draft = telegram_store.find_draft(user_id, telegram_id, bot_id, message_id)
    if draft is not None:
        send_draft(token, telegram_id, draft)
        return

    correction = CARD_CORRECTION.fullmatch(plain)
    if correction:
        category = card_category(repos.list_categories(user_id), correction["card"], exact=True)
        if category:
            status, draft = telegram_store.change_draft_category(
                user_id, telegram_id, bot_id, message_id, category,
            )
            if status == "updated":
                send_draft(token, telegram_id, draft)
            elif status == "multiple":
                reply("Há mais de uma prévia em aberto. Cancele a que não quer alterar e me diga a categoria de novo.")
            else:
                reply(f"Para lançar no {category['name']}, me diga o que você comprou e quanto foi.")
            return

    def preview_expense(expense):
        match_category(user_id, expense, content)
        draft = telegram_store.save_draft(user_id, telegram_id, bot_id, message_id, expense)
        send_draft(token, telegram_id, draft)

    today = datetime.fromtimestamp(timestamp, LOCAL_ZONE).date()
    try:
        expense = telegram_ai.quick_expense(content, today)
    except ValueError as error:
        reply(str(error))
        return
    if expense is not None:
        preview_expense(expense)
        return

    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        reply("A interpretação de despesas precisa da chave do Gemini. O resumo continua disponível.")
        return
    tokens, masked = telegram_ai.masked_tokens(content)
    model = os.getenv("GEMINI_MODEL", "").strip() or telegram_ai.DEFAULT_MODEL
    try:
        result = telegram_ai.ask_gemini(masked, key, model)
    except telegram_ai.GeminiUnavailable as error:
        logger.warning("Gemini indisponível%s", " por limite de requisições" if error.quota else "")
        reply(
            "O limite do Gemini foi atingido. Tente novamente mais tarde."
            if error.quota else "A interpretação do Gemini está indisponível. Tente reenviar a mensagem mais tarde."
        )
        return

    intent = result.get("intent")
    if intent == "summary":
        # O Gemini identifica o pedido, e o mês real é lido da mensagem local.
        periods = list(dict.fromkeys(match.group() for match in MONTH_MENTION.finditer(plain)))
        if len(periods) == 1:
            reply_summary(today, periods[0])
            return
        if not periods and result.get("period") in AI_RELATIVE_PERIODS:
            reply_summary(today, AI_RELATIVE_PERIODS[result["period"]])
            return
    if intent in {"clarify", "summary"}:
        reason = result.get("missing", "period" if intent == "summary" else "details")
        reply(CLARIFICATIONS.get(str(reason), CLARIFICATIONS["details"]))
        return
    if intent != "expense":
        reply(HELP)
        return
    try:
        expense = telegram_ai.expense_from_result(result, tokens, today)
    except (ValueError, TypeError, OverflowError):
        reply(
            "Revise o valor, as parcelas e as datas e reenvie a despesa. "
            "Exemplo: “Celular por R$ 1.200 em 6x, vence 10/12/2026”."
        )
        return
    preview_expense(expense)


def process_update(token, update):
    callback = update.get("callback_query")
    message = callback.get("message", {}) if callback else update.get("message", {})
    sender = callback.get("from", {}) if callback else message.get("from", {})
    chat = message.get("chat", {})
    telegram_id = sender.get("id")
    if (
        chat.get("type") != "private"
        or type(telegram_id) is not int
        or telegram_id != chat.get("id")
        or sender.get("is_bot")
    ):
        return

    bot_id = int(token.partition(":")[0])
    if not callback:
        process_message(token, bot_id, telegram_id, message)
        return

    match = re.fullmatch(r"(save|cancel):([0-9]{1,10})", callback.get("data") or "")
    user_id = telegram_store.linked_user(telegram_id)
    if not match or user_id is None:
        telegram_api(token, "answerCallbackQuery", callback_query_id=callback["id"])
        return

    action, raw_draft_id = match.groups()
    result = telegram_store.resolve_draft(
        user_id, telegram_id, bot_id, int(raw_draft_id), confirm=action == "save",
    )
    telegram_api(token, "answerCallbackQuery", callback_query_id=callback["id"])
    if result == "already_saved":
        result = "saved"
    elif result == "already_cancelled":
        result = "cancelled"
    telegram_api(
        token, "editMessageText", chat_id=telegram_id, message_id=message["message_id"],
        text=DRAFT_RESULTS[result], reply_markup={"inline_keyboard": []},
    )


@router.post("/telegram/webhook", include_in_schema=False)
async def telegram_webhook(request: WebRequest):
    secret = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if (
        not re.fullmatch(r"[0-9]{1,16}:[A-Za-z0-9_-]+", token)
        or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", secret)
    ):
        raise HTTPException(status_code=404)
    provided = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not hmac.compare_digest(provided.encode(), secret.encode()):
        raise HTTPException(status_code=403)
    try:
        update = await request.json()
    except ValueError:
        raise HTTPException(status_code=400) from None
    if not isinstance(update, dict):
        raise HTTPException(status_code=400)
    try:
        await run_in_threadpool(process_update, token, update)
    except Exception as error:
        # O tipo ajuda a diagnosticar sem registrar mensagens, credenciais ou dados financeiros.
        logger.error("Falha no webhook do Telegram (%s)", type(error).__name__)
        raise HTTPException(status_code=503) from None
    return {"ok": True}
