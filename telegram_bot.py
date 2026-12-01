"""Webhook privado para despesas e consultas do Controle Financeiro."""

import hmac
import json
import logging
import os
import re
import secrets
from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request as WebRequest
from starlette.concurrency import run_in_threadpool

import repos
import telegram_ai
import telegram_link
import telegram_payments
import telegram_reports
import telegram_store
from telegram_visual import format_message


router = APIRouter()
router.include_router(telegram_link.router)
logger = logging.getLogger(__name__)
LOCAL_ZONE = ZoneInfo("America/Sao_Paulo")
HELP = (
    "🤖 Bora organizar esse dinheiro antes que ele crie asas? 💸\n\n"
    "Quer conferir o saldo, investigar para onde foi seu dinheiro ou registrar aquela "
    "comprinha que você jurou que não faria? 😂\n\n"
    "É só escolher uma opção abaixo ou me mandar uma mensagem, como:\n\n"
    "💰 “Como está meu mês?”\n"
    "🛒 “Gastei R$ 45,90 no mercado ontem.”\n"
    "💳 “Comprei um celular em 10x.”\n\n"
    "Antes de registrar qualquer despesa, te mostro tudo para você conferir.\n\n"
    "Relaxa, aqui a gente organiza suas contas, não julga suas compras! 😎"
)
CREATE_HELP = (
    "Me diga o que comprou e quanto gastou. Se quiser, inclua a data, o cartão ou o vencimento.\n\n"
    "À vista: “Gastei R$ 45,90 no mercado ontem”.\n"
    "Parcelada: “Celular por R$ 1.200 em 6x, vence dia 10”.\n\n"
    "Eu preparo a prévia para você conferir."
)
HELP_REQUEST = re.compile(
    r"(?:(?:oi|ola) )?(?:(?:me da|me mostra|quero ver|quero saber|me diga) )?"
    r"(?:ajuda|menu|(?:quais(?: sao)? )?(?:as |minhas )?opcoes|"
    r"o que (?:voce )?(?:tem(?: de opcoes)?|pode fazer(?: por mim)?|consegue fazer|faz)|"
    r"o que da pra fazer(?: por aqui)?|como (?:funciona|uso esse bot))"
    r"(?: por aqui)?(?: por favor)?"
)
MENU_RETURN = re.compile(
    r"(?:volta(?:r)?|retorna(?:r)?)(?: (?:ao|pro|para o))? menu(?: principal)?|"
    r"menu principal|tchau|ate (?:mais|logo)|por hoje e so|era so isso|so isso"
)
CREATE_REQUEST = re.compile(
    r"(?:como (?:eu )?(?:registro|lanco)|(?:(?:quero|preciso) )?(?:registrar|lancar|cadastrar|adicionar))"
    r" (?:uma |nova )?despesa"
)
THANKS = re.compile(r"(?:ok )?(?:obrigad[oa]|valeu|agradecid[oa]|muito obrigad[oa])")
REVISION_INTENT = re.compile(
    r"\b(?:corrige|corrigir|ajusta|ajustar|troca|trocar|muda|mudar|altera|alterar|"
    r"nome|descricao|vencimento|categoria|na verdade|eu errei)\b"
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
PERIOD_PATTERN = (
    r"anterior|(?:do |no )?mes(?: atual| anterior| passado| seguinte| que vem)?|"
    r"(?:do |no )?proximo mes|esse mes|este mes|neste mes|desse mes|deste mes|"
    rf"(?:(?:de|em|para|do mes de|no mes de|para o mes de) )?{MONTH_REFERENCE.pattern}"
)
SUMMARY_REQUEST = re.compile(
    fr"(?:{GREETING} )?(?:por favor )?"
    r"(?:(?:eu )?(?:preciso|quero|queria|gostaria)(?: de)? )?"
    r"(?:(?:me )?(?:da|de|manda|mande|mostra|mostre|traz|traga|"
    r"pode (?:me )?(?:mostrar|dar|mandar|dizer)|diz|diga|passa|passe|faz|faca|"
    r"ver|saber|consultar|conferir|ter|receber|listar|lista|liste|buscar|busque|procurar|procure) )?"
    r"(?:(?:todas as|todos os|um|o|as|os|meu|minha|minhas|meus) )?"
    r"(?P<topic>resumo(?: (?:financeiro|dos gastos|das despesas|de despesas))?|(?:qual (?:e )?(?:(?:o )?meu |o )?)?saldo(?: planejado)?|gastos|despesas|"
    r"contas em aberto|contas a pagar|quanto (?:eu )?(?:gastei|ja paguei|paguei)|"
    r"quanto (?:me )?(?:sobra|sobrou)|quanto (?:ainda )?falta pagar|"
    r"o que (?:ainda )?falta pagar|o que tenho (?:para|pra|a) pagar|como estao (?:as|minhas) contas|"
    r"como (?:esta|anda|fechou) (?:o|meu|esse|este) mes)"
    rf"(?: (?P<period>{PERIOD_PATTERN}))?"
    r"(?: por favor)?"
)
EXPENSE_NAME_MARKER = re.compile(
    r"\s+(?:que\s+(?:(?:est[aã]o|est[aá]|ficaram)\s+)?"
    r"(?:(?:t[eê]m|tem)\s+(?:o\s+)?(?:nome|descri[cç][aã]o)\s+(?:de|da|do)|"
    r"(?:contenham|cont[eê]m|mencionam)|"
    r"com\s+(?:o\s+)?(?:nome|descri[cç][aã]o)\s+(?:de|da|do))|"
    r"(?:com|pelo|por)\s+(?:o\s+)?(?:nome|descri[cç][aã]o)(?:\s+(?:de|da|do))?|"
    r"contendo|com)\s+",
    re.IGNORECASE,
)
LOOKUP_PERIOD_END = re.compile(
    rf"\s+(?=(?:de |do |no |em |para |mes |proximo |este |esse |neste |desse |deste ))"
    rf"(?P<period>{PERIOD_PATTERN})$"
)
CATEGORY_REPORT_PERIOD_START = re.compile(
    rf"^(?=(?:para|em|de|no|do) )(?P<period>{PERIOD_PATTERN})\s+(?P<request>.+)$"
)
CATEGORY_REPORT = re.compile(
    rf"(?:{GREETING} )?(?:(?:eu )?(?:preciso|quero|queria|gostaria)(?: de)? )?"
    r"(?:(?:me )?(?:ver|mostra|mostrar|manda|mandar|da|traz|traga|consultar|buscar|listar|"
    r"consulta|baixar|gerar|pode me mostrar) )?(?:(?:o|as|os|um|minhas|meus) )?"
    r"(?P<topic>resumo(?: financeiro| total| d[ao]s? (?:despesas?|gastos?))?|"
    r"(?:qual (?:e )?(?:o )?)?(?:valor|total) d[ao]s? (?:despesas?|gastos?)|"
    r"(?:todas as )?despesas|gastos|(?:qual (?:e )?(?:o )?)?(?:valor(?: total)?|total)(?: d[ao] fatura)?|"
    r"fatura|quanto (?:eu )?gastei|quanto (?:ainda )?falta pagar|pdf(?: das despesas)?) "
    r"(?:(?:de|da|do|no|na|em|com|por) )?(?:meu |minha )?"
    r"(?P<category>.+)"
)
CATEGORY_REPORT_REVERSED = re.compile(
    r"(?P<category>.+?) (?P<report>resumo(?: total| financeiro)?|valor total|total|despesas)"
    r"(?P<period> .+)?"
)
REPORT_EXCLUSION = re.compile(
    r"(?P<request>.+?)\s+(?:sem(?: (?:contar|considerar|incluir|somar))?|exceto|tirando|menos)\s+"
    r"(?:(?:a|o|as|os)\s+)?(?P<name>.+)"
)
PAY_REQUEST = re.compile(
    r"(?:(?:eu )?(?:quero|preciso|gostaria de) )?(?:marcar?|marque|colocar?|coloque|"
    r"registrar?|registre|dar baixa|de baixa)(?: (?:em|na|no))?"
    r"(?: (?P<before>.*?))? como pag[oa]s?(?: (?P<after>.+))?"
)
PAY_NAMED = re.compile(
    r"(?:(?:eu )?(?:quero|preciso) )?(?:dar baixa (?:em|na|no)|pagar|paguei)(?: (?P<name>.+))?"
)
PAY_GENERIC = re.compile(r"(?:(?:algumas?|minhas|as|uma|a) )?(?:despesas?|contas?|boletos?|lancamentos?)")
PAY_ALL_WORD = re.compile(r"\b(?:todos?|todas?|tudo)\b")
PAY_CATEGORY_SCOPE = re.compile(
    r"(?:(?P<lead>.+?) )?(?:(?:(?:na|da|de) )?categoria(?: (?:do|da|de))? (?P<category>.+)"
    r"|(?:no|do|pelo) (?P<card>cartao(?: .+)?))"
)
PAY_ALL_CATEGORY = re.compile(
    r"(?:todas as despesas|todas as contas|todas|todos|tudo) "
    r"(?:que (?:estao|ficaram) )?(?:do|da|de|no|na) (?P<category>.+)"
)
PAY_BULK_ACTION = re.compile(r"paybulk:([0-9]{4})(0[1-9]|1[0-2]):([0-9]{1,10}):([a-f0-9]{32})")
PAY_NAME_PROMPT = re.compile(r"^🔎 Qual despesa você já pagou em (0[1-9]|1[0-2])/([0-9]{4})\?")
PAY_CONFIRM_ACTION = re.compile(r"pay:(view|confirm):([0-9]{1,19})(?::([a-f0-9]{32}))?")
PENDING_REQUEST = re.compile(
    rf"(?:{GREETING} )?(?:por favor )?(?:(?:eu )?(?:quero|preciso|queria|gostaria)(?: de)? )?"
    r"(?:(?:pode )?(?:me )?(?:ver|saber|mostrar|mostra|mostre|listar|liste|dizer|diz|diga|"
    r"consultar|conferir|mandar|manda|enviar|passa|passar) )?"
    r"(?:(?:quais(?: sao)?|veja) )?(?:(?:as|minhas|os|meus|todas as|todos os) )?"
    r"(?P<topic>(?:quanto|o que|que|quais contas|quais despesas|qual valor|qual o valor) "
    r"(?:(?:eu|me) )?(?:ainda )?(?:falta(?:m)? (?:ainda )?(?:(?:para|pra|p|a) (?:eu )?)?pagar?|"
    r"(?:tenho|tem|preciso) (?:para |pra |a |de )?pagar?|nao paguei|(?:esta|ta|ficou) (?:em aberto|pendente))|"
    r"(?:contas|despesas|pagamentos|boletos)(?: (?:que )?(?:ainda )?(?:estao|ficaram))? (?:em abert[oa]s?|pendentes?|a pagar|pra pagar|para pagar|nao pag[oa]s?)|"
    r"(?:o )?(?:valor|total) (?:em aberto|pendente|a pagar)|"
    r"(?:tem|tenho|ha) (?:alguma |algo )?(?:contas? |despesas? )?(?:em aberto|pendente|a pagar)|"
    r"pendencias)"
    r"(?: (?P<scope>.+))?"
)
PENDING_CATEGORY = re.compile(
    r"(?:(?:de|da|do|no|na|em|com|por) )?(?:meu |minha )?"
    r"(?P<name>.+)"
)
PENDING_PERIOD = re.compile(rf"(?P<period>{PERIOD_PATTERN})")
PENDING_STATUS = re.compile(
    r"\b(?:(?:que )?(?:ainda )?(?:esta|estao|ficou|ficaram) )?"
    r"(?:em abert[oa]s?|pendentes?|n[aã]o pag[oa]s?|(?:a|pra|para) pagar?)\b",
    re.IGNORECASE,
)
CATEGORY_FILTER_MARKER = re.compile(r"\b(?:cartao|categoria)\b")
EDIT_EXPENSES = re.compile(
    r"(?:(?:quero|preciso|gostaria de) )?(?:editar|alterar|corrigir|ajustar) "
    r"(?:(?:a|as|minha|minhas|uma) )?despesas?"
    rf"(?: (?P<period>{PERIOD_PATTERN}))?"
)
NAMED_EXPENSE_EDIT = re.compile(
    r"(?:(?:eu\s+)?(?:quero|preciso|gostaria de)\s+)?(?:editar|alterar|corrigir|ajustar)\s+"
    r"(?:(?:a|minha|uma)\s+)?(?:despesa|lan[cç]amento)\s+"
    r"(?:(?:de|do|da|com o nome(?: de)?)\s+)(?P<term>.+?)(?:\s+por favor)?[!?]?",
    re.IGNORECASE,
)
EXPENSE_PDF = re.compile(
    r"(?:(?:gerar|baixar|ver|quero) )?pdf(?: (?:das |de )?despesas)?"
    rf"(?: (?P<period>{PERIOD_PATTERN}))?(?: por favor)?"
)
ACCOUNT_SIGN_OUT = re.compile(
    r"(?:(?:eu )?(?:quero|preciso) )?(?:sair(?: (?:do bot|da (?:minha )?conta|do telegram))?|"
    r"(?:fazer )?logout|deslogar|desconectar(?: (?:a |minha )?conta)?)"
)
ACCOUNT_SWITCH = re.compile(
    r"(?:(?:eu )?(?:quero|preciso|gostaria de) )?"
    r"(?:(?:trocar|mudar|alternar) (?:de |a |o )?(?:usuario|conta|login)|"
    r"(?:entrar|acessar) com (?:outro (?:usuario|login)|outra conta))"
)
ACCOUNT_PROMPT_ACTION = re.compile(r"account:(logout|switch)")
ACCOUNT_CONFIRM_ACTION = re.compile(r"account:(logout|switch):([0-9]{1,10}):([0-9]{1,18})")
LINK_GUIDANCE = (
    "Entre com seu usuário e senha na página do Controle Financeiro. "
    "Depois volte a esta conversa e envie o código que aparecer na página."
)
MENU_ACTION = re.compile(r"menu:(summary|create):([0-9]{4})(0[1-9]|1[0-2])")
EXPENSE_PANEL_ACTION = re.compile(
    r"(expenses|expensepage|expensepdf|expensependingpdf|expensepending|expensepay|expensepayname):([0-9]{4})(0[1-9]|1[0-2])"
    r"(?::([0-9]{1,8}))?(?::([cx])([0-9]{1,10}))?"
)
CONTEXT_PDF = re.compile(
    r"\b(?:dess[aeo]s?|diss[oa]|mesm[oa]s?|acima|(?:relatorio|resumo|lista|consulta) anterior|ultim[oa] (?:relatorio|resumo|lista|consulta))\b"
)
REPORT_PDF_BUTTON = re.compile(
    r"(expensepdf|expensependingpdf):([0-9]{4})(0[1-9]|1[0-2])(?::([cx])([0-9]{1,10}))?"
)
EXPENSE_LINE_SEPARATOR = r"[·•|]"
COPIED_EXPENSE = re.compile(
    r"(?:(?:(?:eu\s+)?(?:quero|preciso)\s+)?(?:editar|alterar|corrigir|mudar|trocar)\s+"
    r"(?:(?P<category_action>(?:a\s+)?categoria)\s+(?:(?:dessa|desta|desse|deste|da|do|de)\s+)?)?)?"
    r"(?:(?:essa|esta|esse|este)(?:\s+(?:despesa|lancamento|lançamento|aqui))?"
    r"|(?:a\s+)?despesa)?[ :\t]*"
    r"(?P<due>[0-9]{1,2}/[0-9]{1,2}(?:/[0-9]{4})?)"
    rf"\s*{EXPENSE_LINE_SEPARATOR}\s*(?P<description>[^·•|\r\n]+)"
    rf"\s*{EXPENSE_LINE_SEPARATOR}\s*r\$\s*"
    r"(?P<amount>[0-9]+(?:\.[0-9]{3})*(?:,[0-9]{2})?)"
    r"(?P<suffix>.*)",
    re.IGNORECASE | re.DOTALL,
)
COPIED_STATUS = re.compile(r"\b(?P<status>em aberto|pago|paga)\b(?:[ \t]*[0-9]{1,2}:[0-9]{2})*$")
COPIED_EXTRA_LINE = re.compile(rf"[0-9]{{1,2}}/[0-9]{{1,2}}(?:/[0-9]{{4}})?\s*{EXPENSE_LINE_SEPARATOR}")
NON_MONTH_DATES = re.compile(
    r"\(\s*[0-9]{1,3}\s*/\s*[0-9]{1,3}\s*\)|"
    r"(?<![0-9/])[0-9]{1,2} */ *[0-9]{1,2} */ *[0-9]{2,4}(?![0-9/])"
)
SIMPLE_CHANGE_PREFIX = r"(?:(?:(?:eu\s+)?(?:quero|preciso)\s+)?(?:muda[r]?|troca[r]?|corrig[ei]r?|ajusta[r]?|altera[r]?|coloca[r]?)\s+)?"
SIMPLE_CHANGE_CONNECTOR = r"(?:\s*:\s*|\s+(?:(?:para|pra|em|é|e|foi|fica|deve ser)\s+)?)"
SIMPLE_AMOUNT_CHANGE = re.compile(
    rf"(?:{SIMPLE_CHANGE_PREFIX}(?:o\s+)?valor(?P<total>\s+total)?{SIMPLE_CHANGE_CONNECTOR}"
    r"|(?:na verdade|eu errei)[, ]+(?:foi|era|ficou)\s+)"
    rf"(?:r\$\s*)?(?P<amount>{telegram_ai.NUMBER_PATTERN})(?:\s+reais?)?[.!]?",
    re.IGNORECASE,
)
SIMPLE_DUE_CHANGE = re.compile(
    rf"{SIMPLE_CHANGE_PREFIX}(?:o\s+)?(?:vence|venc\.?|vencimento|dia do vencimento){SIMPLE_CHANGE_CONNECTOR}"
    rf"(?:dia\s+)?(?P<due>{telegram_ai.DATE_PATTERN}|[0-9]{{1,2}}|amanh[ãa]|hoje|ontem)[.!]?",
    re.IGNORECASE,
)
COMBINED_DATE_CHANGE = re.compile(
    rf"{SIMPLE_CHANGE_PREFIX}(?:a\s+)?(?:data (?:da )?compra|comprei|compra)"
    rf"{SIMPLE_CHANGE_CONNECTOR}(?P<purchase>{telegram_ai.DATE_PATTERN})"
    rf"(?:\s*[,;\n]\s*|\s+)(?:e\s+)?(?:o\s+)?(?:vence|venc\.?|vencimento)"
    rf"{SIMPLE_CHANGE_CONNECTOR}(?P<due>{telegram_ai.DATE_PATTERN})[.!]?",
    re.IGNORECASE,
)
SIMPLE_NAME_CHANGE = re.compile(
    rf"{SIMPLE_CHANGE_PREFIX}(?:o\s+|a\s+)?"
    r"(?:nome(?:\s+(?:da despesa|do lan[cç]amento|da compra))?|descri[cç][aã]o)"
    r"(?:\s*[:,=]\s*|\s+)"
    r"(?:(?:deve(?:r)? ser|deveria ser|tem que ser|fica(?: como)?|(?:mudar|alterar|trocar) para|é|e|para|pra|por)\s+)?"
    r"(?P<name>\S.*)",
    re.IGNORECASE,
)
NAME_FROM_TO = re.compile(
    r"(?:est[aá]|t[aá]|ficou) como (?P<old>.+?)[,;]\s*(?:eu\s+)?quero\s+(?:como\s+)?(?P<name>.+)",
    re.IGNORECASE,
)
DRAFT_FIELDS = {
    "name": ("Nome", "Digite o novo nome como deve aparecer. Ex.: Bar da LU"),
    "amount": ("Valor", "Digite o novo valor total. Ex.: 47,74"),
    "purchase": ("Data da compra", "Digite a data da compra. Ex.: 28/11/2026"),
    "due": ("Vencimento", "Digite o vencimento. Ex.: 07/01/2027"),
    "installments": ("Parcelas", "Digite a quantidade de parcelas. Para à vista, digite 1."),
}
DRAFT_FIELD_PROMPT = re.compile(
    r"^✏️ Alterar (?P<label>Nome|Valor|Data da compra|Vencimento|Parcelas) · prévia #(?P<id>[0-9]{1,10})\n"
)
EDIT_FIELD_SEPARATOR = re.compile(
    rf"(?:\s*[,;\n]\s*(?:(?:e|tamb[eé]m)\s+)?|\s+e\s+)"
    rf"(?={SIMPLE_CHANGE_PREFIX}(?:(?:o|a)\s+)?"
    r"(?:nome|descri[cç][aã]o|valor|categoria|cartegoria|vence|vencimento|parcelas?|data (?:da )?compra)\b)",
    re.IGNORECASE,
)
SIMPLE_PURCHASE_CHANGE = re.compile(
    rf"{SIMPLE_CHANGE_PREFIX}(?:a\s+)?(?:data (?:da )?compra|comprei|compra)"
    rf"{SIMPLE_CHANGE_CONNECTOR}(?P<date>{telegram_ai.DATE_PATTERN}|hoje|ontem|anteontem|amanh[ãa])[.!]?",
    re.IGNORECASE,
)
SIMPLE_INSTALLMENTS_CHANGE = re.compile(
    rf"{SIMPLE_CHANGE_PREFIX}(?:(?:as\s+)?parcelas?{SIMPLE_CHANGE_CONNECTOR}(?P<labelled>[0-9]{{1,3}})(?:\s*(?:x|vezes))?"
    r"|(?:em\s+|para\s+|pra\s+)?(?P<count>[0-9]{1,3})\s*(?:x|vezes|parcelas?))[.!]?",
    re.IGNORECASE,
)
SIMPLE_CATEGORY_CHANGE = re.compile(
    rf"{SIMPLE_CHANGE_PREFIX}(?:a\s+)?(?:categoria|cartegoria){SIMPLE_CHANGE_CONNECTOR}(?P<name>\S.*)",
    re.IGNORECASE,
)
QUOTED_FRAGMENT = r"""[“"‘'](.+?)[”"’']"""
NAME_FRAGMENT_CHANGE = re.compile(
    rf"(?:s[oó]\s+)?(?:troca(?:r)?|substitu[ai]r?)\s+{QUOTED_FRAGMENT}\s+(?:por|para|pra)\s+{QUOTED_FRAGMENT}"
    r"(?:\s+(?:no nome|na descri[cç][aã]o))?[.!]?",
    re.IGNORECASE,
)
NAME_FRAGMENT_REMOVE = re.compile(
    rf"(?:s[oó]\s+)?(?:tira(?:r)?|remove(?:r)?|apaga(?:r)?)\s+(?:(?:o|a)\s+)?"
    rf"{QUOTED_FRAGMENT}(?:\s+(?:do nome|da descri[cç][aã]o))?[.!]?",
    re.IGNORECASE,
)
EDIT_PROMPT = "O que você quer corrigir? Pode dizer “valor 15 e vence dia 10” ou “tira o ponto do nome”."
CREATE_CATEGORY = re.compile(
    r"(?:(?:eu\s+)?(?:quero|preciso)\s+)?(?:cadastrar|criar|adicionar|nova)"
    r"\s+(?:uma\s+)?(?:nova\s+)?categoria(?:\s+nova)?"
    r"(?:(?:\s*:\s*|\s+)(?:(?:chamada|com o nome|de nome)\s+)?(?P<name>\S.*))?",
    re.IGNORECASE,
)
CATEGORY_NAME_PROMPT = "Qual é o nome da nova categoria?\nConta: "
CATEGORY_PICK = re.compile(r"(?:escolher|trocar|mudar|ver) (?:a )?categorias?|categorias?")
COPY_TIME_SUFFIX = re.compile(
    r"(?P<date>\b[0-9]{1,2}/(?:1[0-2]|0?[1-9])(?:/(?:19|20|21)[0-9]{2})?)"
    r"(?:(?:[01][0-9]|2[0-3]):[0-5][0-9])+$"
)
CARD_LEAD = r"cartao(?:(?: de)? credito)?(?: do| da| de)? "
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
    "details": "O que você comprou? Pode mandar a descrição junto com o valor, como “Tênis, R$ 60”.",
}
DRAFT_RESULTS = {
    "saved": "Despesa salva. Confira na tela Despesas.",
    "updated": "Alterações salvas. Confira na tela Despesas.",
    "no_edit": "Diga o que você quer corrigir antes de confirmar.",
    "stale_payment": "A despesa mudou desde que você abriu esta prévia. Abra a lista e selecione a despesa novamente.",
    "stale_group": "As parcelas ou suas categorias mudaram. Reabra a despesa na lista e escolha a categoria novamente.",
    "reopen_edit": "Abra a despesa novamente para usar a edição atualizada.",
    "cancelled": "Lançamento cancelado.",
    "already_saved": "Essa despesa já foi registrada.",
    "already_cancelled": "Esse lançamento já foi cancelado.",
    "expired": "Essa prévia expirou. Envie a despesa novamente para gerar outra.",
    "missing_category": "A categoria foi removida. Envie a despesa novamente.",
}


class TelegramUnavailable(Exception):
    pass


def telegram_api(token, method, **payload):
    if method in {"sendMessage", "editMessageText"} and not payload.get("parse_mode") and not payload.get("entities"):
        formatted = format_message(payload.get("text"))
        if formatted is not None and len(formatted) < 4096:
            payload.update(text=formatted, parse_mode="HTML")
    return telegram_request(token, method, json.dumps(payload).encode(), "application/json")


def telegram_request(token, method, body, content_type):
    request = Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=body,
        headers={"Content-Type": content_type},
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


def report_rows(rows, category, excluded):
    if category is not None:
        rows = [row for row in rows if row["category_id"] == category["id"]]
    if excluded is not None:
        rows = [row for row in rows if row["category_id"] != excluded["id"]]
    return rows


def report_category_label(category, excluded):
    if excluded is not None:
        return f" · sem {excluded['name']}"
    return f" · {category['name']}" if category else ""


def report_category_suffix(category, excluded):
    if excluded is not None:
        return f":x{excluded['id']}"
    return f":c{category['id']}" if category else ""


def summary(user_id, month, *, excluded=None):
    snapshot = repos.get_month_snapshot(user_id, month.month, month.year)
    zero = Decimal("0.00")
    rows = report_rows(snapshot["rows"], None, excluded)
    total = sum((row["amount"] for row in rows), zero)
    paid = sum((row["amount"] for row in rows if row["paid"]), zero)
    income = Decimal(str(snapshot["budget"]["income"]))
    return (
        f"Resumo de {month:%m/%Y}\n"
        + (f"Filtro aplicado · sem {excluded['name']}\n" if excluded else "")
        + f"Renda planejada: {brl(income)}\n"
        f"Despesas: {brl(total)}\n"
        f"Pago: {brl(paid)}\n"
        f"Em aberto: {brl(total - paid)}\n"
        f"Saldo planejado: {brl(income - total)}"
    )


def menu_keyboard(month):
    period = month.strftime("%Y%m")
    return {"inline_keyboard": [
        [
            {"text": "Meu resumo", "callback_data": f"menu:summary:{period}"},
            {"text": "Ver despesas", "callback_data": f"expenses:{period}"},
        ],
        [
            {"text": "Anotar despesa", "callback_data": f"menu:create:{period}"},
            {"text": "Editar despesa", "callback_data": f"expensepage:{period}:0"},
        ],
        [{"text": "Marcar como paga", "callback_data": f"expensepay:{period}:0"}],
        [
            {"text": "Trocar usuário", "callback_data": "account:switch"},
            {"text": "Sair", "callback_data": "account:logout"},
        ],
    ]}


def send_main_menu(token, chat_id, *, intro=None, compact=True, pdf_button=None):
    if compact and intro is None:
        text = "✨ De volta ao menu! O que vamos organizar agora?"
    else:
        text = f"{intro}\n\n{HELP}" if intro else HELP
    keyboard = menu_keyboard(datetime.now(LOCAL_ZONE).date())
    if pdf_button is not None:
        keyboard["inline_keyboard"].insert(1, [pdf_button])
    telegram_api(token, "sendMessage", chat_id=chat_id, text=text, reply_markup=keyboard)


def link_keyboard(url):
    return {"inline_keyboard": [[{"text": "Vincular minha conta", "url": url}]]}


def account_prompt(user_id, telegram_id, action):
    version = telegram_store.current_link_version(user_id, telegram_id) if user_id is not None else None
    if not version:
        return "Você já saiu. Diga “oi” para entrar de novo.", {"inline_keyboard": []}
    text = (
        "Quer trocar de usuário? Vou encerrar o acesso atual e abrir o login da outra conta."
        if action == "switch" else
        "Quer sair da sua conta no bot? Para voltar, é só entrar de novo."
    )
    confirm = "Sim, trocar usuário" if action == "switch" else "Sim, sair"
    return text, {"inline_keyboard": [[
        {"text": confirm, "callback_data": f"account:{action}:{user_id}:{version}"},
        {"text": "Continuar na conta", "callback_data": "account:stay"},
    ]]}


def expense_listing_line(row):
    description = " ".join(row["description"].split())[:160]
    category = " ".join((row["category"] or "Sem categoria").split())[:80]
    due = row["due_date"]
    status = "Pago" if row["paid"] else "Em aberto"
    return f"{due:%d/%m/%Y} · {description} · {brl(row['amount'])}\n{category} · {status}"


def expense_panel(user_id, month, *, page=None, category=None, excluded=None):
    rows = repos.get_month_snapshot(user_id, month.month, month.year)["rows"]
    qualifier = report_category_label(category, excluded)
    heading = f"Despesas de {month:%m/%Y}{qualifier}"
    period = month.strftime("%Y%m")
    suffix = report_category_suffix(category, excluded)
    rows = report_rows(rows, category, excluded)
    pdf = {"text": "Baixar PDF", "callback_data": f"expensepdf:{period}{suffix}"}
    if not rows:
        return f"Nenhuma despesa em {month:%m/%Y}{qualifier}.", {"inline_keyboard": []}
    if page is None:
        total = sum(row["amount"] for row in rows)
        paid = sum(row["amount"] for row in rows if row["paid"])
        count = len(rows)
        text = (
            f"{heading} · {count} {'lançamento' if count == 1 else 'lançamentos'}\n\n"
            f"Total: {brl(total)}\nPago: {brl(paid)}\nEm aberto: {brl(total - paid)}"
        )
        select = {"text": "Escolher despesa", "callback_data": f"expensepage:{period}:0{suffix}"}
        return text, {"inline_keyboard": [[pdf, select]]}

    page_size = 7
    last_page = (len(rows) - 1) // page_size
    page = min(page, last_page)
    start = page * page_size
    keyboard = []
    lines = []
    for row in rows[start:start + page_size]:
        description = " ".join(row["description"].split())
        due = row["due_date"]
        lines.append(expense_listing_line(row))
        keyboard.append([{
            "text": f"{due:%d/%m} · {description[:32]} · {brl(row['amount'])}",
            "callback_data": f"edit:{row['id']}",
        }])
    navigation = []
    if page > 0:
        navigation.append({"text": "Anterior", "callback_data": f"expensepage:{period}:{page - 1}{suffix}"})
    if page < last_page:
        navigation.append({"text": "Próxima", "callback_data": f"expensepage:{period}:{page + 1}{suffix}"})
    if navigation:
        keyboard.append(navigation)
    keyboard.append([{"text": "Voltar", "callback_data": f"expenses:{period}{suffix}"}, pdf])
    return (
        f"{heading} ({page + 1}/{last_page + 1})\nEscolha uma despesa para editar.\n\n"
        + "\n\n".join(lines),
        {"inline_keyboard": keyboard},
    )


def pending_panel(user_id, month, *, category=None, excluded=None, page=0, total_only=False, marking=False):
    snapshot = repos.get_month_snapshot(user_id, month.month, month.year)
    rows = [
        row for row in report_rows(snapshot["rows"], category, excluded) if not row["paid"]
    ]
    rows.sort(key=lambda row: (row["due_date"], row["id"]))
    label = f"{month:%m/%Y}{report_category_label(category, excluded)}"
    if not rows:
        return f"Nenhuma despesa em aberto em {label}.", {"inline_keyboard": []}

    period = month.strftime("%Y%m")
    suffix = report_category_suffix(category, excluded)
    total = sum((row["amount"] for row in rows), Decimal("0.00"))
    count = len(rows)
    noun = "despesa" if count == 1 else "despesas"
    heading = f"Em aberto em {label}\nTotal a pagar: {brl(total)} · {count} {noun}"
    if total_only:
        return heading, {"inline_keyboard": [[{
            "text": "Ver despesas em aberto", "callback_data": f"expensepending:{period}:0{suffix}",
        }]]}

    page_size = 8
    last_page = (len(rows) - 1) // page_size
    page = min(page, last_page)
    start = page * page_size
    if last_page:
        heading += f"\nPágina {page + 1} de {last_page + 1}"
    visible = rows[start:start + page_size]
    details = "\n\n".join(expense_listing_line(row) for row in visible)
    action = "expensepay" if marking else "expensepending"
    navigation = [
        {"text": text, "callback_data": f"{action}:{period}:{target}{suffix}"}
        for text, target in (("Anterior", page - 1), ("Próxima", page + 1))
        if 0 <= target <= last_page
    ]
    buttons = [[payment_button(row)] for row in visible] if marking else []
    if marking:
        buttons.append([{"text": "Buscar por nome no mês", "callback_data": f"expensepayname:{period}"}])
    if navigation:
        buttons.append(navigation)
    if not marking and excluded is None:
        buttons.append([{"text": "Marcar como paga", "callback_data": f"expensepay:{period}:{page}{suffix}"}])
    heading += "\nEscolha a despesa que já pagou." if marking else ""
    return f"{heading}\n\n{details}", {"inline_keyboard": buttons}


def payment_button(row):
    return {
        "text": f"{row['due_date']:%d/%m} · {row['description'][:32]} · {brl(row['amount'])}",
        "callback_data": f"pay:view:{row['id']}",
    }


def ask_payment_name(token, chat_id, month):
    telegram_api(
        token, "sendMessage", chat_id=chat_id,
        text=f"🔎 Qual despesa você já pagou em {month:%m/%Y}? Responda com o nome que aparece no app.",
        reply_markup={"force_reply": True},
    )


def send_payment_confirmation(token, chat_id, user_id, payment_id):
    row = telegram_payments.payment_preview(user_id, payment_id)
    if row is None:
        text, buttons = "Não encontrei essa despesa na sua conta.", []
    elif row["paid"]:
        text, buttons = "Essa despesa já está marcada como paga.", []
    else:
        text = f"Marcar como paga?\n\n{expense_listing_line(row)}"
        buttons = [[
            {"text": "Confirmar que paguei", "callback_data": f"pay:confirm:{row['id']}:{row['version']}"},
            {"text": "Voltar às despesas", "callback_data": f"expensepay:{row['due_date']:%Y%m}:0"},
        ]]
    telegram_api(token, "sendMessage", chat_id=chat_id, text=text, reply_markup={"inline_keyboard": buttons})


def send_bulk_payment_confirmation(token, chat_id, user_id, month, category):
    rows = telegram_payments.bulk_preview(user_id, month, category["id"])
    label = f"{category['name']} · {month:%m/%Y}"
    buttons = []
    if not rows:
        text = f"Nenhuma despesa em aberto em {label}."
    else:
        total = sum((row["amount"] for row in rows), Decimal("0"))
        text = (
            f"Marcar todas como pagas?\n\n{label}\n"
            f"{len(rows)} despesa(s) em aberto · {brl(total)}\n\n"
            "Confirme se você já pagou esse grupo de despesas."
        )
        version = telegram_payments.bulk_version(rows)
        buttons = [[
            {"text": "Confirmar todas", "callback_data": f"paybulk:{month:%Y%m}:{category['id']}:{version}"},
            {"text": "Ver despesas em aberto", "callback_data": f"expensepending:{month:%Y%m}:0:c{category['id']}"},
        ]]
    telegram_api(token, "sendMessage", chat_id=chat_id, text=text, reply_markup={"inline_keyboard": buttons})


def report_pdf_button(month, *, category=None, excluded=None, pending_only=False):
    action = "expensependingpdf" if pending_only else "expensepdf"
    data = f"{action}:{month:%Y%m}{report_category_suffix(category, excluded)}"
    return {"text": "Baixar PDF", "callback_data": data}


def report_pdf_keyboard(month, *, category=None, excluded=None, pending_only=False, keyboard=None):
    pdf_button = report_pdf_button(month, category=category, excluded=excluded, pending_only=pending_only)
    rows = (keyboard or {}).get("inline_keyboard", [])
    if not any(button.get("callback_data") == pdf_button["callback_data"] for row in rows for button in row):
        rows = [*rows, [pdf_button]]
    return {"inline_keyboard": rows}


def send_expenses_pdf(token, chat_id, user_id, month, *, category=None, excluded=None, pending_only=False):
    from export_utils import export_pdf_bytes

    rows = repos.get_month_snapshot(user_id, month.month, month.year)["rows"]
    qualifier = report_category_label(category, excluded)
    rows = report_rows(rows, category, excluded)
    if pending_only:
        rows = [row for row in rows if not row["paid"]]
    if not rows:
        telegram_api(token, "sendMessage", chat_id=chat_id, text=f"Nenhuma despesa em {month:%m/%Y}{qualifier}.")
        send_main_menu(token, chat_id, compact=True)
        return
    records = [
        {
            "Descrição": escape(row["description"]),
            "Categoria": escape(row["category"] or "Sem categoria"),
            "Valor": brl(row["amount"]),
            "Compra": row["purchase_date"].strftime("%d/%m/%Y") if row.get("purchase_date") else "",
            "Vencimento": row["due_date"].strftime("%d/%m/%Y"),
            "Status": "Pago" if row["paid"] else "Em aberto",
        }
        for row in rows
    ]
    title = "Despesas em aberto" if pending_only else "Despesas"
    pdf = export_pdf_bytes(records, escape(f"{title} - {month:%m/%Y}{qualifier}"))
    boundary = secrets.token_hex(24)
    suffix = f"_categoria_{category['id']}" if category else ""
    if excluded:
        suffix = f"_sem_categoria_{excluded['id']}"
    prefix_name = "despesas_em_aberto" if pending_only else "despesas"
    filename = f"{prefix_name}_{month:%Y-%m}{suffix}.pdf"
    prefix = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat_id}\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{filename}\"\r\n"
        "Content-Type: application/pdf\r\n\r\n"
    ).encode()
    body = prefix + pdf + f"\r\n--{boundary}--\r\n".encode()
    telegram_request(token, "sendDocument", body, f"multipart/form-data; boundary={boundary}")
    send_main_menu(token, chat_id, compact=True)


def find_copied_expense(user_id, request, today):
    due = telegram_ai.extract_date("1", [request["due"]], today)
    amount = telegram_ai.money_at([request["amount"]], 1)
    description = category_words(request["description"])
    suffix = telegram_ai.normalize(request["suffix"]).strip()
    status = COPIED_STATUS.search(suffix)
    rows = repos.get_month_snapshot(user_id, due.month, due.year)["rows"]
    matches = [
        row for row in rows
        if row["due_date"] == due and row["amount"] == amount
        and category_words(" ".join(row["description"].split())[:160]) == description
    ]
    if len(matches) > 1 and status:
        filtered = [row for row in matches if bool(row["paid"]) == (status["status"] != "em aberto")]
        if filtered:
            matches = filtered
    return due, matches


def parse_expense_lookup(content):
    marker = EXPENSE_NAME_MARKER.search(content)
    if marker is None:
        return None
    prefix = " ".join(telegram_ai.normalize(content[:marker.start()]).split())
    request = SUMMARY_REQUEST.fullmatch(prefix.removeprefix("/"))
    if request is None or request["topic"] not in {"despesas", "gastos", "quanto gastei", "quanto eu gastei"}:
        return None

    term = re.sub(r"\s+por favor[.!?]*$", "", content[marker.end():], flags=re.IGNORECASE)
    term = " ".join(term.rstrip(".!? ").split())
    period = request["period"]
    end = LOOKUP_PERIOD_END.search(telegram_ai.normalize(term))
    if end and not term.endswith(('"', "”", "'")):
        # Normalizações comuns mantêm os espaços originais, mas podem expandir letras.
        # Conte as palavras do período para recortar o nome sem perder a grafia.
        period = end["period"]
        term = term.rsplit(" ", len(period.split()))[0]
    return term.strip(' “”“"\''), period


def expense_lookup_panel(user_id, term, month, *, pending_only=False):
    key = telegram_ai.normalize(term)
    rows = repos.search_payments_by_description(user_id, key, month, pending_only=pending_only)
    period = f" em {month:%m/%Y}" if month else ""
    status = " em aberto" if pending_only else ""
    if not rows:
        return f"Não encontrei despesas{status}{period} com “{term}” no nome.", {"inline_keyboard": []}

    count = rows[0]["match_count"]
    noun = "despesa" if count == 1 else "despesas"
    heading = f"{count} {noun}{status}{period} com “{term}” no nome. Total: {brl(rows[0]['match_total'])}."
    if count > len(rows):
        heading += f" Mostrando as {len(rows)} mais recentes. Você pode informar o mês para refinar."
    lines, buttons = [], []
    for row in rows:
        title = " ".join(row["description"].split())
        due = row["due_date"]
        lines.append(expense_listing_line(row))
        buttons.append([{
            "text": f"{due:%d/%m} · {title[:32]} · {brl(row['amount'])}",
            "callback_data": f"edit:{row['id']}",
        }])
    return heading + "\n\n" + "\n\n".join(lines), {"inline_keyboard": buttons}


def copied_expense_options(rows, due, *, choose_category=False):
    buttons = []
    action = "editcat" if choose_category else "edit"
    for row in rows[:7]:
        category = " ".join((row["category"] or "Sem categoria").split())[:27]
        state = "Pago" if row["paid"] else "Em aberto"
        purchase = row.get("purchase_date")
        purchase_hint = f" · Compra {purchase:%d/%m}" if purchase else ""
        buttons.append([{
            "text": f"{category} · {state}{purchase_hint} · #{row['id']}",
            "callback_data": f"{action}:{row['id']}",
        }])
    if len(rows) > len(buttons):
        buttons.append([{"text": "Ver todas do mês", "callback_data": f"expensepage:{due:%Y%m}:0"}])
    return {"inline_keyboard": buttons}


def send_category_picker(token, chat_id, user_id, draft_id, page=0):
    categories = repos.list_categories(user_id)
    size = 8
    last_page = max(0, (len(categories) - 1) // size)
    page = min(page, last_page)
    keyboard = [[{
        "text": category["name"][:55], "callback_data": f"cat:{draft_id}:{category['id']}",
    }] for category in categories[page * size:(page + 1) * size]]
    navigation = []
    if page > 0:
        navigation.append({"text": "Anterior", "callback_data": f"cats:{draft_id}:{page - 1}"})
    if page < last_page:
        navigation.append({"text": "Mais categorias", "callback_data": f"cats:{draft_id}:{page + 1}"})
    if navigation:
        keyboard.append(navigation)
    keyboard.append([
        {"text": "Nova categoria", "callback_data": "category:new"},
        {"text": "Cancelar", "callback_data": f"cancel:{draft_id}"},
    ])
    text = (
        f"Escolha uma categoria ({page + 1}/{last_page + 1})."
        if categories else "Sua conta ainda não tem categorias. Você pode cadastrar a primeira."
    )
    telegram_api(token, "sendMessage", chat_id=chat_id, text=text, reply_markup={"inline_keyboard": keyboard})


def ask_category_name(token, chat_id, user_id):
    username = telegram_store.linked_username(user_id, chat_id) if user_id is not None else None
    if not username:
        telegram_api(token, "sendMessage", chat_id=chat_id, text="Diga “oi” para vincular sua conta primeiro.")
        return
    telegram_api(
        token, "sendMessage", chat_id=chat_id, text=f"{CATEGORY_NAME_PROMPT}{username}",
        reply_markup={"force_reply": True, "input_field_placeholder": "Ex.: Pet, Farmácia ou Cartão Inter"},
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


def category_for_change(user_id, name, *, categories=None):
    if categories is None:
        categories = repos.list_categories(user_id)
    words = category_words(name)
    exact_matches = [row for row in categories if category_words(row["name"]) == words]
    if exact_matches:
        return exact_matches[0] if len(exact_matches) == 1 else None
    return card_category(categories, words, exact=True) or card_category(categories, f"cartao {words}", exact=True)


def report_category_and_period(user_id, name, *, categories):
    name = re.sub(r"^categoria(?: de| da| do)? ", "", name)
    if name == "cartao":
        return None, None
    category = category_for_change(user_id, name, categories=categories)
    if category is None and (match := LOOKUP_PERIOD_END.search(name)):
        category = category_for_change(user_id, name[:match.start()].strip(), categories=categories)
        return category, match["period"]
    return category, None


class UnknownCategory(ValueError):
    pass


def parse_revision_clause(clause):
    if match := SIMPLE_AMOUNT_CHANGE.fullmatch(clause):
        return "amount", match["amount"], match["total"]
    if match := SIMPLE_DUE_CHANGE.fullmatch(clause):
        return "due", match["due"], None
    if match := SIMPLE_PURCHASE_CHANGE.fullmatch(clause):
        return "purchase", match["date"], None
    if match := SIMPLE_INSTALLMENTS_CHANGE.fullmatch(clause):
        return "installments", match["count"] or match["labelled"], None
    plain = telegram_ai.normalize(clause)
    if re.fullmatch(rf"{SIMPLE_CHANGE_PREFIX}(?:(?:para|pra) )?(?:a vista|em uma vez)[.!]?", plain):
        return "installments", "1", None
    if match := SIMPLE_CATEGORY_CHANGE.fullmatch(clause):
        name = match["name"].strip(" “”“\"'")
        if telegram_ai.normalize(name) not in {"de", "dessa", "desta", "dessa despesa", "desta despesa", "para", "pra"}:
            return "category", name, None
    if match := CARD_CORRECTION.fullmatch(plain):
        return "card", match["card"], None
    if match := SIMPLE_NAME_CHANGE.fullmatch(clause):
        name = match["name"].strip(" “”“\"'")
        if telegram_ai.normalize(name) not in {"da despesa", "do lancamento", "da compra", "deve ser",
                                               "dever ser", "para", "pra"}:
            return "name", name, None
    if match := NAME_FRAGMENT_CHANGE.fullmatch(clause):
        return "fragment", match[1], match[2]
    if match := NAME_FRAGMENT_REMOVE.fullmatch(clause):
        return "fragment", match[1], ""
    if match := re.fullmatch(
        r"(?:so )?(?:tira[r]?|remove[r]?|apaga[r]?) (?:(?:o|a) )?"
        r"(?P<mark>ponto|virgula|traco|hifen|(?:a )?letra [a-z])"
        r"(?: (?:do|no)(?: final do)? nome| no final)?[.!]?", plain,
    ):
        marks = {"ponto": ".", "virgula": ",", "traco": "-", "hifen": "-"}
        return "fragment", marks.get(match["mark"], match["mark"][-1]), ""
    return None


def revise_locally(user_id, expense, changes, today):
    result, tokens = {}, []
    category = None
    name = expense["description"]
    relative = {"hoje": "today", "ontem": "yesterday", "anteontem": "day_before_yesterday", "amanha": "tomorrow"}

    def token(value):
        tokens.append(value)
        return len(tokens)

    for field, value, extra in changes:
        if field in {"category", "card"}:
            category = category_for_change(user_id, value.rstrip(".!?"))
            if category is None:
                raise UnknownCategory(value)
        elif field == "amount":
            result["amount_token"] = token(value)
            if extra:
                result["parcel_type"] = "total"
        elif field in {"due", "purchase"}:
            if field == "due" and value.isdigit():
                old_due = date.fromisoformat(expense["due_date"])
                try:
                    value = old_due.replace(day=int(value)).isoformat()
                except ValueError:
                    raise ValueError(f"O dia {value} não existe em {old_due:%m/%Y}. Me diga outro dia.") from None
            field = "due_date" if field == "due" else "purchase_date"
            offset = relative.get(telegram_ai.normalize(value))
            result[field] = offset or str(token(value))
        elif field == "installments":
            if value == "1":
                result["single_payment"] = True
                result.pop("installments_token", None)
            else:
                result.pop("single_payment", None)
                result["installments_token"] = token(value)
        elif field == "name":
            name = value
        elif field == "fragment":
            matches = list(re.finditer(re.escape(value), name, re.IGNORECASE))
            if not matches:
                raise ValueError(f"Não encontrei “{value}” no nome atual. Qual trecho devo alterar?")
            if len(matches) > 1:
                raise ValueError(f"“{value}” aparece mais de uma vez. Mande um trecho maior para eu localizar.")
            start, end = matches[0].span()
            name = " ".join(f"{name[:start]}{extra}{name[end:]}".split())

    if not name.strip():
        raise ValueError("Qual nome você quer dar à despesa?")
    if name != expense["description"]:
        result["description_tokens"] = [token(name)]
    return telegram_ai.revise_expense(expense, result, tokens, today), category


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


def set_expense_category(expense, category):
    expense.update(category_id=category["id"], category=category["name"])
    group_categories = expense.get("payment_group_categories", {})
    if len(group_categories) > 1 and any(value != category["id"] for value in group_categories.values()):
        expense["apply_group_category"] = True
    else:
        expense.pop("apply_group_category", None)


def send_field_prompt(token, chat_id, draft_id, field, *, error=None):
    label, instructions = DRAFT_FIELDS[field]
    text = f"✏️ Alterar {label} · prévia #{draft_id}\n{instructions}"
    if error:
        text = f"{text}\n\n{error}"
    telegram_api(token, "sendMessage", chat_id=chat_id, text=text, reply_markup={"force_reply": True})


def edit_selected_field(expense, field, value, today):
    if field in {"purchase", "due"}:
        label = "data da compra" if field == "purchase" else "vencimento"
        key = "purchase_date" if field == "purchase" else "due_date"
        dates = telegram_ai.expense_date_fields(f"{label} {value}")
        if dates.get(key) != value:
            raise ValueError("Informe a data completa no formato DD/MM/AAAA.")
        current_purchase = date.fromisoformat(expense["purchase_date"]) if expense.get("purchase_date") else None
        resolved = telegram_ai.resolve_expense_dates(dates, today, purchase_date=current_purchase)
        return {**expense, key: resolved[key].isoformat()}

    if field == "name":
        if not value or len(value) > 180:
            raise ValueError("Informe um nome com até 180 caracteres.")
        return telegram_ai.revise_expense(expense, {"description_tokens": [1]}, [value], today)
    if field == "amount":
        match = SIMPLE_AMOUNT_CHANGE.fullmatch(f"valor total {value}")
        if not match:
            raise ValueError("Informe o valor total em reais. Ex.: 47,74")
        return telegram_ai.revise_expense(
            expense, {"amount_token": 1, "parcel_type": "total"}, [match["amount"]], today,
        )
    match = re.fullmatch(r"([0-9]{1,3})(?:\s*[xX])?", value)
    if not match:
        raise ValueError("Informe um número de parcelas entre 1 e 120.")
    return telegram_ai.revise_expense(expense, {"installments_token": 1}, [match[1]], today)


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
    purchase = date.fromisoformat(expense["purchase_date"]) if expense["purchase_date"] else None
    due = date.fromisoformat(expense["due_date"])
    value = brl(sum(amounts))
    if count > 1:
        smallest, largest = min(amounts), max(amounts)
        detail = f"{count} × {brl(smallest)}"
        if smallest != largest:
            detail = f"{count} parcelas de {brl(smallest)} a {brl(largest)}"
        value = f"{value} ({detail})"
    editing = expense.get("payment_id")
    title = "Editar despesa" if editing else "Confirmar despesa?"
    group_size = len(expense.get("payment_group_categories", {}))
    category_scope = ""
    if expense.get("apply_group_category"):
        category_scope = f"\nCategoria nas {group_size} parcelas da compra."
    elif group_size > 1:
        category_scope = "\nSe você trocar a categoria, ela será aplicada a todas as parcelas."
    if editing and (expense.get("payment_installments") or 1) > 1:
        title += " · dados da parcela selecionada"
    buttons = [{"text": "Cancelar", "callback_data": f"cancel:{draft['id']}"}]
    if not editing or expense.get("edit_changed"):
        buttons.insert(0, {"text": "Confirmar", "callback_data": f"save:{draft['id']}"})
    draft_id = draft["id"]
    field_buttons = [
        [{"text": DRAFT_FIELDS[field][0], "callback_data": f"draftfield:{draft_id}:{field}"} for field in row]
        for row in (("name", "amount"), ("purchase", "due"))
    ]
    category_buttons = [{"text": "Escolher categoria", "callback_data": f"cats:{draft_id}:0"}]
    if not editing:
        category_buttons.append({"text": "Parcelas", "callback_data": f"draftfield:{draft_id}:installments"})
    telegram_api(
        token, "sendMessage", chat_id=chat_id,
        text=(
            f"{title}\n\n{expense['description']}\n"
            f"Valor: {value}\nCategoria: {expense['category']}\n"
            f"Compra: {purchase.strftime('%d/%m/%Y') if purchase else 'Sem data'}\n"
            f"{'Primeiro vencimento' if count > 1 else 'Vencimento'}: {due:%d/%m/%Y}"
            + category_scope
            + "\n\nToque no campo que quer alterar ou me diga o que mudar."
        ),
        reply_markup={"inline_keyboard": [buttons, *field_buttons, category_buttons]},
    )


def show_edit_selection(token, chat_id, user_id, draft, *, choose_category=False):
    if choose_category and draft["status"] == "pending":
        send_category_picker(token, chat_id, user_id, draft["id"])
    else:
        send_draft(token, chat_id, draft)


def process_message(token, bot_id, telegram_id, message, *, update_id=None):
    def reply(text, **options):
        telegram_api(token, "sendMessage", chat_id=telegram_id, text=text, **options)

    def reply_with_menu(text, **options):
        reply(text, **options)
        send_main_menu(token, telegram_id, compact=True)

    def reply_report(text, month, *, category=None, excluded=None, pending_only=False, keyboard=None):
        buttons = report_pdf_keyboard(
            month, category=category, excluded=excluded, pending_only=pending_only, keyboard=keyboard,
        )
        reply(text, reply_markup=buttons)
        telegram_reports.remember(
            bot_id, telegram_id, user_id, update_id, month, category=category, excluded=excluded,
            pending_only=pending_only,
        )
        send_main_menu(
            token, telegram_id, compact=True,
            pdf_button=report_pdf_button(month, category=category, excluded=excluded, pending_only=pending_only),
        )

    def reply_period(today, period=None, *, intent="summary"):
        try:
            month = summary_month(today, period)
        except ValueError as error:
            reply(str(error))
            return
        if intent == "summary":
            reply_report(summary(user_id, month), month)
            return
        if intent == "expense_pdf":
            send_expenses_pdf(token, telegram_id, user_id, month)
            return
        page = 0 if intent == "edit_expenses" else None
        text, keyboard = expense_panel(user_id, month, page=page)
        reply_report(text, month, keyboard=keyboard)

    def reply_pending(month, *, category=None, total_only=False):
        text, buttons = pending_panel(user_id, month, category=category, total_only=total_only)
        reply_report(text, month, category=category, pending_only=True, keyboard=buttons)

    def reply_lookup(term, today, period=None, *, pending_only=False):
        if not 1 <= len(term) <= 80 or not any(char.isalnum() for char in term):
            reply("Qual trecho do nome você quer buscar? Por exemplo, “despesas com o nome Nicolly”.")
            return
        try:
            month = summary_month(today, period) if period else None
        except ValueError as error:
            reply(str(error))
            return
        text, keyboard = expense_lookup_panel(user_id, term, month, pending_only=pending_only)
        reply_with_menu(text, reply_markup=keyboard)

    def choose_payment(month, name=""):
        term = category_words(name)
        if not term:
            text, buttons = pending_panel(user_id, month, marking=True)
            reply(text, reply_markup=buttons)
            if buttons["inline_keyboard"]:
                ask_payment_name(token, telegram_id, month)
            return
        if len(term) > 180:
            reply("Informe um nome ou trecho mais curto para localizar a despesa.")
            return
        rows = repos.get_month_snapshot(user_id, month.month, month.year)["rows"]
        variants = {term, re.sub(r"^(?:a|o|as|os) ", "", term)}
        words = [f" {word} " for word in variants if word]
        matches = [
            row for row in rows if not row["paid"]
            and any(word in f" {category_words(row['description'])} " for word in words)
        ]
        if not matches:
            reply(f"Não encontrei despesa em aberto com esse nome em {month:%m/%Y}.")
        elif len(matches) == 1:
            send_payment_confirmation(token, telegram_id, user_id, matches[0]["id"])
        else:
            buttons = [[payment_button(row)] for row in matches[:8]]
            buttons.append([{"text": "Ver despesas do mês", "callback_data": f"expensepay:{month:%Y%m}:0"}])
            reply(f"Encontrei {len(matches)} despesas em aberto em {month:%m/%Y}. Qual você já pagou?",
                  reply_markup={"inline_keyboard": buttons})

    def choose_payment_category(month, name, *, all_pending):
        name = re.sub(r"(?i)^categoria(?: de| da| do)? ", "", name)
        category = category_for_change(user_id, name) if name else None
        if category is None:
            reply("Qual cartão ou categoria você quer usar? Diga o nome cadastrado no app.")
        elif all_pending:
            send_bulk_payment_confirmation(token, telegram_id, user_id, month, category)
        else:
            text, buttons = pending_panel(user_id, month, category=category, marking=True)
            reply(text, reply_markup=buttons)

    def payment_intent(phrase):
        leading = CATEGORY_REPORT_PERIOD_START.fullmatch(phrase)
        phrase = leading["request"] if leading else phrase
        status = PAY_REQUEST.fullmatch(phrase)
        named = PAY_NAMED.fullmatch(phrase)
        if not status and not named:
            return False
        name = " ".join(part for part in (status["before"], status["after"]) if part) if status else named["name"] or ""
        trailing = LOOKUP_PERIOD_END.search(f" {name}")
        if trailing:
            name = f" {name}"[:trailing.start()].strip()
        if not status and re.search(r"\bpaguei\b", phrase) and re.search(r"\d", name):
            return False
        name = re.sub(r"^(?:a|o) (?:despesa|conta|lancamento) (?:de |do |da )?", "", name)
        try:
            month = summary_month(now.date(), leading["period"] if leading else trailing["period"] if trailing else None)
            if leading and trailing and month != summary_month(now.date(), trailing["period"]):
                reply("Você mencionou dois meses. Qual deles devo usar para localizar a despesa?")
                return True
        except ValueError as error:
            reply(str(error))
            return True
        if scope := PAY_CATEGORY_SCOPE.fullmatch(name):
            all_pending = bool(PAY_ALL_WORD.search(scope["lead"] or ""))
            choose_payment_category(month, scope["category"] or scope["card"], all_pending=all_pending)
        elif scope := PAY_ALL_CATEGORY.fullmatch(name):
            choose_payment_category(month, scope["category"], all_pending=True)
        elif PAY_ALL_WORD.search(name):
            choose_payment_category(month, "", all_pending=True)
        else:
            choose_payment(month, "" if PAY_GENERIC.fullmatch(name) else name)
        return True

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
    help_requested = plain in {"/start", "/ajuda", "me ajuda"} or HELP_REQUEST.fullmatch(plain)
    account_text = plain.removeprefix("/")
    logout_requested = ACCOUNT_SIGN_OUT.fullmatch(account_text)
    switch_requested = ACCOUNT_SWITCH.fullmatch(account_text)
    user_id = telegram_store.linked_user(telegram_id)
    if user_id is None:
        if logout_requested:
            reply("Você já saiu. Quando quiser voltar, é só dizer “oi”.")
            return
        code = lowered.removeprefix("codigo ").strip()
        if telegram_link.CODE_FORMAT.fullmatch(code):
            if telegram_link.accept_code(bot_id, telegram_id, code):
                send_main_menu(token, telegram_id, intro="Conta vinculada!")
            else:
                reply("Código inválido ou vencido. Confira o código ou envie “novo link” para recomeçar.")
            return
        renew = plain in {"novo link", "quero um novo link", "gerar novo link"}
        link = telegram_link.issue_link(bot_id, telegram_id, renew=renew)
        if link:
            reply(f"Para usar o bot, vincule sua conta. {LINK_GUIDANCE}", reply_markup=link_keyboard(link))
        return
    if logout_requested or switch_requested:
        action = "switch" if switch_requested else "logout"
        text, keyboard = account_prompt(user_id, telegram_id, action)
        reply(text, reply_markup=keyboard)
        return

    replied_to = message.get("reply_to_message") or {}
    prompt = replied_to.get("text", "")
    replied_to_bot = (replied_to.get("from") or {}).get("id") == bot_id
    field_prompt = DRAFT_FIELD_PROMPT.match(prompt) if replied_to_bot and isinstance(prompt, str) else None

    now = datetime.now(LOCAL_ZONE)
    keyboard = menu_keyboard(now.date())
    first_name = (message.get("from", {}).get("first_name") or "").strip()
    salutation = f"Olá, {first_name}!" if first_name else "Olá!"
    if not field_prompt and (help_requested or MENU_RETURN.fullmatch(account_text)):
        send_main_menu(token, telegram_id, compact=False)
        return
    if not field_prompt and greeting:
        send_main_menu(token, telegram_id, intro=salutation)
        return
    if not field_prompt and CREATE_REQUEST.fullmatch(plain):
        reply(CREATE_HELP)
        return
    if not field_prompt and THANKS.fullmatch(plain):
        send_main_menu(token, telegram_id, intro="De nada! Estou por aqui se precisar.")
        return

    if plain in {"cartao", "cartoes", "meus cartoes"}:
        cards = [
            row for row in repos.list_categories(user_id)
            if re.match(r"^cartao\b", telegram_ai.normalize(row["name"]))
        ]
        if not cards:
            reply("Ainda não encontrei categorias de cartão na sua conta.")
            return
        keyboard = [[{
            "text": row["name"],
            "callback_data": f"cardmenu:{row['id']}",
        }] for row in cards]
        reply("Qual cartão você quer consultar neste mês?", reply_markup={"inline_keyboard": keyboard})
        return

    reference = message.get("reply_to_message") or {}
    pay_reply = reference.get("text")
    from_bot = (reference.get("from") or {}).get("id") == bot_id
    pay_prompt = PAY_NAME_PROMPT.match(pay_reply) if from_bot and isinstance(pay_reply, str) else None
    if pay_prompt:
        year = int(pay_prompt[2])
        if 1900 <= year <= 2199:
            choose_payment(date(year, int(pay_prompt[1]), 1), content)
        return
    editing_field = from_bot and isinstance(pay_reply, str) and pay_reply.startswith("✏️ Alterar ")
    if not editing_field and payment_intent(plain):
        return

    categories = None

    def report_categories():
        nonlocal categories
        if categories is None:
            categories = repos.list_categories(user_id)
        return categories

    def reply_context_pdf():
        context = None
        if replied_to_bot:
            keys = (replied_to.get("reply_markup") or {}).get("inline_keyboard", [])
            for row in keys:
                for button in row:
                    if match := REPORT_PDF_BUTTON.fullmatch(button.get("callback_data") or ""):
                        action, year, month_number, mode, raw_id = match.groups()
                        if 1900 <= int(year) <= 2199:
                            context = {
                                "period": date(int(year), int(month_number), 1),
                                "filter_mode": mode, "category_id": int(raw_id) if raw_id else None,
                                "pending_only": action == "expensependingpdf",
                            }
                            break
                if context is not None:
                    break
        if context is None:
            context = telegram_reports.latest(bot_id, telegram_id, user_id, update_id)
        if context is None:
            reply("De qual relatório você quer o PDF? Pode pedir “PDF de dezembro” ou responder ao relatório com “PDF desse resumo”.")
            return
        category = None
        if context["category_id"] is not None:
            category = next((row for row in report_categories() if row["id"] == context["category_id"]), None)
            if category is None:
                reply("A categoria do relatório anterior não está disponível. Peça o PDF indicando o mês e a categoria.")
                return
        excluded = category if context["filter_mode"] == "x" else None
        send_expenses_pdf(
            token, telegram_id, user_id, context["period"], category=None if excluded else category,
            excluded=excluded, pending_only=context["pending_only"],
        )

    if not field_prompt and re.search(r"\bpdf\b", plain) and CONTEXT_PDF.search(plain):
        reply_context_pdf()
        return

    def send_excluded_report(month, name, intent, *, total_only=False):
        excluded = category_for_change(user_id, name, categories=report_categories())
        if excluded is None:
            reply("Qual cartão ou categoria quer deixar fora? Diga o nome cadastrado no app.")
        elif intent == "summary":
            reply_report(summary(user_id, month, excluded=excluded), month, excluded=excluded)
        elif intent == "expense_pdf":
            send_expenses_pdf(token, telegram_id, user_id, month, excluded=excluded)
        else:
            if intent == "pending_expenses":
                text, buttons = pending_panel(user_id, month, excluded=excluded, total_only=total_only)
            else:
                text, buttons = expense_panel(user_id, month, excluded=excluded)
            reply_report(text, month, excluded=excluded, pending_only=intent == "pending_expenses", keyboard=buttons)

    def reply_local_exclusion():
        leading = CATEGORY_REPORT_PERIOD_START.fullmatch(plain)
        phrase = leading["request"] if leading else plain
        split = REPORT_EXCLUSION.fullmatch(phrase.removesuffix(" por favor"))
        if not split:
            return False
        head = split["request"].removesuffix(" agora")
        pending = PENDING_REQUEST.fullmatch(head)
        pdf = EXPENSE_PDF.fullmatch(head)
        general = SUMMARY_REQUEST.fullmatch(head)
        if not (pending or pdf or general):
            return False

        name = re.sub(r"^categoria(?: de| da| do)? ", "", split["name"])
        _, trailing_period = report_category_and_period(user_id, name, categories=report_categories())
        if trailing_period:
            tail = LOOKUP_PERIOD_END.search(name)
            name = name[:tail.start()].strip()
        mentioned = [leading["period"]] if leading else []
        if pending and pending["scope"]:
            scope = PENDING_PERIOD.fullmatch(pending["scope"])
            if not scope:
                reply("Qual mês quer consultar deixando essa categoria fora?")
                return True
            mentioned.append(scope["period"])
        if (pdf or general) and (pdf or general)["period"]:
            mentioned.append((pdf or general)["period"])
        if trailing_period:
            mentioned.append(trailing_period)
        try:
            periods = {summary_month(now.date(), period) for period in mentioned}
        except ValueError as error:
            reply(str(error))
            return True
        if len(periods) > 1:
            reply("Você mencionou dois meses. Qual deles devo consultar?")
            return True
        month = next(iter(periods), now.date().replace(day=1))
        if pending:
            intent = "pending_expenses"
        elif pdf:
            intent = "expense_pdf"
        else:
            intent = "list_expenses" if general["topic"] in {"despesas", "gastos"} else "summary"
        total_only = bool(pending and pending["topic"].startswith(("quanto ", "qual ", "valor ", "total ")))
        send_excluded_report(month, name, intent, total_only=total_only)
        return True

    def reply_pending_lookup():
        if not PENDING_STATUS.search(plain):
            return False
        query = " ".join(PENDING_STATUS.sub(" ", plain).split()).removesuffix(" por favor")
        leading = CATEGORY_REPORT_PERIOD_START.fullmatch(query)
        if leading:
            query = leading["request"]

        lookup = parse_expense_lookup(query)
        if lookup:
            name, period = lookup
        else:
            query = re.sub(r"\bdespesa\b", "despesas", query)
            report = CATEGORY_REPORT.fullmatch(query)
            if not report or not any(word in report["topic"] for word in ("despesas", "gastos")):
                return False
            name = report["category"]
            end = LOOKUP_PERIOD_END.search(name)
            period = end["period"] if end else None
            if end:
                name = name[:end.start()]
            if (CATEGORY_FILTER_MARKER.match(name) or PENDING_PERIOD.fullmatch(name)
                    or category_for_change(user_id, name, categories=report_categories())):
                return False

        if not name:
            return False
        if leading and period:
            try:
                if summary_month(now.date(), leading["period"]) != summary_month(now.date(), period):
                    reply("Você mencionou dois meses. Qual deles devo consultar?")
                    return True
            except ValueError as error:
                reply(str(error))
                return True
        reply_lookup(name, now.date(), leading["period"] if leading else period, pending_only=True)
        return True

    def reply_local_query(*, pending_only=False, category_only=False):
        leading_period = CATEGORY_REPORT_PERIOD_START.fullmatch(plain)
        category_text = leading_period["request"] if leading_period else plain
        category_text = category_text.removesuffix(" por favor")
        pending = None if category_only else PENDING_REQUEST.fullmatch(category_text)
        if pending:
            scope = pending["scope"] or ""
            if scope.startswith("para o mes de "):
                scope = scope.removeprefix("para o mes ")
            explicit_period = PENDING_PERIOD.fullmatch(scope)
            trailing_period = explicit_period["period"] if explicit_period else None
            category = None
            if scope and not explicit_period:
                category_match = PENDING_CATEGORY.fullmatch(scope)
                if not category_match:
                    reply("Entendi que você quer ver o que falta pagar. Posso consultar um mês e, se quiser, filtrar por cartão ou categoria. Exemplo: “contas em aberto em dezembro”.")
                    return True
                category, trailing_period = report_category_and_period(
                    user_id, category_match["name"], categories=report_categories(),
                )
                if category is None:
                    reply("De qual cartão ou categoria você quer ver as despesas em aberto?")
                    return True
            try:
                month = summary_month(now.date(), leading_period["period"] if leading_period else trailing_period)
                if leading_period and trailing_period and month != summary_month(now.date(), trailing_period):
                    reply("Você mencionou dois meses. Qual deles devo consultar?")
                    return True
            except ValueError as error:
                reply(str(error))
                return True
            total_only = pending["topic"].startswith(("quanto ", "qual valor ", "qual o valor ", "valor ", "total "))
            reply_pending(month, category=category, total_only=total_only)
            return True
        if pending_only:
            return False
        category_report = CATEGORY_REPORT.fullmatch(category_text)
        category = None
        ordinary_summary = SUMMARY_REQUEST.fullmatch(category_text)
        if category_report and not (ordinary_summary and ordinary_summary["period"]):
            category, trailing_period = report_category_and_period(
                user_id, category_report["category"], categories=report_categories(),
            )
        if category is None and (reversed_report := CATEGORY_REPORT_REVERSED.fullmatch(category_text)):
            candidate = (
                f"{reversed_report['report']} do {reversed_report['category']}"
                f"{reversed_report['period'] or ''}"
            )
            reversed_query = CATEGORY_REPORT.fullmatch(candidate)
            if reversed_query:
                category, trailing_period = report_category_and_period(
                    user_id, reversed_query["category"], categories=report_categories(),
                )
                if category is not None:
                    category_report = reversed_query
        if category is None and category_report and CATEGORY_FILTER_MARKER.search(category_report["category"]):
            reply("Qual cartão ou categoria você quer consultar? Pode usar o nome cadastrado no app.")
            return True
        if category is not None:
            try:
                period = leading_period["period"] if leading_period else trailing_period
                month = summary_month(now.date(), period)
                if leading_period and trailing_period and month != summary_month(now.date(), trailing_period):
                    reply("Você mencionou dois meses. Qual deles devo consultar para esse cartão ou categoria?")
                    return True
            except ValueError as error:
                reply(str(error))
                return True
            topic = category_report["topic"]
            if topic.startswith("pdf"):
                send_expenses_pdf(token, telegram_id, user_id, month, category=category)
            else:
                page = 0 if topic in {"despesas", "todas as despesas"} else None
                text, buttons = expense_panel(user_id, month, page=page, category=category)
                reply_report(text, month, category=category, keyboard=buttons)
            return True
        if category_only:
            return False
        lookup = parse_expense_lookup(content)
        if lookup is not None:
            term, period = lookup
            reply_lookup(term, now.date(), period)
            return True
        named_edit = NAMED_EXPENSE_EDIT.fullmatch(content)
        if named_edit and not EDIT_EXPENSES.fullmatch(plain):
            term = named_edit["term"].strip(' “”“"\'').rstrip(".")
            reply_lookup(term, now.date())
            return True
        pdf_request = EXPENSE_PDF.fullmatch(plain)
        if pdf_request:
            reply_period(now.date(), pdf_request["period"], intent="expense_pdf")
            return True
        edit_request = EDIT_EXPENSES.fullmatch(plain)
        if edit_request:
            reply_period(now.date(), edit_request["period"], intent="edit_expenses")
            return True
        request = SUMMARY_REQUEST.fullmatch(plain.removeprefix("/"))
        if request:
            intent = "list_expenses" if request["topic"] in {"despesas", "gastos"} else "summary"
            reply_period(now.date(), request["period"], intent=intent)
            return True
        return False

    if not field_prompt and lowered.startswith("/"):
        if not reply_local_query():
            send_main_menu(token, telegram_id, compact=False)
        return
    selection = COPIED_EXPENSE.fullmatch(content) if not field_prompt and len(content) <= 450 else None
    if len(content) > 300 and selection is None:
        reply("Envie uma despesa por vez em até 300 caracteres.")
        return

    message_id, timestamp = message.get("message_id"), message.get("date")
    if type(message_id) is not int or type(timestamp) is not int:
        return
    if not 0 <= now.timestamp() - timestamp <= 24 * 60 * 60:
        return
    choose_category = bool(selection and selection["category_action"])
    draft = telegram_store.find_draft(user_id, telegram_id, bot_id, message_id)
    if draft is not None:
        show_edit_selection(token, telegram_id, user_id, draft, choose_category=choose_category)
        return

    category_request = None if field_prompt else CREATE_CATEGORY.fullmatch(content)
    expected_username = (
        prompt.removeprefix(CATEGORY_NAME_PROMPT)
        if (replied_to.get("from") or {}).get("id") == bot_id and prompt.startswith(CATEGORY_NAME_PROMPT)
        else None
    )
    if category_request or expected_username is not None:
        provided = category_request["name"] if category_request else content
        if provided is None:
            ask_category_name(token, telegram_id, user_id)
            return
        if telegram_ai.normalize(provided).strip() in {"cancelar", "cancela", "desistir"}:
            send_main_menu(token, telegram_id, intro="Tudo bem, deixei o cadastro para depois.")
            return
        name = " ".join(provided.strip().strip('“”"').split())
        if not 1 <= len(name) <= 80 or not any(char.isalpha() for char in name):
            reply("Use um nome com letras e até 80 caracteres. Pode enviar, por exemplo, “cadastrar categoria Pet”.")
            return
        category, created = telegram_store.create_linked_category(
            user_id, telegram_id, name, expected_username=expected_username,
        )
        if category is None:
            reply("Esse cadastro ficou fora da sua conta atual. Diga “cadastrar categoria” para começar de novo.")
            return
        text = (
            f"Categoria “{category['name']}” cadastrada."
            if created else f"A categoria “{category['name']}” já está cadastrada na sua conta."
        )
        previous = telegram_store.latest_draft(user_id, telegram_id, bot_id, message_id)
        if previous:
            keyboard = {"inline_keyboard": [[{
                "text": "Usar nesta despesa", "callback_data": f"cat:{previous['id']}:{category['id']}",
            }]]}
            reply(text, reply_markup=keyboard)
        else:
            reply_with_menu(text)
        return

    if selection:
        if COPIED_EXTRA_LINE.search(selection["suffix"]):
            reply("Você colou mais de um lançamento. Cole só a despesa que quer editar ou toque no botão dela.")
            return
        try:
            due, rows = find_copied_expense(user_id, selection, now.date())
        except ValueError:
            reply("Não consegui ler a data ou o valor. Cole a linha como aparece na lista de despesas.")
            return
        if len(rows) == 1:
            edit_draft = telegram_store.open_payment_for_edit(
                user_id, telegram_id, bot_id, message_id, rows[0]["id"], from_message=True,
            )
            if edit_draft:
                show_edit_selection(token, telegram_id, user_id, edit_draft, choose_category=choose_category)
                return
        if len(rows) > 1:
            reply("Encontrei mais de uma despesa com esses dados. Qual delas você quer editar?",
                  reply_markup=copied_expense_options(rows, due, choose_category=choose_category))
            return
        reply("Não encontrei essa despesa. Ela pode ter mudado. Abra a lista atualizada do mês.",
              reply_markup={"inline_keyboard": [[{
                  "text": f"Despesas de {due:%m/%Y}", "callback_data": f"expensepage:{due:%Y%m}:0",
              }]]})
        return

    replied_buttons = (replied_to.get("reply_markup") or {}).get("inline_keyboard", [])
    target_ids = {
        int(match[1]) for row in replied_buttons for button in row
        if (match := re.fullmatch(r"cancel:([0-9]{1,10})", button.get("callback_data", "")))
    } if replied_to_bot else set()

    def revision_target():
        if target_ids:
            if len(target_ids) != 1:
                return None
            return telegram_store.get_pending_draft(user_id, telegram_id, bot_id, next(iter(target_ids)))
        if replied_to_bot and prompt.startswith(("Confirmar despesa?", "Editar despesa")):
            return None
        return telegram_store.latest_draft(user_id, telegram_id, bot_id, message_id)

    if not field_prompt and CATEGORY_PICK.fullmatch(plain):
        previous = revision_target()
        if previous:
            send_category_picker(token, telegram_id, user_id, previous["id"])
        else:
            reply("Qual despesa você quer mudar? Pode colar a linha da lista ou tocar no botão da despesa.")
        return

    def apply_revision(original, updated, category=None):
        if original is None:
            reply("Para corrigir um lançamento já salvo, diga “editar despesas” e escolha na lista.")
            return
        before = original["expense"]
        if category:
            set_expense_category(updated, category)
        if before == updated:
            reply("A prévia já está com esses dados. O que mais você quer corrigir?")
            return
        if updated.get("payment_id"):
            updated["edit_changed"] = True
        replacement = telegram_store.replace_draft(
            user_id, telegram_id, bot_id, message_id, original["id"], updated,
        )
        if replacement is None:
            reply("Essa prévia foi alterada ou expirou. Abra uma nova prévia e tente de novo.")
            return
        send_draft(token, telegram_id, replacement)

    def preview_expense(expense):
        match_category(user_id, expense, content)
        try:
            expense["description"] = telegram_ai.suggested_expense_name(
                content, expense["description"], expense["category"],
            )
        except ValueError as error:
            reply(str(error))
            return
        draft = telegram_store.save_draft(user_id, telegram_id, bot_id, message_id, expense)
        send_draft(token, telegram_id, draft)

    today = datetime.fromtimestamp(timestamp, LOCAL_ZONE).date()

    if field_prompt:
        draft_id = int(field_prompt["id"])
        field = next(key for key, (label, _) in DRAFT_FIELDS.items() if label == field_prompt["label"])
        original = telegram_store.get_pending_draft(user_id, telegram_id, bot_id, draft_id)
        if original is None:
            reply("Essa prévia não está mais em aberto. Abra ou envie a despesa novamente.")
            return
        try:
            updated = edit_selected_field(original["expense"], field, message["text"].strip(), today)
        except ValueError as error:
            send_field_prompt(token, telegram_id, draft_id, field, error=str(error))
            return
        apply_revision(original, updated)
        return

    single_change = parse_revision_clause(content) if len(EDIT_FIELD_SEPARATOR.split(content)) == 1 else None
    direct_name = single_change[1] if single_change and single_change[0] == "name" else None
    name_from_to = NAME_FROM_TO.fullmatch(content)
    if direct_name or name_from_to:
        original = revision_target()
        if original is not None:
            current = original["expense"]
            if name_from_to and telegram_ai.normalize(name_from_to["old"].strip()) != telegram_ai.normalize(current["description"]):
                reply("Esse nome não bate com a prévia atual. Toque em “Nome” na despesa que quer alterar.")
                return
            new_name = (direct_name or name_from_to["name"]).strip(' “”“"\'')
            try:
                updated = edit_selected_field(current, "name", new_name, today)
            except ValueError as error:
                reply(str(error))
                return
            apply_revision(original, updated)
            return

    date_change = COMBINED_DATE_CHANGE.fullmatch(content)
    date_only = (
        telegram_ai.DATE_FIELD.search(content) is not None
        and not re.sub(r"\be\b|[\s,;.!]+", "", telegram_ai.DATE_FIELD.sub(" ", content), flags=re.IGNORECASE)
    )

    def reply_local_write():
        clauses = EDIT_FIELD_SEPARATOR.split(content)
        changes = (
            [("purchase", date_change["purchase"], None), ("due", date_change["due"], None)]
            if date_change else [parse_revision_clause(clause.strip()) for clause in clauses]
        )
        if changes[0] and (changes[0][0] != "card" or not re.search(r"\d", clauses[0])):
            original = revision_target()
            if original is None:
                reply("Qual despesa você quer corrigir? Escolha na lista ou cole a linha da despesa.",
                      reply_markup={"inline_keyboard": [[{
                          "text": "Escolher despesa", "callback_data": f"expensepage:{today:%Y%m}:0",
                      }]]})
                return True
            if None in changes:
                reply("Entendi parte da correção. Manda o restante de novo para eu ajustar tudo na mesma prévia.")
                return True
            try:
                updated, category = revise_locally(user_id, original["expense"], changes, today)
            except UnknownCategory as error:
                reply(f"Não encontrei a categoria “{error}”. Escolha uma da sua conta abaixo."
                      + (" As demais correções ainda não foram aplicadas." if len(changes) > 1 else ""))
                send_category_picker(token, telegram_id, user_id, original["id"])
                return True
            except (ValueError, OverflowError) as error:
                reply(str(error))
                return True
            apply_revision(original, updated, category)
            return True

        if re.match(r"(?:(?:eu )?(?:quero|preciso) )?(?:excluir|deletar|apagar|remover|dar baixa|"
                    r"cadastrar receita|lancar receita)\b", plain):
            reply("Para excluir, dar baixa ou lançar receitas, abra o app. Posso abrir suas despesas aqui.",
                  reply_markup=keyboard)
            return True

        try:
            expense = telegram_ai.quick_expense(content, today)
        except ValueError as error:
            reply(str(error))
            return True
        if expense is not None:
            preview_expense(expense)
            return True

        return False

    if date_only:
        original = revision_target()
        if original is None:
            reply("Abra a prévia ou indique qual despesa quer corrigir.")
            return
        current = original["expense"]
        try:
            fields = telegram_ai.expense_date_fields(content)
            current_purchase = date.fromisoformat(current["purchase_date"]) if current.get("purchase_date") else None
            new_dates = telegram_ai.resolve_expense_dates(fields, today, purchase_date=current_purchase)
        except ValueError as error:
            reply(str(error))
            return
        apply_revision(original, {**current, **{key: value.isoformat() for key, value in new_dates.items()}})
        return

    original = revision_target()
    key = os.getenv("GEMINI_API_KEY", "").strip()
    model_error = None
    result = None
    if key:
        tokens, masked = telegram_ai.masked_tokens(content)
        model = os.getenv("GEMINI_MODEL", "").strip() or telegram_ai.DEFAULT_MODEL
        try:
            result = telegram_ai.ask_gemini(masked, key, model, has_draft=original is not None)
        except telegram_ai.GeminiUnavailable as error:
            model_error = error
            logger.warning("Gemini indisponível%s", " por limite de requisições" if error.quota else "")
    if result is None:
        if reply_local_exclusion() or reply_pending_lookup() or reply_local_query() or reply_local_write():
            return
        if model_error:
            reply("A interpretação por IA está indisponível agora. Pode tentar de novo em instantes.",
                  reply_markup=keyboard)
        else:
            reply("Me diga o que você quer consultar, anotar ou corrigir.", reply_markup=keyboard)
        return

    intent = result.get("intent")
    if reply_local_exclusion():
        return
    if intent in {"pending_expenses", "search_expenses", "list_expenses", "summary", "clarify", "unsupported",
                  "help", "expense", "revise"} and reply_pending_lookup():
        return
    if intent in {"unsupported", "clarify", "help", "expense", "revise"} and reply_local_query():
        return
    if (
        intent == "clarify" and result.get("missing") != "scope"
        or intent == "unsupported" and telegram_ai.DATE_FIELD.search(content)
    ) and reply_local_write():
        return
    if intent in {"summary", "list_expenses"} and reply_local_query(pending_only=True):
        return
    if intent in {"logout", "switch_account"}:
        action = "switch" if intent == "switch_account" else "logout"
        text, keyboard = account_prompt(user_id, telegram_id, action)
        reply(text, reply_markup=keyboard)
        return
    if intent == "help":
        send_main_menu(token, telegram_id, compact=False)
        return
    if intent == "greeting":
        send_main_menu(token, telegram_id, intro=salutation)
        return
    if intent == "thanks":
        send_main_menu(token, telegram_id, intro="De nada! Estou por aqui se precisar.")
        return
    if intent == "create_help":
        reply(CREATE_HELP)
        return
    if intent == "mark_paid":
        category_indexes = result.get("category_tokens")
        indexes = category_indexes if category_indexes is not None else result.get("payment_tokens")
        try:
            name = telegram_ai.text_at(tokens, indexes) if indexes is not None else ""
        except ValueError:
            reply("Qual é o nome da despesa que você já pagou?")
            return
        other_words = " ".join(word for i, word in enumerate(tokens, 1) if indexes is None or i not in indexes)
        period_text = NON_MONTH_DATES.sub(" ", telegram_ai.normalize(other_words))
        periods = list(dict.fromkeys(match.group() for match in MONTH_MENTION.finditer(period_text)))
        model_period = result.get("period")
        if len(periods) > 1 or (not periods and model_period == "explicit"):
            reply("Em qual mês devo procurar a despesa?")
            return
        try:
            month = summary_month(today, periods[0] if periods else AI_RELATIVE_PERIODS.get(model_period))
        except ValueError as error:
            reply(str(error))
            return
        all_pending = result.get("mark_all") is True
        if category_indexes is not None or all_pending or CATEGORY_FILTER_MARKER.search(plain) and indexes is None:
            choose_payment_category(month, name if category_indexes is not None else "", all_pending=all_pending)
        else:
            choose_payment(month, name)
        return
    if "exclude_category_tokens" in result and intent in {"pending_expenses", "summary", "list_expenses", "expense_pdf"}:
        indexes = result["exclude_category_tokens"]
        try:
            name = telegram_ai.text_at(tokens, indexes)
            name = re.sub(r"(?i)^categoria(?: de| da| do)? ", "", name)
            words = " ".join(word for i, word in enumerate(tokens, 1) if i not in indexes)
            periods = list(dict.fromkeys(m.group() for m in MONTH_MENTION.finditer(telegram_ai.normalize(words))))
            model_period = result.get("period")
            if len(periods) > 1 or (not periods and model_period == "explicit"):
                reply("Qual mês você quer consultar deixando essa categoria fora?")
                return
            month = summary_month(today, periods[0] if periods else AI_RELATIVE_PERIODS.get(model_period))
        except (ValueError, TypeError) as error:
            reply(str(error))
            return
        send_excluded_report(month, name, intent, total_only=result.get("pending_total_only") is True)
        return
    if REPORT_EXCLUSION.fullmatch(plain) and CATEGORY_FILTER_MARKER.search(plain) and intent in {
        "pending_expenses", "summary", "list_expenses", "expense_pdf", "search_expenses",
    }:
        reply("Qual cartão ou categoria quer deixar fora? Diga o nome cadastrado no app.")
        return
    if intent in {"pending_expenses", "summary", "list_expenses", "edit_expenses", "expense_pdf"}:
        indexes = result.get("category_tokens")
        category = None
        remaining = content
        if indexes is not None:
            try:
                name = telegram_ai.text_at(tokens, indexes)
            except ValueError:
                name = ""
            if name:
                name = re.sub(r"(?i)^categoria(?: de| da| do)? ", "", name)
                category = category_for_change(user_id, name, categories=report_categories())
                remaining = " ".join(word for i, word in enumerate(tokens, 1) if i not in indexes)
        if category is None:
            if reply_local_query(category_only=intent != "pending_expenses", pending_only=intent == "pending_expenses"):
                return
            # A consulta em linguagem livre pode citar a categoria no fim
            # mesmo quando o modelo devolve somente a intenção.
            supplements = list(re.finditer(r"\b(?:de|do|da|no|na|em|com) (?:meu |minha )?", plain))
            for candidate in supplements:
                category, _ = report_category_and_period(
                    user_id, plain[candidate.end():], categories=report_categories(),
                )
                if category is not None:
                    break
            if category is None and (indexes is not None or CATEGORY_FILTER_MARKER.search(plain)):
                reply("De qual cartão ou categoria você quer consultar as despesas?")
                return

        period_text = telegram_ai.normalize(remaining)
        without_dates = NON_MONTH_DATES.sub(" ", period_text)
        if without_dates != period_text:
            reply("Qual mês você quer consultar? Por exemplo, “contas em aberto em dezembro”.")
            return
        periods = list(dict.fromkeys(match.group() for match in MONTH_MENTION.finditer(period_text)))
        model_period = result.get("period")
        if len(periods) > 1:
            reply("Você mencionou dois meses. Qual deles devo consultar?")
            return
        if not periods and model_period == "explicit" and reply_local_query(category_only=True):
            return
        if not periods and model_period == "explicit":
            reply("Qual mês você quer consultar? Por exemplo, “contas em aberto em dezembro”.")
            return
        period = periods[0] if periods else AI_RELATIVE_PERIODS.get(model_period)
        try:
            month = summary_month(today, period)
        except ValueError as error:
            reply(str(error))
            return
        if intent == "pending_expenses":
            reply_pending(month, category=category, total_only=result.get("pending_total_only") is True)
        elif intent == "expense_pdf":
            send_expenses_pdf(token, telegram_id, user_id, month, category=category)
        elif intent == "summary" and category is None:
            reply_report(summary(user_id, month), month)
        else:
            page = 0 if intent == "edit_expenses" else None
            text, buttons = expense_panel(user_id, month, page=page, category=category)
            reply_report(text, month, category=category, keyboard=buttons)
        return
    if intent == "search_expenses":
        if reply_local_query(category_only=True):
            return
        indexes = result.get("search_tokens")
        try:
            term = telegram_ai.text_at(tokens, indexes)
        except ValueError:
            reply_lookup("", today)
            return
        remaining = " ".join(word for index, word in enumerate(tokens, 1) if index not in indexes)
        period_text = NON_MONTH_DATES.sub(" ", telegram_ai.normalize(remaining))
        periods = list(dict.fromkeys(match.group() for match in MONTH_MENTION.finditer(period_text)))
        if len(periods) > 1 or (not periods and result.get("period") == "explicit"):
            reply(CLARIFICATIONS["period"])
            return
        period = periods[0] if periods else AI_RELATIVE_PERIODS.get(result.get("period"))
        search_pending = result.get("search_pending_only") is True or bool(PENDING_STATUS.search(content))
        if search_pending:
            term = " ".join(PENDING_STATUS.sub(" ", term).split())
        reply_lookup(term, today, period, pending_only=search_pending)
        return
    if intent == "revise":
        if original is None:
            reply("Abra a despesa na lista ou cole a linha dela aqui para eu aplicar essa correção.")
            return
        try:
            updated = telegram_ai.revise_expense(original["expense"], result, tokens, today)
            category = None
            if "category_tokens" in result or "category" in result:
                name = (telegram_ai.text_at(tokens, result["category_tokens"])
                        if "category_tokens" in result else result["category"])
                category = category_for_change(user_id, name)
                if category is None:
                    send_category_picker(token, telegram_id, user_id, original["id"])
                    return
        except (ValueError, TypeError, OverflowError) as error:
            reply(str(error))
            return
        apply_revision(original, updated, category)
        return
    if intent == "clarify":
        reason = result.get("missing", "details")
        if original and reason == "details":
            reply(EDIT_PROMPT)
        else:
            reply(CLARIFICATIONS.get(str(reason), CLARIFICATIONS["details"]))
        return
    if intent == "unsupported":
        reply_with_menu("Posso consultar, anotar e editar despesas. Para excluir, dar baixa ou lançar receitas, abra o app.")
        return
    if intent != "expense":
        if original and REVISION_INTENT.search(plain):
            reply(EDIT_PROMPT)
        else:
            reply("Posso te ajudar com seus gastos. Quer consultar, anotar ou editar uma despesa?",
                  reply_markup=keyboard)
        return
    try:
        written_dates = telegram_ai.expense_date_fields(content)
        if written_dates:
            try:
                telegram_ai.resolve_expense_dates(written_dates, today)
            except ValueError as error:
                reply(str(error))
                return
        expense = telegram_ai.expense_from_result(result, tokens, today, written_dates=written_dates)
        if written_dates:
            local_expense = telegram_ai.quick_expense(content, today)
            if local_expense is not None:
                expense["description"] = local_expense["description"]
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
        process_message(token, bot_id, telegram_id, message, update_id=update.get("update_id"))
        return

    data = callback.get("data") or ""
    if bulk := PAY_BULK_ACTION.fullmatch(data):
        telegram_api(token, "answerCallbackQuery", callback_query_id=callback["id"])
        user_id = telegram_store.linked_user(telegram_id)
        year, month_number, category_id, version = bulk.groups()
        if user_id is None or not 1900 <= int(year) <= 2199:
            return
        month = date(int(year), int(month_number), 1)
        category = next((row for row in repos.list_categories(user_id) if row["id"] == int(category_id)), None)
        if category is None:
            telegram_api(token, "sendMessage", chat_id=telegram_id, text="Essa categoria não está na conta vinculada.")
            return
        today = datetime.now(LOCAL_ZONE).date()
        status, rows = telegram_payments.confirm_bulk_paid(user_id, telegram_id, month, category["id"], version, today)
        if status == "paid":
            total = sum((row["amount"] for row in rows), Decimal("0"))
            text = f"✅ {len(rows)} despesa(s) marcada(s) como paga(s).\n\n{category['name']} · {month:%m/%Y}\nTotal: {brl(total)}\nPagamento registrado em {today:%d/%m/%Y}."
        else:
            text = {
                "empty": "Não há mais despesas em aberto nesse grupo.",
                "changed": "A lista mudou. Peça para marcar novamente e confira as despesas antes de confirmar.",
                "missing": "Não consegui validar a conta vinculada.",
            }[status]
        telegram_api(token, "editMessageText", chat_id=telegram_id, message_id=message["message_id"],
                     text=text, reply_markup={"inline_keyboard": []})
        if status == "paid":
            send_main_menu(token, telegram_id, compact=True)
        return

    if pay := PAY_CONFIRM_ACTION.fullmatch(data):
        action, raw_id, version = pay.groups()
        telegram_api(token, "answerCallbackQuery", callback_query_id=callback["id"])
        user_id = telegram_store.linked_user(telegram_id)
        if user_id is None or (action == "confirm") != bool(version):
            return
        if action == "view":
            send_payment_confirmation(token, telegram_id, user_id, int(raw_id))
            return
        status, row = telegram_payments.confirm_paid(
            user_id, telegram_id, int(raw_id), version, datetime.now(LOCAL_ZONE).date(),
        )
        if status == "paid":
            text = f"✅ Despesa marcada como paga.\n\n{row['description']} · {brl(row['amount'])}\nPagamento registrado em {row['paid_date']:%d/%m/%Y}."
            buttons = [[{"text": "Marcar outra despesa", "callback_data": f"expensepay:{row['due_date']:%Y%m}:0"}]]
        else:
            text = {
                "already_paid": "Essa despesa já está marcada como paga.",
                "changed": "A despesa mudou. Abra a lista e confira os dados antes de confirmar.",
                "missing": "Não encontrei essa despesa na conta vinculada.",
            }[status]
            buttons = []
        telegram_api(token, "editMessageText", chat_id=telegram_id, message_id=message["message_id"],
                     text=text, reply_markup={"inline_keyboard": buttons})
        if status == "paid":
            send_main_menu(token, telegram_id, compact=True)
        return
    if data == "category:new":
        user_id = telegram_store.linked_user(telegram_id)
        telegram_api(token, "answerCallbackQuery", callback_query_id=callback["id"])
        ask_category_name(token, telegram_id, user_id)
        return
    account_request = ACCOUNT_PROMPT_ACTION.fullmatch(data)
    account_confirm = ACCOUNT_CONFIRM_ACTION.fullmatch(data)
    if account_request or account_confirm or data == "account:stay":
        telegram_api(token, "answerCallbackQuery", callback_query_id=callback["id"])
        keyboard = {"inline_keyboard": []}
        if data == "account:stay":
            text = "Tudo bem, sua conta continua conectada."
        elif account_request:
            user_id = telegram_store.linked_user(telegram_id)
            text, keyboard = account_prompt(user_id, telegram_id, account_request[1])
        else:
            action, raw_user_id, raw_version = account_confirm.groups()
            signed_out = telegram_store.sign_out(int(raw_user_id), telegram_id, bot_id, int(raw_version))
            if not signed_out:
                text = "Essa confirmação expirou. Se ainda quiser sair ou trocar de usuário, diga isso de novo."
            elif action == "switch":
                link = telegram_link.issue_link(bot_id, telegram_id)
                if link:
                    text = f"Você saiu da conta anterior. {LINK_GUIDANCE}"
                    keyboard = link_keyboard(link)
                else:
                    text = "Você saiu da conta anterior. Diga “oi” para abrir o vínculo."
            else:
                text = "Você saiu da conta no Telegram. Quando quiser voltar, é só dizer “oi”."
        telegram_api(
            token, "editMessageText", chat_id=telegram_id, message_id=message["message_id"],
            text=text, reply_markup=keyboard,
        )
        if data == "account:stay" and telegram_store.linked_user(telegram_id) is not None:
            send_main_menu(token, telegram_id)
        return

    menu_action = MENU_ACTION.fullmatch(callback.get("data") or "")
    if menu_action:
        user_id = telegram_store.linked_user(telegram_id)
        telegram_api(token, "answerCallbackQuery", callback_query_id=callback["id"])
        if user_id is None:
            telegram_api(token, "sendMessage", chat_id=telegram_id, text="Diga “oi” para vincular sua conta primeiro.")
            return
        action, year, month = menu_action.groups()
        if not 1900 <= int(year) <= 2199:
            return
        period = date(int(year), int(month), 1)
        text = CREATE_HELP if action == "create" else summary(user_id, period)
        buttons = report_pdf_keyboard(period) if action == "summary" else None
        telegram_api(token, "sendMessage", chat_id=telegram_id, text=text, reply_markup=buttons)
        if action == "summary":
            telegram_reports.remember(bot_id, telegram_id, user_id, update.get("update_id"), period)
            send_main_menu(token, telegram_id, compact=True, pdf_button=report_pdf_button(period))
        return

    panel_action = EXPENSE_PANEL_ACTION.fullmatch(callback.get("data") or "")
    if panel_action:
        user_id = telegram_store.linked_user(telegram_id)
        telegram_api(token, "answerCallbackQuery", callback_query_id=callback["id"])
        if user_id is None:
            telegram_api(token, "sendMessage", chat_id=telegram_id, text="Diga “oi” para vincular sua conta primeiro.")
            return
        action, year, month, page_text, filter_mode, category_id = panel_action.groups()
        if filter_mode == "x" and action not in {"expenses", "expensepage", "expensepdf", "expensepending", "expensependingpdf"}:
            return
        if not 1900 <= int(year) <= 2199:
            return
        period = date(int(year), int(month), 1)
        if action == "expensepayname":
            ask_payment_name(token, telegram_id, period)
            return
        category = None
        if category_id is not None:
            category = next((row for row in repos.list_categories(user_id) if row["id"] == int(category_id)), None)
            if category is None:
                telegram_api(token, "sendMessage", chat_id=telegram_id, text="Essa categoria não está na sua conta atual.")
                return
        excluded = category if filter_mode == "x" else None
        if excluded is not None:
            category = None
        if action in {"expensepdf", "expensependingpdf"}:
            send_expenses_pdf(
                token, telegram_id, user_id, period, category=category, excluded=excluded,
                pending_only=action == "expensependingpdf",
            )
            return
        if action in {"expensepending", "expensepay"}:
            text, keyboard = pending_panel(
                user_id, period, page=int(page_text or "0"), category=category, excluded=excluded, marking=action == "expensepay",
            )
        else:
            page = int(page_text or "0") if action == "expensepage" else None
            text, keyboard = expense_panel(user_id, period, page=page, category=category, excluded=excluded)
        if action != "expensepay":
            keyboard = report_pdf_keyboard(
                period, category=category, excluded=excluded, pending_only=action == "expensepending", keyboard=keyboard,
            )
        telegram_api(
            token, "editMessageText", chat_id=telegram_id, message_id=message["message_id"],
            text=text, reply_markup=keyboard,
        )
        if action != "expensepay":
            telegram_reports.remember(
                bot_id, telegram_id, user_id, update.get("update_id"), period, category=category, excluded=excluded,
                pending_only=action == "expensepending",
            )
        if action == "expenses":
            send_main_menu(
                token, telegram_id, compact=True,
                pdf_button=report_pdf_button(period, category=category, excluded=excluded),
            )
        return

    field_action = re.fullmatch(r"draftfield:([0-9]{1,10}):(name|amount|purchase|due|installments)", data)
    if field_action:
        user_id = telegram_store.linked_user(telegram_id)
        telegram_api(token, "answerCallbackQuery", callback_query_id=callback["id"])
        if user_id is None:
            telegram_api(token, "sendMessage", chat_id=telegram_id, text="Diga “oi” para vincular sua conta primeiro.")
            return
        draft_id, field = int(field_action[1]), field_action[2]
        draft = telegram_store.get_pending_draft(user_id, telegram_id, bot_id, draft_id)
        if draft is None:
            telegram_api(token, "sendMessage", chat_id=telegram_id, text="Essa prévia não está mais em aberto.")
        elif field == "installments" and draft["expense"].get("payment_id"):
            telegram_api(token, "sendMessage", chat_id=telegram_id,
                         text="Para alterar parcelas de uma compra já cadastrada, use a tela Despesas.")
        else:
            send_field_prompt(token, telegram_id, draft_id, field)
        return

    category_action = re.fullmatch(r"(cats|cat):([0-9]{1,10}):([0-9]{1,10})", callback.get("data") or "")
    if category_action:
        user_id = telegram_store.linked_user(telegram_id)
        telegram_api(token, "answerCallbackQuery", callback_query_id=callback["id"])
        if user_id is None:
            telegram_api(token, "sendMessage", chat_id=telegram_id, text="Diga “oi” para vincular sua conta primeiro.")
            return
        action, raw_draft_id, raw_value = category_action.groups()
        draft_id, value = int(raw_draft_id), int(raw_value)
        draft = telegram_store.get_pending_draft(user_id, telegram_id, bot_id, draft_id)
        if draft is None:
            telegram_api(token, "sendMessage", chat_id=telegram_id, text="Essa prévia não está mais em aberto.")
            return
        if action == "cats":
            send_category_picker(token, telegram_id, user_id, draft_id, value)
            return
        category = next((row for row in repos.list_categories(user_id) if row["id"] == value), None)
        if category is None:
            send_category_picker(token, telegram_id, user_id, draft_id)
            return
        update_id = update.get("update_id")
        if type(update_id) is not int or update_id <= 0:
            return
        expense = draft["expense"]
        updated = dict(expense)
        set_expense_category(updated, category)
        if updated == expense:
            telegram_api(token, "sendMessage", chat_id=telegram_id, text="Essa categoria já está selecionada na prévia.")
            return
        if updated.get("payment_id"):
            updated["edit_changed"] = True
        result = telegram_store.replace_draft(user_id, telegram_id, bot_id, -update_id, draft_id, updated)
        if result:
            send_draft(token, telegram_id, result)
        else:
            telegram_api(token, "sendMessage", chat_id=telegram_id, text="Essa prévia foi alterada ou expirou.")
        return

    card = re.fullmatch(r"cardmenu:([0-9]{1,10})", callback.get("data") or "")
    if card:
        user_id = telegram_store.linked_user(telegram_id)
        if user_id is None:
            telegram_api(token, "answerCallbackQuery", callback_query_id=callback["id"],
                         text="Vincule sua conta para consultar seus cartões.")
            return
        category = next((row for row in repos.list_categories(user_id)
                         if row["id"] == int(card[1])), None)
        if category is None:
            telegram_api(token, "answerCallbackQuery", callback_query_id=callback["id"],
                         text="Esse cartão não está disponível na sua conta.")
            return
        month = datetime.now(LOCAL_ZONE).date().replace(day=1)
        text, buttons = expense_panel(user_id, month, category=category)
        telegram_api(token, "answerCallbackQuery", callback_query_id=callback["id"])
        telegram_api(token, "sendMessage", chat_id=telegram_id, text=text, reply_markup=buttons)
        send_main_menu(token, telegram_id)
        return

    match = re.fullmatch(r"(save|cancel|edit|editcat):([0-9]{1,10})", callback.get("data") or "")
    user_id = telegram_store.linked_user(telegram_id)
    if not match or user_id is None:
        telegram_api(token, "answerCallbackQuery", callback_query_id=callback["id"])
        return

    action, raw_id = match.groups()
    if action in {"edit", "editcat"}:
        update_id = update.get("update_id")
        if type(update_id) is not int or update_id <= 0:
            return
        draft = telegram_store.open_payment_for_edit(
            user_id, telegram_id, bot_id, update_id, int(raw_id),
        )
        telegram_api(token, "answerCallbackQuery", callback_query_id=callback["id"])
        if draft:
            show_edit_selection(token, telegram_id, user_id, draft, choose_category=action == "editcat")
        else:
            telegram_api(token, "sendMessage", chat_id=telegram_id, text="Essa despesa não foi encontrada.")
        return
    result, receipt = telegram_store.resolve_draft(
        user_id, telegram_id, bot_id, int(raw_id), confirm=action == "save",
    )
    if result in {"already_saved", "already_cancelled"}:
        telegram_api(token, "answerCallbackQuery", callback_query_id=callback["id"], text=DRAFT_RESULTS[result])
        return
    telegram_api(token, "answerCallbackQuery", callback_query_id=callback["id"])
    text = DRAFT_RESULTS[result]
    buttons = []
    if receipt:
        due = receipt["due_date"]
        if total := receipt.get("category_installments"):
            scope = f"Categoria salva nas {total} parcelas da compra."
        elif (receipt["installments"] or 1) > 1:
            scope = "Alterações salvas na parcela selecionada."
        else:
            scope = "Alterações salvas."
        text = (
            f"{scope}\n\n{receipt['description']} · {brl(receipt['amount'])}\n"
            f"Categoria: {receipt['category']}\nVencimento: {due:%d/%m/%Y}"
        )
        url = f"{telegram_link.app_base_url()}/despesas?month={due.month}&year={due.year}#expense-{receipt['id']}"
        buttons.append([{"text": f"Abrir despesa de {due:%m/%Y}", "url": url}])
    telegram_api(
        token, "editMessageText", chat_id=telegram_id, message_id=message["message_id"],
        text=text, reply_markup={"inline_keyboard": buttons},
    )
    if result in {"saved", "updated", "cancelled"}:
        send_main_menu(token, telegram_id, compact=True)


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
