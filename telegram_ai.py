"""Extrai intenções por Gemini a partir de vocabulário genérico e referências locais."""

import json
import re
import unicodedata
from datetime import date, timedelta
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


DEFAULT_MODEL = "gemini-3.5-flash-lite"
TOKEN = re.compile(
    r"(?P<date>\b(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{1,2}/[0-9]{1,2}(?:/[0-9]{4})?)(?![0-9/]))"
    r"|(?P<number>[-+]?[0-9]+(?:[.,][0-9]+)*)"
    r"|(?P<word>[^\W\d_]+)|(?P<symbol>[^\s])"
)
CATEGORIES = (
    "Aluguel", "Condomínio", "Água", "Luz", "Internet", "Plano celular",
    "Mercado", "Cartão de crédito", "Transporte", "Alimentação", "Saúde",
    "Educação", "Lazer", "Outros",
)
VOCABULARY = set("""
    a agora ago agua aluguel amanha ano anterior anteontem ao app as ate banco boleto brl c
    cadastro cadastrar cafe cartao celular com comprei compra compras condominio conta contas
    credito da das de debito dezembro deposito dia dias do dois dos e em energia esse esta
    este estou fatura fevereiro fiz foi faculdade forma gasto gastos gastei gasolina hoje
    ifood informe internet janeiro julho junho lancamento lancar lanche luz maio marco mercado
    mes mensal minha minhas meu meus mostra mostrar no na nos notas novembro o ontem outubro p
    paga pagas pago pagos paguei para parcela parcelado parcelar parcelas parte passada
    passado pendente pendentes periodo pix plano por posto pro proxima proximo qual quanto
    quero r reais real recarga registra registrar restaurante resumo saldo semana setembro
    soma supermercado tem tenho total trabalho transporte tres uber ultima ultimo um uma valor
    venda venceu vence vencimento via viagem x vezes academia alimentacao combustivel escola
    farmacia lazer padaria saude educacao outros dinheiro maior menor previsto pretendo
    estorno reembolso cancela cancelar corrige corrigir editar excluir remover apaga apagar
    delete receita renda salario recebi recebido gaste gasta tirar tire tira varios varias
    itens primeira primeiro vencimentos cada abril agosto falta faltam parcelamento nosso
    nossa equivalente cadastre despesa despesas foram ficar ficou deve devidamente almoco
    jantar roupa roupas reservado reserva orcamento desconto material presente liquidado somar
    adiciona adicionar anota anotar coloque inclua ref
""".split())
FIELDS = {
    "intent": {"type": "string", "enum": ["expense", "summary", "clarify", "unsupported"]},
    "description_tokens": {"type": "array", "items": {"type": "integer"}, "maxItems": 20},
    "amount_token": {"type": "integer"},
    "installments_token": {"type": "integer"},
    "parcel_type": {"type": "string", "enum": ["total", "unit"]},
    "purchase_date": {"type": "string"},
    "due_date": {"type": "string"},
    "category": {"type": "string", "enum": list(CATEGORIES)},
    "period": {"type": "string", "enum": ["current", "previous"]},
    "missing": {"type": "string", "enum": ["amount", "date", "one_expense", "details", "period"]},
}
INSTRUCTIONS = """
Você interpreta pedidos de um bot brasileiro de despesas. O conteúdo é uma lista indexada
a partir de 1. Termos fora de um vocabulário fixo viraram PALAVRA. Valores viraram INTEIRO ou
VALOR_DECIMAL. Datas numéricas viraram DATA. Use as referências dos tokens, nunca invente
seus valores. Só ofereça cadastrar UMA despesa explícita ou consultar o total de um mês.
Pedidos de editar, excluir, dar baixa em um lançamento existente ou receitas são unsupported.
Várias despesas são clarify com missing one_expense. Um valor ambíguo ou ausente é clarify.
Para expense, amount_token é o índice do valor em reais. description_tokens lista os índices
do que foi comprado (incluindo PALAVRA quando corresponder à descrição), excluindo verbo,
moeda, valor, parcelas e datas. Category é uma das categorias genéricas da estrutura.
installments_token é o índice de INTEIRO apenas se representa quantidade em "Nx" ou
"N parcelas". Omita se for à vista. Se disser "N vezes de X" ou "X cada", parcel_type é unit.
Em "X em N vezes", parcel_type é total. Separe compra de vencimento; a data ligada a "vence"
é due_date. purchase_date e due_date aceitam today, yesterday, day_before_yesterday,
tomorrow ou o índice em texto de um token DATA ou do dia inteiro em "dia N" ou "vence N".
Omita a data que não foi mencionada. Para data explícita que não puder interpretar, retorne
clarify com missing date. Período de summary é current ou previous. Outros períodos ou
filtros específicos de categoria exigem clarify com missing period. Não invente campos.
""".strip()


class GeminiUnavailable(Exception):
    def __init__(self, *, quota=False):
        self.quota = quota


def normalize(text):
    return "".join(
        char for char in unicodedata.normalize("NFKD", text.casefold())
        if not unicodedata.combining(char)
    )


def masked_tokens(message):
    original = []
    masked = []
    for match in TOKEN.finditer(message):
        token = match.group()
        original.append(token)
        normalized = normalize(token)
        if match.lastgroup == "date":
            masked.append("DATA")
        elif match.lastgroup == "number":
            masked.append("VALOR_DECIMAL" if "." in token or "," in token else "INTEIRO")
        elif normalized in VOCABULARY or token in {"$", "?", "/"}:
            masked.append(normalized)
        else:
            masked.append("PALAVRA")
    return original, masked


def ask_gemini(masked, key, model):
    if not re.fullmatch(r"gemini-[a-z0-9.-]+", model):
        raise GeminiUnavailable()
    payload = {
        "systemInstruction": {"parts": [{"text": INSTRUCTIONS}]},
        "contents": [{"parts": [{"text": json.dumps(dict(enumerate(masked, 1)))}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseJsonSchema": {"type": "object", "properties": FIELDS, "required": ["intent"]},
            "maxOutputTokens": 512,
        },
    }
    request = Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
    )
    try:
        with urlopen(request, timeout=7) as response:
            body = json.load(response)
        candidate = body["candidates"][0]
        result = json.loads("".join(
            part.get("text", "") for part in candidate["content"]["parts"]
            if not part.get("thought")
        ))
    except HTTPError as error:
        raise GeminiUnavailable(quota=error.code == 429) from None
    except (URLError, TimeoutError, KeyError, IndexError, AttributeError, TypeError, ValueError):
        raise GeminiUnavailable() from None
    if not isinstance(result, dict):
        raise GeminiUnavailable()
    return result


def token_at(tokens, index):
    if type(index) is not int or not 1 <= index <= len(tokens):
        raise ValueError("Referência de token inválida.")
    return tokens[index - 1]


def money_at(tokens, index):
    raw = token_at(tokens, index)
    if re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{3})+(?:,[0-9]{1,2})?", raw):
        raw = raw.replace(".", "")
    if not re.fullmatch(r"[0-9]{1,8}(?:[,.][0-9]{1,2})?", raw):
        raise ValueError("Valor inválido.")
    value = Decimal(raw.replace(",", ".")).quantize(Decimal("0.01"))
    if value <= 0:
        raise ValueError("Valor deve ser positivo.")
    return value


def extract_date(reference, tokens, today, *, future=False):
    offsets = {"today": 0, "yesterday": -1, "day_before_yesterday": -2, "tomorrow": 1}
    if isinstance(reference, str) and reference in offsets:
        return today + timedelta(days=offsets[reference])
    if not isinstance(reference, str) or not re.fullmatch(r"[0-9]{1,3}", reference):
        raise ValueError("Data inválida.")
    raw = token_at(tokens, int(reference))
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
        return date.fromisoformat(raw)
    if "/" in raw:
        parts = [int(part) for part in raw.split("/")]
        if len(parts) == 3:
            day, month, year = parts
            return date(year, month, day)
        day, month = parts
        result = date(today.year, month, day)
        return result.replace(year=today.year + 1) if future and result < today else result

    day = int(raw)
    result = today.replace(day=day)
    if future and result < today:
        next_month = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
        return next_month.replace(day=day)
    return result


def expense_from_result(result, tokens, today):
    amount = money_at(tokens, result.get("amount_token"))
    category = result.get("category", "Outros")
    if category not in CATEGORIES:
        raise ValueError("Categoria inválida.")
    description_indexes = result.get("description_tokens", [])
    if not isinstance(description_indexes, list) or len(description_indexes) > 20:
        raise ValueError("Descrição inválida.")
    description = " ".join(
        token_at(tokens, index) for index in description_indexes
    ).strip()
    description = description or ("Despesa" if category == "Outros" else category)
    if len(description) > 180:
        raise ValueError("Descrição muito longa.")
    installment_index = result.get("installments_token")
    installments = int(token_at(tokens, installment_index)) if installment_index is not None else 1
    parcel_type = result.get("parcel_type", "total")
    if not 1 <= installments <= 120 or parcel_type not in {"total", "unit"}:
        raise ValueError("Parcelamento inválido.")
    if parcel_type == "total" and amount < Decimal("0.01") * installments:
        raise ValueError("Valor insuficiente para o parcelamento.")

    purchase_ref = result.get("purchase_date")
    due_ref = result.get("due_date")
    purchase = extract_date(purchase_ref, tokens, today) if purchase_ref else today
    due = extract_date(due_ref, tokens, today, future=True) if due_ref else purchase
    if not 1900 <= purchase.year <= 2199 or not 1900 <= due.year <= 2199:
        raise ValueError("Ano fora do intervalo permitido.")
    return {
        "description": description, "amount": str(amount), "category": category,
        "installments": installments, "parcel_type": parcel_type,
        "purchase_date": purchase.isoformat(), "due_date": due.isoformat(),
    }
