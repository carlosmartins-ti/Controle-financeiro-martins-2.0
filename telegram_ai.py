"""Extrai intenções por Gemini a partir de vocabulário genérico e referências locais."""

import json
import re
import unicodedata
from datetime import date, timedelta
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


DEFAULT_MODEL = "gemini-3.5-flash-lite"
MONTH_NAMES = (
    "janeiro", "fevereiro", "marco", "abril", "maio", "junho",
    "julho", "agosto", "setembro", "outubro", "novembro", "dezembro",
)
DATE_MONTHS = (*MONTH_NAMES, *(name[:3] for name in MONTH_NAMES))
MONTH_WORD = "|".join(dict.fromkeys(DATE_MONTHS)).replace("marco", "mar[cç]o", 1)
DATE_PATTERN = (
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}|"
    r"[0-9]{1,2}/[0-9]{1,2}(?:/(?:[0-9]{4}|[0-9]{2}))?|"
    rf"[0-9]{{1,2}} (?:de )?(?:{MONTH_WORD})(?: (?:[0-9]{{4}}|de (?:[0-9]{{4}}|[0-9]{{2}}))(?![0-9/]))?"
)
NUMBER_PATTERN = r"[-+]?[0-9]+(?:[.,][0-9]+)*"
MARKED_MONEY = re.compile(
    rf"r\$\s*{NUMBER_PATTERN}|\b{NUMBER_PATTERN}\s*(?:reais?|brl)\b",
    re.IGNORECASE,
)
NAME_PREFIX = re.compile(
    r"^(?:(?:oi|ol[aá])[,! ]+)?(?:(?:eu\s+)?(?:gastei|paguei|comprei|foi|deu)\b[,: ]*|"
    r"(?:anota|lan[cç]a|registra)(?:\s+(?:uma|a)\s+despesa)?[,: ]*)",
    re.IGNORECASE,
)
PAYMENT_DETAILS = re.compile(
    r"\b(?:cart[aã]o|categoria|venc(?:e|imento)?|data (?:da )?compra|compra em|"
    r"paguei no pix|no pix|via pix|via boleto|[aà] vista|(?:em\s+)?[0-9]+\s*(?:x|vezes|parcelas?)|"
    r"hoje|ontem|anteontem|amanh[aã])\b",
    re.IGNORECASE,
)
EXPLICIT_NAME = re.compile(r"(?:^|[\s,;])(?:nome(?: da despesa)?|descri[cç][aã]o)\s*:\s*(\S.*)$", re.IGNORECASE)
GENERIC_NAMES = {
    "despesa", "gasto", "compra", "pagamento", "outros", "cartao",
    "cartao de credito", "cartao de debito", "credito", "pix",
}
TOKEN = re.compile(
    rf"(?P<date>\b(?:{DATE_PATTERN})(?![\w/]))"
    rf"|(?P<number>{NUMBER_PATTERN})"
    r"|(?P<word>[^\W\d_]+)|(?P<symbol>[^\s])",
    re.IGNORECASE,
)
QUICK_EXPENSE = re.compile(
    rf"(?:r\$\s*)?(?P<amount>{NUMBER_PATTERN})(?:\s*(?:real|reais|brl)\b)?"
    r"(?:[,:;]?\s+(?P<details>[^\n]+))?",
    re.IGNORECASE,
)
DATE_LABEL = r"venc(?:imento|e)?|data\s+(?:da\s+)?compra|comprad[oa]\s+em|compra(?:\s+em)?"
LABELED_DATE = rf"(?:[0-9]{{1,2}}/[0-9]{{4}}(?![0-9/])|{DATE_PATTERN})(?![\w/])"
DATE_FIELD = re.compile(
    rf"\b(?P<label>{DATE_LABEL})\b\.?\s*[:=]?\s*(?:dia\s+)?(?P<date>{LABELED_DATE})"
    rf"|\b(?P<reverse_date>{LABELED_DATE})\s+(?:e\s+a\s+)?(?P<reverse_label>{DATE_LABEL})\b",
    re.IGNORECASE,
)
MONTH_WITHOUT_DAY = re.compile(r"(?:0?[1-9]|1[0-2])/[0-9]{4}")
SHORT_DATE = re.compile(r"(?P<day>[0-9]{1,2})/(?P<month>[0-9]{1,2})")
CARD_FIELD = re.compile(r"\s+(?:(?:no|pelo|com|via) )?cart[aã]o\s+(.+)$", re.IGNORECASE)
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
    paga pagar pagas pago pagos paguei pagou marcar marque marca baixa baixar algumas nao pra aberto aberta abertas abertos resta restam quitar quitado quitadas faltando para parcela parcelado parcelar parcelas parte passada
    sem exceto tirando considerar incluir desconsiderar passado pendente pendentes periodo pix plano por posto pro proxima proximo qual quanto
    quero r reais real recarga registra registrar restaurante resumo saldo semana setembro
    soma supermercado tem tenho total trabalho transporte tres uber ultima ultimo um uma valor
    venda venceu vence vencimento via viagem x vezes academia alimentacao combustivel escola
    farmacia lazer padaria saude educacao outros dinheiro maior menor previsto pretendo
    estorno reembolso cancela cancelar corrige corrigir editar excluir remover apaga apagar
    delete receita renda salario recebi recebido gaste gasta tirar tire tira varios varias
    itens primeira primeiro vencimentos cada abril agosto falta faltam parcelamento nosso
    nossa equivalente cadastre despesa despesas foram ficar ficou deve devidamente almoco
    jantar roupa roupas reservado reserva orcamento desconto material presente liquidado somar
    adiciona adicionar anota anotar coloque inclua ref data venc preciso gostaria queria consultar
    altera alterar ajusta ajustar categoria descricao descrever era errei muda mudar troca trocar
    verdade vista sera ser corrija correcao listar liste lista editar editada registradas todas todos
    busca buscar procure procurar nome dever deve deveria como opcoes opcao ajuda menu consigo fazer funciona voce ola oi
    consulta consultar consulte ver bancario consegue pode podemos mostrar serve obrigado obrigada valeu agradeco conversar
    sair deslogar desconectar usuario logout entrar outra conta
    ponto virgula traco hifen letra caractere trecho final inicio substituir substitui somente apenas
""".split())
FIELDS = {
    "intent": {"type": "string", "enum": ["expense", "summary", "list_expenses", "edit_expenses", "search_expenses", "pending_expenses", "mark_paid", "expense_pdf", "revise",
         "help", "greeting", "thanks", "create_help", "logout", "switch_account", "clarify", "unsupported"]},
    "description_tokens": {"type": "array", "items": {"type": "integer"}, "maxItems": 20},
    "mark_all": {"type": "boolean"},
    "payment_tokens": {"type": "array", "items": {"type": "integer"}, "maxItems": 20},
    "search_tokens": {"type": "array", "items": {"type": "integer"}, "maxItems": 20},
    "exclude_category_tokens": {"type": "array", "items": {"type": "integer"}, "maxItems": 20},
    "category_tokens": {"type": "array", "items": {"type": "integer"}, "maxItems": 20},
    "single_payment": {"type": "boolean"},
    "pending_total_only": {"type": "boolean"},
    "search_pending_only": {"type": "boolean"},
    "amount_token": {"type": "integer"},
    "installments_token": {"type": "integer"},
    "parcel_type": {"type": "string", "enum": ["total", "unit"]},
    "purchase_date": {"type": "string"},
    "due_date": {"type": "string"},
    "category": {"type": "string", "enum": list(CATEGORIES)},
    "period": {"type": "string", "enum": ["current", "previous", "next", "explicit"]},
    "missing": {"type": "string", "enum": ["amount", "date", "one_expense", "details", "period", "scope"]},
}
INSTRUCTIONS = """
Você interpreta pedidos de um bot brasileiro de despesas. O conteúdo é uma lista indexada
a partir de 1. Termos fora de um vocabulário fixo viraram PALAVRA. Valores viraram INTEIRO ou
VALOR_DECIMAL. Datas numéricas e datas como “7 de jan” viraram DATA. Use as referências dos tokens, nunca invente
seus valores. Identifique primeiro o que a pessoa quer fazer nesta mensagem.
“Sair do bot”, “quero sair” e “desconectar minha conta” usam logout. “Trocar usuário”
ou “entrar com outra conta” usam switch_account. Esses pedidos são sobre o acesso ao bot,
mesmo com prévia aberta. “Sair da edição” ou “sair da lista” não são pedidos de logout.
Use help para perguntas sobre opções ou o que o bot consegue fazer, mesmo se houver
prévia aberta. “O que tem de opções?” e “como funciona?” são help. Saudação sem pedido
é greeting e agradecimento sem pedido é thanks. Quando uma saudação acompanha um
pedido, classifique o pedido. “Quero anotar uma despesa”, sem valor ou item, é create_help.
“Ver todas as despesas” usa list_expenses. “Quero editar despesas” usa edit_expenses.
Quando pedirem despesas por nome ou um trecho da descrição, use search_expenses e
search_tokens com a referência somente do trecho a procurar. Pessoas, lojas ou itens
podem estar marcados como PALAVRA. Exemplo: “preciso ver despesas com o nome de
PALAVRA” é search_expenses. Não descarte o filtro. Omitir period busca em todos os meses. Se
disserem um mês ou ano, indique period somente se o mês de referência estiver definido.
“Me dá um resumo”, “quanto gastei?” e “como está meu mês?” usam summary. Pedidos de PDF usam
expense_pdf. Em summary, list_expenses, edit_expenses e expense_pdf, também preserve o cartão
ou a categoria mencionada em category_tokens, sem incluir preposições nem o mês. O nome
pode aparecer sozinho, antes ou depois do pedido. Referencie PALAVRA quando for parte
do nome de uma categoria ou cartão cadastrado pelo usuário, incluindo apelidos e os nomes
de bancos mascarados. “Consulta despesas cartão PALAVRA” é list_expenses, não uma busca pela descrição.
Se nenhum mês for mencionado, use period current.
Em consultas, “sem”, “exceto” ou “sem considerar” um cartão ou categoria significa excluir
essa categoria do resultado. Use exclude_category_tokens com os índices do nome e não
category_tokens. “Resumo de despesas sem a categoria de cartão PALAVRA” usa summary
com exclude_category_tokens. Esse filtro não altera as despesas cadastradas.
Para consultar contas não pagas, interprete gírias, abreviações e erros de digitação pelo contexto.
Se a consulta combinar um trecho do nome da despesa (pessoa, item ou loja) e situação em aberto,
use search_expenses com search_pending_only true. Em search_tokens, inclua só o trecho do nome.
“Em aberta”, “em abertas”, “pendentes” e “não pagas” indicam a situação, mesmo antes do nome.
Exemplos: “quero as despesas em abertas do PALAVRA” e “qual valor da despesa do PALAVRA em aberta”.
Em ambos, use somente PALAVRA no filtro de nome. Sem indicação de mês, consulte todos os meses.
Para consultar contas em aberto em geral ou de um cartão ou categoria, use pending_expenses.
“O que falta para eu paga”, “me diz o que ainda tenho que quitar” e “quais contas seguem em aberto” pedem a lista.
“Quanto resta quitar?” pede o total: use pending_total_only true só quando a pergunta pedir um valor.
Se houver cartão ou categoria, use category_tokens com os índices do nome completo, incluindo PALAVRA
para nomes mascarados. Não descarte filtros. Para pendências, preserve o mês pedido no campo period
e use clarify com missing scope para intervalos de dias, várias datas, contas vencidas ou outros filtros não mensais.
Uma pergunta sobre o que falta pagar é consulta, mesmo com prévia aberta. Para registrar que
uma despesa existente foi paga, use mark_paid. Indique payment_tokens com o nome da despesa,
sem verbo, artigo inicial ou mês. Ex.: “marcar PALAVRA como paga”. Se a pessoa pedir para marcar
algumas despesas sem dizer quais, use mark_paid e omita payment_tokens. Quando indicar um
cartão ou categoria, inclua category_tokens com os índices do nome registrado pelo usuário.
Use mark_all true apenas se a pessoa pedir explicitamente todas as despesas daquele grupo.
Nesses pedidos a categoria é um filtro, não o nome de uma despesa. Abrange apenas as despesas
em aberto do mês. O mês indicado é o
período da despesa. O bot apresenta uma confirmação. Para uma compra nova com valor e item,
use expense. Não trate pedidos negados como mark_paid. Exclusão, cadastrar receitas e executar
transferências ou pagamentos bancários são unsupported.
Com prévia aberta, trate como revise apenas correções: “na verdade foi X”, “muda a
categoria para X”, “vencimento dia X” ou “corrige para 3x”. Se não houver prévia aberta,
pedidos gerais para editar algo já salvo usam edit_expenses; instruções específicas de
correção podem usar revise para o app orientar a seleção. Uma compra nova completa é
expense, ainda que exista uma prévia aberta. Use clarify apenas quando faltar informação
para o pedido que a pessoa fez.
Em revise, devolva SOMENTE os campos efetivamente solicitados, sem sugerir mais mudanças.
“Nome da despesa, deve ser X” é revise e só altera description_tokens, preenchidos com X.
“Valor X e vence dia Y” pede as duas mudanças na mesma prévia. Não misture o valor com o dia.
“Comprei ontem” em resposta à prévia corrige purchase_date; “vence amanhã” corrige due_date.
Com prévia aberta, “compra DATA vencimento DATA” altera as duas datas na mesma prévia.
Se uma correção textual parcial não puder ser representada pelos campos disponíveis,
use clarify com missing details. Não transforme a instrução em nome da despesa.
category_tokens são os índices do nome completo da categoria mencionada (inclusive
PALAVRA para nomes de bancos ou categorias próprias); não devolva dados da prévia.
Para mudar para à vista, use single_payment true. Uma anotação de compra completa
sem sinais de correção continua sendo expense, mesmo quando já existe uma prévia.
Use clarify com missing one_expense somente se houver mais de uma compra, não por haver
data da compra, vencimento ou número de parcelas. Uma única compra pode conter os três.
Numa anotação como “INTEIRO reais PALAVRA cartao PALAVRA venc DATA data compra DATA”,
o primeiro token é o valor e os dois tokens DATA pertencem à mesma compra.
Em “INTEIRO PALAVRA” (preço seguido do item), trate o inteiro como valor em reais.
Se o valor foi informado e falta o item, use missing details; se falta o valor, missing amount.
Para expense, amount_token é o índice do valor em reais. description_tokens lista os índices
do que foi comprado (incluindo PALAVRA quando corresponder à descrição), excluindo verbo,
moeda, valor, parcelas, cartão, banco e datas. Inclua marca, loja ou finalidade quando explícitas. A descrição é o item que a pessoa comprou, mesmo que apareça antes do valor. Em “PALAVRA INTEIRO reais cartao PALAVRA venc DATA”, o primeiro PALAVRA é o item. Não use o nome da categoria como descrição. Category é uma das categorias genéricas da estrutura.
installments_token é o índice de INTEIRO apenas se representa quantidade em "Nx" ou
"N parcelas". Omita se for à vista. Se disser "N vezes de X" ou "X cada", parcel_type é unit.
Em "X em N vezes", parcel_type é total. Separe compra de vencimento; a data ligada a "vence", "venc" ou "vencimento"
é due_date. purchase_date e due_date aceitam today, yesterday, day_before_yesterday,
tomorrow ou o índice em texto de um token DATA ou do dia inteiro em "dia N" ou "vence N".
Omita a data que não foi mencionada. Para data explícita que não puder interpretar, retorne
clarify com missing date.
Para summary, list_expenses, edit_expenses, expense_pdf e pending_expenses, use period current, previous, next ou explicit. Se o
usuário indicar um mês pelo nome ou por DATA, use explicit: o mês e o ano são lidos localmente.
“Preciso ver o resumo de dezembro” é summary com period explicit. Para dias, semanas,
intervalos ou filtros sem suporte, use clarify com missing scope. Não invente campos.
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


def expense_item_from_message(message):
    """Recupera o item localmente quando o Gemini não consegue identificar o texto mascarado."""
    money = list(MARKED_MONEY.finditer(message))
    if not money:
        # Sem "R$" ou "reais", só separe quando não houver outro número concorrente.
        money = list(re.finditer(NUMBER_PATTERN, message))
    if len(money) != 1:
        return ""
    amount = money[0]
    before = NAME_PREFIX.sub("", message[:amount.start()]).strip(" ,:;.-")
    before = re.sub(r"\s+(?:por|de|no valor de)$", "", before, flags=re.IGNORECASE)
    if PAYMENT_DETAILS.match(before):
        before = ""
    else:
        card = CARD_FIELD.search(before)
        if card:
            before = before[:card.start()].rstrip(" ,;.-")
    after = re.split(PAYMENT_DETAILS, message[amount.end():], maxsplit=1)[0].strip(" ,:;.-")
    after = re.sub(r"^(?:com|de)\s+", "", after, flags=re.IGNORECASE)
    after = re.sub(r"(?:^|\s+)(?:no|na|pelo|pela|com|via|em)$", "", after, flags=re.IGNORECASE)
    if before and re.match(r"^(?:no|na|em)\s+\S", after, flags=re.IGNORECASE):
        return f"{before} {after}"
    return before or after


def suggested_expense_name(message, description, category):
    explicit = EXPLICIT_NAME.search(message)
    if explicit:
        name = explicit[1].strip()
        if len(name) > 180:
            raise ValueError("Use um nome de até 180 caracteres para a despesa.")
        return name

    name_text = DATE_FIELD.sub(" ", message).strip(" ,;.")
    if name_text != message:
        name_text = re.sub(r"\s+e$", "", name_text, flags=re.IGNORECASE)
    candidate = expense_item_from_message(name_text)
    if normalize(candidate) in GENERIC_NAMES:
        candidate = ""
    description = " ".join(description.split()).strip(" ,:;.-")
    desc_key = normalize(description)
    category_key = normalize(category)
    refers_to_card = (
        bool(desc_key) and category_key.startswith("cartao")
        and re.search(rf"\b{re.escape(desc_key)}\b", category_key) is not None
    )
    if candidate and (
        not desc_key or desc_key in GENERIC_NAMES or refers_to_card or desc_key == category_key
        or re.search(rf"\b{re.escape(desc_key)}\b", normalize(candidate))
    ):
        description = candidate
    if not description or normalize(description) in GENERIC_NAMES or (refers_to_card and not candidate):
        raise ValueError("O que você comprou? Diga o item para eu dar um nome à despesa.")

    description = re.sub(r"\btenis\b", "tênis", description, flags=re.IGNORECASE)
    description = re.sub(r"\b(uber|shopee|amazon)\b", lambda match: match[0].capitalize(), description, flags=re.IGNORECASE)
    key = normalize(description)
    if re.match(r"^uber(?:\s|$)", key):
        description = f"Corrida de {description}"
    elif re.match(r"^(?:no |na )?(?:mercado|supermercado)(?:\s|$)", key):
        if not key.startswith(("no ", "na ")):
            description = f"no {description}"
        description = f"Compras {description}"
    elif re.match(r"^(?:tenis|celular|camisa|carregador|notebook|fone|perfume|caderno|bolsa)(?:\s|$)", key):
        description = f"Compra de {description[:1].lower()}{description[1:]}"
    elif re.match(r"^(?:na )?(?:shopee|amazon)(?:\s|$)", key):
        description = f"Compra {'na ' if not key.startswith('na ') else ''}{description}"

    return (description[:1].upper() + description[1:])[:180].rstrip()


def ask_gemini(masked, key, model, *, has_draft=False):
    if not re.fullmatch(r"gemini-[a-z0-9.-]+", model):
        raise GeminiUnavailable()
    payload = {
        "systemInstruction": {"parts": [{"text": INSTRUCTIONS}]},
        "contents": [{"parts": [{"text": json.dumps({
            "previa_aberta": has_draft, "mensagem": dict(enumerate(masked, 1)),
        })}]}],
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
    named_date = re.fullmatch(
        rf"([0-9]{{1,2}}) (?:de )?({MONTH_WORD})(?: (?:de )?([0-9]{{2}}|[0-9]{{4}}))?",
        normalize(raw),
    )
    if named_date or "/" in raw:
        if named_date:
            day, month_name, year_text = named_date.groups()
            month = next(index for index, name in enumerate(MONTH_NAMES, 1) if name.startswith(month_name))
        else:
            day, month, *year_parts = raw.split("/")
            month = int(month)
            year_text = year_parts[0] if year_parts else None
        year = int(year_text) if year_text else today.year
        if year_text and len(year_text) == 2:
            year += 2000
        result = date(year, month, int(day))
        if not year_text and future and result < today:
            return result.replace(year=year + 1)
        return result

    day = int(raw)
    result = today.replace(day=day)
    if future and result < today:
        next_month = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
        return next_month.replace(day=day)
    return result


def expense_date_fields(message):
    """Return explicitly labeled dates, preserving which date belongs to each field."""
    dates = {}
    for match in DATE_FIELD.finditer(message):
        label = match["label"] or match["reverse_label"]
        key = "due_date" if label.casefold().startswith("venc") else "purchase_date"
        raw = match["date"] or match["reverse_date"]
        if key in dates:
            raise ValueError("Informe apenas uma data de compra e um vencimento.")
        dates[key] = raw
    return dates


def resolve_expense_dates(fields, today, *, purchase_date=None):
    dates = {}
    for key in ("purchase_date", "due_date"):
        if key not in fields:
            continue
        raw = fields[key]
        is_due = key == "due_date"
        label = "vencimento" if is_due else "compra"
        if MONTH_WITHOUT_DAY.fullmatch(raw):
            raise ValueError(f"Qual é o dia do {label} em {raw}? Use DD/MM/AAAA.")
        reference = (dates.get("purchase_date") or purchase_date or today) if is_due else today
        try:
            if match := SHORT_DATE.fullmatch(raw):
                month_day = (int(match["month"]), int(match["day"]))
                reference_day = (reference.month, reference.day)
                year = reference.year
                if is_due and month_day < reference_day:
                    year += 1
                elif not is_due and month_day > reference_day:
                    year -= 1
                value = date(year, *month_day)
            else:
                value = extract_date("1", [raw], reference, future=is_due)
            if not 1900 <= value.year <= 2199:
                raise ValueError
        except ValueError:
            raise ValueError(f"A data de {label} ({raw}) não é válida. Confira e envie novamente.") from None
        dates[key] = value

    purchase = dates.get("purchase_date", purchase_date)
    if purchase and "due_date" in dates and dates["due_date"] < purchase:
        raise ValueError("O vencimento informado é anterior à compra. Confira as datas.")
    return dates


def quick_expense(message, today):
    """Lê anotações simples com valor explícito, item e datas rotuladas."""
    marked = list(MARKED_MONEY.finditer(message))
    if len(marked) == 1:
        amount = marked[0]
        before = NAME_PREFIX.sub("", message[:amount.start()]).strip(" ,:;.-")
        before = re.sub(r"\s+(?:no valor de|por)$", "", before, flags=re.IGNORECASE)
        # Uma descrição antes do valor pode ser movida para o formato já interpretado.
        if before and re.fullmatch(r"[\wÀ-ÿ -]+", before) and not re.search(
            r"\d|\b(?:cartao|categoria|quanto|editar|mudar|corrigir|trocar|venc|vence|vencimento|recebi|salario|reembolso|estorno|renda|saldo|resumo|apaga|apagar|remove|remover|cancela|cancelar|exclui|excluir|deleta|deletar|desconto|baixar|buscar|ver|listar|valor)\b",
            normalize(before),
        ):
            message = f"{amount[0]} {before}{message[amount.end():]}".strip()
    match = QUICK_EXPENSE.fullmatch(NAME_PREFIX.sub("", message))
    if not match:
        return None
    details = match["details"] or ""
    fields = list(DATE_FIELD.finditer(details))
    description = details[:fields[0].start()] if fields else details
    description = re.sub(r"\s+(?:no|na|pelo|pela|com|via)$", "", description.strip(" ,;."), flags=re.IGNORECASE)
    if fields:
        remainder = DATE_FIELD.sub("", details[fields[0].start():]).strip(" ,;.")
        if remainder and not re.fullmatch(r"(?:e\s*)+", remainder):
            return None
    card = CARD_FIELD.search(description)
    if card:
        description = description[:card.start()].rstrip(" ,;.")
    ambiguous = r"[0-9+&]|\b(?:e|mais|cada|parcelas?|parcelado|venc(?:e|imento)?|data|ontem|hoje|amanha)\b"
    if re.search(ambiguous, normalize(description)) or (card and re.search(ambiguous, normalize(card[1]))):
        return None
    if not description:
        raise ValueError("Entendi o valor. O que você comprou? Pode mandar junto, como “60 reais tênis”.")
    if len(description) > 180:
        return None

    dates = resolve_expense_dates(expense_date_fields(details), today)
    purchase = dates.get("purchase_date", today)
    due = dates.get("due_date", purchase)
    amount = money_at([match["amount"]], 1)
    return {
        "description": description, "amount": str(amount),
        "category": "Cartão de crédito" if card else "Outros",
        "installments": 1, "parcel_type": "total",
        "purchase_date": purchase.isoformat(), "due_date": due.isoformat(),
    }


def expense_from_result(result, tokens, today, *, written_dates=None):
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
    dates = resolve_expense_dates(written_dates or {}, today)
    purchase = dates.get("purchase_date")
    if purchase is None:
        purchase = extract_date(purchase_ref, tokens, today) if purchase_ref else today
    due = dates.get("due_date")
    if due is None:
        due = extract_date(due_ref, tokens, today, future=True) if due_ref else purchase
    if "due_date" in dates and due < purchase:
        raise ValueError("O vencimento informado é anterior à compra. Confira as datas.")
    if not 1900 <= purchase.year <= 2199 or not 1900 <= due.year <= 2199:
        raise ValueError("Ano fora do intervalo permitido.")
    return {
        "description": description, "amount": str(amount), "category": category,
        "installments": installments, "parcel_type": parcel_type,
        "purchase_date": purchase.isoformat(), "due_date": due.isoformat(),
    }



def text_at(tokens, indexes):
    if not isinstance(indexes, list) or not 1 <= len(indexes) <= 20:
        raise ValueError("Qual texto você quer usar?")
    value = " ".join(token_at(tokens, index) for index in indexes).strip()
    if not value or len(value) > 180:
        raise ValueError("Use um texto de até 180 caracteres.")
    return value


def revise_expense(expense, result, tokens, today):
    updated = dict(expense)
    if "description_tokens" in result:
        description = text_at(tokens, result["description_tokens"])
        count = expense.get("payment_installments", 1)
        if expense.get("payment_id") and count > 1:
            index_at_end = rf"\s*\([0-9]+/{count}\)$"
            original_index = re.search(index_at_end, expense["description"])
            if original_index:
                name = re.sub(index_at_end, "", description).rstrip()
                if not name:
                    raise ValueError("Qual nome você quer dar à despesa?")
                description = f"{name} {original_index[0].strip()}"
        if len(description) > 180:
            raise ValueError("Use um nome de até 180 caracteres, incluindo o número da parcela.")
        updated["description"] = description
    for field in ("purchase_date", "due_date"):
        if field in result:
            value = extract_date(result[field], tokens, today, future=field == "due_date")
            if not 1900 <= value.year <= 2199:
                raise ValueError("Qual é a data completa, com o ano?")
            updated[field] = value.isoformat()

    if result.get("single_payment") or "installments_token" in result:
        if expense.get("payment_id"):
            raise ValueError("Para alterar o número de parcelas de uma compra já cadastrada, use a tela Despesas.")
        updated["installments"] = (
            1 if result.get("single_payment") else int(token_at(tokens, result["installments_token"]))
        )
    if "amount_token" in result:
        updated["amount"] = str(money_at(tokens, result["amount_token"]))
        updated["parcel_type"] = result.get("parcel_type", expense["parcel_type"])
    elif updated["installments"] != expense["installments"] and expense["parcel_type"] == "unit":
        updated["amount"] = str(Decimal(expense["amount"]) * expense["installments"])
        updated["parcel_type"] = "total"

    amount = Decimal(updated["amount"])
    if not 1 <= updated["installments"] <= 120 or updated["parcel_type"] not in {"total", "unit"}:
        raise ValueError("Use uma quantidade de parcelas entre 1 e 120.")
    if amount > Decimal("99999999.99"):
        raise ValueError("O valor ultrapassa o limite do app.")
    if updated["parcel_type"] == "total" and amount < Decimal("0.01") * updated["installments"]:
        raise ValueError("O valor total é insuficiente para essa quantidade de parcelas.")
    return updated
