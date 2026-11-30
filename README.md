<div align="center">

# 💸 Gestão Financeira — Martins 2.0

*Inteligência financeira para quem leva o dinheiro a sério.*

[![Deploy](https://img.shields.io/badge/🔗_Acesse_o_projeto-Online-00C853?style=for-the-badge)](https://controle-financeiro-martins-2-0.vercel.app)
![Versão](https://img.shields.io/badge/versão-2.4.0-brightgreen?style=for-the-badge)

![preview](https://i.imgur.com/placeholder.png)
<!-->

</div>

---

## ✨ Funcionalidades

- 📊 **Despesas por categoria** — organizado e visual
- 📅 **Planejamento mensal** — renda vs. gastos
- 💳 **Controle de parcelas** — cartão e compras
- 🔐 **Autenticação** — login seguro com proteção de dados

---

## 🛠️ Tecnologias

<p>
  <img src="https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white"/>
  <img src="https://img.shields.io/badge/Flask-000000?style=flat-square&logo=flask&logoColor=white"/>
  <img src="https://img.shields.io/badge/HTML5-E34F26?style=flat-square&logo=html5&logoColor=white"/>
  <img src="https://img.shields.io/badge/CSS3-1572B6?style=flat-square&logo=css3&logoColor=white"/>
  <img src="https://img.shields.io/badge/JavaScript-F7DF1E?style=flat-square&logo=javascript&logoColor=black"/>
  <img src="https://img.shields.io/badge/Vercel-000000?style=flat-square&logo=vercel&logoColor=white"/>
</p>

---

<div align="center">
  Feito com 💚 por <strong>Carlos Martins</strong>
</div>

## Bot do Telegram com Gemini

O bot entende pedidos por texto em português, sugere uma categoria existente e mostra uma prévia antes de gravar. Cada prévia vale por 30 minutos. A despesa entra em aberto na mesma tela **Despesas** do app.

- `Gastei R$ 45,90 no mercado ontem`
- `Comprei um celular por R$ 1.200 em 6x, vence dia 10`
- `Qual meu saldo este mês?`
- `/resumo` ou `/resumo anterior`

Informe uma despesa por mensagem. Em **6x de R$ 200**, o valor informado é de cada parcela. Em **R$ 1.200 em 6x**, é o total da compra. Sem vencimento informado, o bot usa a data da compra. Sem data da compra, usa o dia da mensagem no horário de Brasília.

### Ativação na Vercel

1. Execute [migrations/telegram.sql](migrations/telegram.sql) no mesmo PostgreSQL usado pelo app.
2. Crie o bot no [BotFather](https://t.me/BotFather) com `/newbot`. Crie a chave no [Google AI Studio](https://aistudio.google.com/api-keys), em um projeto no nível gratuito. O modelo padrão é `gemini-3.5-flash-lite`. Consulte a [tabela de preços do Google](https://ai.google.dev/gemini-api/docs/pricing#gemini-3.5-flash-lite) antes de trocar de modelo ou ativar o faturamento no projeto.
3. Em **Vercel → Settings → Environment Variables**, configure para **Production**:

   | Variável | Valor |
   | --- | --- |
   | `TELEGRAM_BOT_TOKEN` | Token fornecido pelo BotFather |
   | `TELEGRAM_WEBHOOK_SECRET` | Gere com `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
   | `GEMINI_API_KEY` | Chave do Google AI Studio |
   | `GEMINI_MODEL` | Opcional. O padrão é `gemini-3.5-flash-lite` |

4. Publique esta versão do app com as variáveis de produção. Na pasta do projeto, rode `python configurar_telegram.py` e informe o domínio HTTPS, o token e o mesmo segredo cadastrado na Vercel.
5. Abra a conversa privada com o bot e envie `/id`. Vincule esse ID à conta usada na tela de despesas. No SQL abaixo, troque `123456789` pelo ID mostrado e `seu.usuario` pelo seu login exato no app.

   ```sql
   UPDATE users
   SET telegram_id = 123456789
   WHERE username = 'seu.usuario'
     AND NOT COALESCE(is_superuser, FALSE)
     AND (telegram_id IS NULL OR telegram_id = 123456789)
   RETURNING username, telegram_id;
   ```

   A atualização deve retornar uma linha. Para desvincular, defina `telegram_id = NULL` para esse login.
6. Envie `/ajuda` e faça um lançamento de teste. Confira a prévia, confirme e abra **Despesas** no mês do vencimento.

O bot só atende em conversa privada. Despesas e resumos exigem uma conta financeira vinculada. O Gemini recebe um vocabulário financeiro fixo e marcadores no lugar de nomes, valores e datas do texto. O app interpreta os marcadores e consulta o histórico diretamente no PostgreSQL. O Google pode usar entradas e saídas do nível gratuito para melhorar seus produtos. Consulte os [termos do Gemini](https://ai.google.dev/gemini-api/terms). Mantenha senhas, chaves, números de cartão e documentos fora das mensagens.
