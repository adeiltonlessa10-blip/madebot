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
| `WHATSAPP_APP_SECRET` | Segredo do app da Meta (valida a assinatura do webhook) |
| `WHATSAPP_API_VERSION` | Versão da Graph API (padrão `v21.0`) |
| `PIX_KEY` | Chave Pix da loja |
| `DATABASE_URL` | PostgreSQL em nuvem (opcional; sem ela, fallback em memória) |
| `PORT` | Porta do webhook (padrão `8000`) |

O servidor webhook **não inicia** se faltar `WHATSAPP_TOKEN`,
`WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_VERIFY_TOKEN` ou `WHATSAPP_APP_SECRET`.

## Webhook em produção

- Assinatura `X-Hub-Signature-256` validada com o segredo do app; evento sem
  assinatura válida é rejeitado (403).
- Resposta 200 imediata e processamento em fila em segundo plano.
- Idempotência por ID da mensagem (`wamid`): reenvios da Meta não duplicam
  respostas nem pedidos.
- Status de entrega/leitura/falha registrados em log (telefone mascarado).
- Envio com retry e backoff em erros transitórios (429/5xx/rede).
- Janela de atendimento de 24h acompanhada por cliente; fora dela, use
  `enviar_template()` com template aprovado pela Meta. Opt-in de ofertas:
  o cliente envia "quero receber ofertas" / "parar ofertas".
- `GET /health` para monitoramento da plataforma.
- Deploy: use o `Dockerfile` (Render, Railway, Fly.io etc.); a plataforma
  fornece o HTTPS. Cadastre na Meta a URL `https://SEU-DOMINIO/webhook` e
  assine o campo de mensagens.

Testes do webhook: `python3 -m unittest discover -s tests -v`

## Configuração na Meta (passo a passo)

1. Crie um app em developers.facebook.com com o caso de uso WhatsApp.
2. Vincule/creie a conta do WhatsApp Business e um número dedicado (que não
   esteja registrado no aplicativo comum do WhatsApp).
3. Defina o nome de exibição, verifique o negócio e cadastre forma de
   pagamento.
4. Gere o token permanente de um usuário do sistema com permissões do
   WhatsApp e copie o `phone_number_id` e o segredo do app.
5. Publique o servidor com HTTPS, defina as variáveis de ambiente e cadastre
   o webhook com um verify token novo.
6. Crie e aprove templates de utilidade (status do pedido) para mensagens
   fora da janela de 24h.

> ⚠️ O verify token que estava fixo no código em versões anteriores deve ser
> considerado comprometido (repositório público): gere um novo e cadastre-o
> na Meta e na variável de ambiente.

## Segurança e privacidade

- O cadastro do cliente é vinculado ao número de WhatsApp: o CPF sozinho
  **não** libera dados cadastrais, edição ou remoção.
- O CPF é exibido mascarado nas mensagens.
- Nunca commite `.env`, tokens ou credenciais de banco.
