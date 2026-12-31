-- Prioridade 3: status real do pedido.
-- O bot tambem aplica isto automaticamente ao conectar (idempotente).
ALTER TABLE pedidos
    ADD COLUMN IF NOT EXISTS status VARCHAR(30) NOT NULL DEFAULT 'recebido';
