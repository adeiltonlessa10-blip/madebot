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
| `ADMIN_WHATSAPP_NUMBERS` | Números da equipe autorizados a comandar o bot |
| `ATENDENTES_WHATSAPP` | `Marcos:5573...,Priscila:5573...,Camila:5573...` |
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

## Experiência do cliente e operação da equipe

- **Botões e listas:** menu principal, escolha de pizza/água, ações pós-cadastro
  e confirmação de remoção usam botões; formas de pagamento usam lista
  interativa. O pedido em texto livre continua funcionando.
- **Pix de verdade:** payload Copia e Cola com CRC16 válido e imagem PNG do
  QR Code enviada pelo WhatsApp. Pedido Pix nasce como
  `aguardando_pagamento` e só é confirmado pela equipe ao cair o pagamento.
- **Status reais:** `aguardando_pagamento → recebido → em_preparo →
  saiu_para_entrega → entregue` (ou `cancelado`). A equipe avança pelo
  WhatsApp: `admin status #1001 preparo` (também `recebido`, `saiu`,
  `entregue`, `cancelado`). O cliente é avisado na hora — por texto dentro
  da janela de 24h ou pelo template `status_pedido` fora dela.
- **Atendente de verdade:** com `ATENDENTES_WHATSAPP` configurado, o atendente
  é avisado no WhatsApp e as mensagens do cliente são encaminhadas para ele.
  O atendente responde com `@5573999999999 sua mensagem` e encerra com
  `encerrar @5573999999999`; o cliente volta ao robô com `voltar ao bot`.
- **Localização:** o cliente pode enviar a localização pelo WhatsApp; o bot
  guarda e pede o bairro para calcular o frete.

## Robustez e manutenção

- **Módulos:** `madebot/pix.py` (payload/CRC/QR), `madebot/status.py`
  (status do pedido) e `madebot/dinheiro.py` (Decimal) extraídos do
  `bot.py`, que mantém a API pública.
- **Sessões persistentes:** carrinho, cadastro, estado da conversa,
  contadores, idempotência do webhook, janela de 24h e opt-in são salvos
  no PostgreSQL (tabelas `sessoes` e `estado_bot`) e sobrevivem a reinício
  do servidor. Sem `DATABASE_URL`, usa memória (só para demonstração).
- **Dinheiro exato:** totais, desconto e frete calculados com `Decimal` em
  centavos, sem erro de arredondamento de `float`.
- **Migrações:** arquivos em `migrations/` (o bot também cria/atualiza as
  tabelas automaticamente ao conectar).
- **Testes e CI:** 17 testes (`python3 -m unittest discover -s tests -v`).
  O modelo de CI está em `docs/github-actions-ci.yml`: mova para
  `.github/workflows/ci.yml` no GitHub para rodar lint + testes a cada push/PR
  (o aplicativo do Muse não tem permissão para criar workflows).
- **Painel administrativo:** `GET /admin` (página) e `GET /admin/pedidos`
  (JSON) protegidos por `ADMIN_PANEL_TOKEN` no header
  `Authorization: Bearer ...`; `POST /admin/pedidos/status` com
  `{"id_pedido": "#1001", "status": "preparo"}` atualiza e avisa o cliente.

## Segurança e privacidade

- O cadastro do cliente é vinculado ao número de WhatsApp: o CPF sozinho
  **não** libera dados cadastrais, edição ou remoção.
- O CPF é exibido mascarado nas mensagens.
- Nunca commite `.env`, tokens ou credenciais de banco.
