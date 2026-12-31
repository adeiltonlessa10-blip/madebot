-- Prioridade 4: sessoes persistentes e estado generico do bot
-- (contadores, idempotencia do webhook, janela de 24h e opt-in).
-- O bot tambem cria estas tabelas automaticamente ao conectar.
CREATE TABLE IF NOT EXISTS sessoes (
    usuario_id VARCHAR(80) PRIMARY KEY,
    dados JSONB NOT NULL,
    atualizado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS estado_bot (
    chave VARCHAR(80) PRIMARY KEY,
    valor JSONB NOT NULL,
    atualizado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
