# MadeBot

Chatbot de atendimento e pedidos para delivery (lanchonete virtual em
Itabuna/BA), desenvolvido por Adeilton Lessa com apoio de ferramentas de IA
(Meta AI e Gemini). O motor conversacional fica em `bot.py` e atende pelo
terminal ou pela **WhatsApp Cloud API oficial da Meta** (webhook).

## Como rodar

Terminal (demonstração local):

```bash
python3 bot.py
```

Servidor webhook do WhatsApp:

```bash
pip install -r requirements.txt
python3 bot.py --whatsapp
```

## Configuração (variáveis de ambiente)

Nenhum segredo fica no código. Copie `.env.example` para `.env` (ou defina
as variáveis no provedor de nuvem) e preencha:

| Variável | Uso |
|---|---|
| `WHATSAPP_TOKEN` | Token permanente da WhatsApp Cloud API |
| `WHATSAPP_PHONE_NUMBER_ID` | ID do número de telefone na Meta |
| `WHATSAPP_VERIFY_TOKEN` | Token de verificação do webhook (crie um novo, forte e secreto) |
| `WHATSAPP_API_VERSION` | Versão da Graph API (padrão `v21.0`) |
| `PIX_KEY` | Chave Pix da loja |
| `DATABASE_URL` | PostgreSQL em nuvem (opcional; sem ela, fallback em memória) |
| `PORT` | Porta do webhook (padrão `8000`) |

O servidor webhook **não inicia** se faltar `WHATSAPP_TOKEN`,
`WHATSAPP_PHONE_NUMBER_ID` ou `WHATSAPP_VERIFY_TOKEN`.

> ⚠️ O verify token que estava fixo no código em versões anteriores deve ser
> considerado comprometido (repositório público): gere um novo e cadastre-o
> na Meta e na variável de ambiente.

## Segurança e privacidade

- O cadastro do cliente é vinculado ao número de WhatsApp: o CPF sozinho
  **não** libera dados cadastrais, edição ou remoção.
- O CPF é exibido mascarado nas mensagens.
- Nunca commite `.env`, tokens ou credenciais de banco.
