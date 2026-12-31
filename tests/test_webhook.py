"""Testes do webhook do WhatsApp (assinatura, idempotência, janela, opt-in).

Rodar: python3 -m unittest discover -s tests -v
Não faz chamadas de rede: o envio é substituído por um dublê.
"""
import hashlib
import hmac
import json
import os
import sys
import unittest

os.environ.setdefault("WHATSAPP_APP_SECRET", "segredo-de-teste")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import bot as madebot  # noqa: E402


class WhatsAppFake(madebot.WhatsAppCloudAPI):
    def __init__(self):
        super().__init__()
        self.enviadas = []

    def enviar_mensagem_texto(self, telefone_destino, texto):
        self.enviadas.append((telefone_destino, texto))
        return True


def payload_texto(wamid="wamid.1", texto="menu", wa_id="5573999999999"):
    return {"entry": [{"changes": [{"value": {"messages": [{
        "id": wamid, "from": wa_id, "type": "text",
        "text": {"body": texto},
    }]}}]}]}


class TestWebhook(unittest.TestCase):
    def setUp(self):
        self.api = WhatsAppFake()
        self.bot = madebot.MadBot(whatsapp_api=self.api)

    def test_assinatura_valida_e_invalida(self):
        corpo = json.dumps(payload_texto()).encode("utf-8")
        assinatura = "sha256=" + hmac.new(
            b"segredo-de-teste", corpo, hashlib.sha256
        ).hexdigest()
        self.assertTrue(self.api.validar_assinatura(corpo, assinatura))
        self.assertFalse(self.api.validar_assinatura(corpo, "sha256=errada"))
        self.assertFalse(self.api.validar_assinatura(corpo, ""))
        self.assertFalse(self.api.validar_assinatura(b"{}", assinatura))

    def test_idempotencia_nao_processa_duplicada(self):
        primeira = self.api.processar_webhook_payload(payload_texto(), self.bot)
        segunda = self.api.processar_webhook_payload(payload_texto(), self.bot)
        self.assertEqual(len(primeira), 1)
        self.assertEqual(len(segunda), 0)
        self.assertEqual(len(self.api.enviadas), 1)

    def test_janela_24h_e_opt_in(self):
        wa_id = "5573999999999"
        self.assertFalse(self.api.dentro_janela_24h(wa_id))
        self.api.processar_webhook_payload(
            payload_texto(texto="quero receber ofertas"), self.bot
        )
        self.assertTrue(self.api.dentro_janela_24h(wa_id))
        self.assertTrue(self.api.tem_opt_in(wa_id))
        self.api.processar_webhook_payload(
            payload_texto(wamid="wamid.2", texto="parar ofertas"), self.bot
        )
        self.assertFalse(self.api.tem_opt_in(wa_id))

    def test_status_nao_gera_resposta(self):
        payload = {"entry": [{"changes": [{"value": {"statuses": [{
            "id": "wamid.9", "status": "delivered",
            "recipient_id": "5573999999999",
        }]}}]}]}
        self.assertEqual(self.api.processar_webhook_payload(payload, self.bot), [])
        self.assertEqual(self.api.enviadas, [])

    def test_mensagem_nao_textual_recebe_aviso(self):
        payload = {"entry": [{"changes": [{"value": {"messages": [{
            "id": "wamid.img", "from": "5573999999999", "type": "image",
        }]}}]}]}
        respostas = self.api.processar_webhook_payload(payload, self.bot)
        self.assertEqual(len(respostas), 1)
        self.assertIn("texto", respostas[0]["resposta"])


if __name__ == "__main__":
    unittest.main()
