"""Apresentação do Martins Finance, sem alterar valores ou consultas."""
from decimal import Decimal, InvalidOperation
from html import escape
import re

MONTHS = ('janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho', 'julho', 'agosto', 'setembro', 'outubro', 'novembro', 'dezembro')
SUMMARY = re.compile(r'Resumo de (0[1-9]|1[0-2])/(\d{4})')
LABELS = {'Renda planejada': '💰', 'Despesas': '💸', 'Pago': '✅', 'Total pago': '✅', 'Em aberto': '⏳', 'Saldo planejado': '🔴'}


def money(value):
    try:
        n = Decimal(value.replace('R$', '').replace(' ', '').replace('.', '').replace(',', '.'))
        return n if n.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def format_message(text):
    """Return HTML for known result types only. Never trust names as markup."""
    if not isinstance(text, str) or not text:
        return None
    lines = text.splitlines()
    match = SUMMARY.fullmatch(lines[0].strip())
    if match:
        values = {}
        output = [f'📊 <b>Resumo de {MONTHS[int(match[1])-1]}/{match[2]}</b>']
        for line in lines[1:]:
            if not line.strip():
                continue
            label, sep, value = line.partition(':')
            if sep and label in LABELS:
                value = value.strip()
                n = money(value)
                values[label] = n
                icon = LABELS[label]
                if label == 'Saldo planejado' and n is not None:
                    icon = '🟢' if n > 0 else '🔴' if n < 0 else '🟡'
                output.append(f'{icon} <b>{escape(label)}:</b> {escape(value)}')
            else:
                output.append(escape(line))
        total = values.get('Despesas')
        paid = values.get('Pago', values.get('Total pago'))
        if total is not None and paid is not None and total > 0:
            percent = max(Decimal(0), min(Decimal(100), paid / total * 100))
            blocks = int(percent / 10 + Decimal('0.5'))
            pct = f'{percent:.1f}'.replace('.', ',')
            output.append(f'📈 <b>Progresso dos pagamentos</b>\n<code>{"█" * blocks}{"░" * (10-blocks)}</code> {pct}%')
        balance = values.get('Saldo planejado')
        if balance is not None:
            output.append('⚠️ Opa! Os gastos planejados passaram da renda. Bora segurar as próximas comprinhas? 👀' if balance < 0 else '😎 Boa! Tem dinheiro sobrando no planejamento.' if balance > 0 else '🎯 Renda e despesas estão empatadas. Olho na próxima compra!')
        if values.get('Em aberto') == 0:
            output.append('🎉 Nenhuma conta pendente neste mês!')
        return '\n\n'.join(output)
    # Keep body and copied expense lines verbatim for the existing edit parser.
    first = lines[0].strip()
    if re.match(r'^(Despesas de|Despesas encontradas|Despesas em aberto|Em aberto em|Contas em aberto|Contas a pagar|Resumo do cartão|Resumo da categoria|Prévia da despesa|Prévia de|Confirmar despesa|Editar despesa|Edição de|Escolha uma categoria)(?:\b|:)', first, re.I):
        return '<b>' + escape(lines[0]) + '</b>' + ('\n' + '\n'.join(escape(x) for x in lines[1:]) if len(lines) > 1 else '')
    if first.startswith(('Despesa salva', 'Despesa atualizada', 'Despesa editada', 'Despesa cancelada', 'Lançamento salvo', 'Alterações salvas', 'Categoria “')):
        return '<b>' + escape(lines[0]) + '</b>' + ('\n' + '\n'.join(escape(x) for x in lines[1:]) if len(lines) > 1 else '')
    return None
