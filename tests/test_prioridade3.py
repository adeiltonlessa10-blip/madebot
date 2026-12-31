"""Testes da prioridade 3: Pix, status real, handoff, interativos, localizacao."""
import os
import sys
import unittest

os.environ.setdefault("WHATSAPP_APP_SECRET", "segredo-de-teste")
os.environ.setdefault("PIX_KEY", "loja@exemplo.com.br")
os.environ.setdefault("ADMIN_WHATSAPP_NUMBERS", "5573900000000")
os.environ.setdefault("ATENDENTES_WHATSAPP", "Marcos:5573911111111")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import bot as madebot  # noqa: E402


class WhatsAppFake(madebot.WhatsAppCloudAPI):
    def __init__(self):
        super().__init__()
        self.enviadas = []
        self.botoes = []
        self.listas = []
        self.imagens = []

    def enviar_mensagem_texto(self, telefone_destino, texto):
        self.enviadas.append((telefone_destino, texto))
        return True

    def enviar_botoes(self, telefone_destino, texto, botoes):
        self.botoes.append((telefone_destino, texto, botoes))
        return True

    def enviar_lista(self, telefone_destino, texto, rotulo_botao, linhas):
        self.listas.append((telefone_destino, texto, rotulo_botao, linhas))
        return True

    def enviar_imagem_png(self, telefone_destino, png_bytes, legenda=""):
        self.imagens.append((telefone_destino, png_bytes, legenda))
        return True


CLIENTE = "5573999999999"
ADMIN = "5573900000000"
MARCOS = "5573911111111"


class TestPrioridade3(unittest.TestCase):
    def setUp(self):
        self.api = WhatsAppFake()
        self.bot = madebot.MadBot(whatsapp_api=self.api)

    def test_crc16_vetor_conhecido(self):
        self.assertEqual(madebot.crc16_ccitt("123456789"), "29B1")

    def test_payload_pix_crc_valido(self):
        payload = madebot.gerar_payload_pix("#1001", 42.50)
        self.assertTrue(payload.startswith("000201"))
        self.assertIn("loja@exemplo.com.br", payload)
        self.assertEqual(payload[-4:], madebot.crc16_ccitt(payload[:-4]))
        self.assertNotIn("A1B2", payload[-4:])

    def test_status_real_e_comando_admin(self):
        sessao = self.bot._obter_sessao(f"whatsapp:{CLIENTE}")
        sessao.telefone_whatsapp = CLIENTE
        sessao.ultimo_pedido_finalizado = madebot.PedidoFinalizado(
            id_pedido="#1001", total=50.0, bairro="Centro",
            promo_aplicada=False, forma_pagamento="Pix", parcelas=1,
            entregador="", veiculo="", placa="",
            status="aguardando_pagamento",
        )
        self.api.registrar_mensagem_cliente(CLIENTE)
        resposta = self.bot.processar_mensagem(
            f"whatsapp:{ADMIN}", "admin status #1001 preparo", ADMIN
        )
        self.assertIn("Em preparo", resposta)
        self.assertEqual(sessao.ultimo_pedido_finalizado.status, "em_preparo")
        self.assertTrue(any(d == CLIENTE and "Em preparo" in t
                            for d, t in self.api.enviadas))
        status = self.bot.processar_mensagem(f"whatsapp:{CLIENTE}", "status", CLIENTE)
        self.assertIn("Em preparo", status)
        self.assertNotIn("Saiu para entrega", status)

    def test_handoff_encaminha_e_relay(self):
        self.bot.processar_mensagem(f"whatsapp:{CLIENTE}", "3", CLIENTE)
        resposta = self.bot.processar_mensagem(
            f"whatsapp:{CLIENTE}", "Marcos", CLIENTE
        )
        # sem cadastro, pede o nome; informa e conclui o encaminhamento
        if "nome" in resposta.lower():
            resposta = self.bot.processar_mensagem(
                f"whatsapp:{CLIENTE}", "João Silva", CLIENTE
            )
        self.assertIn("Já avisei", resposta)
        self.assertTrue(any(d == MARCOS for d, _ in self.api.enviadas))
        # mensagem do cliente e encaminhada ao atendente, sem resposta do bot
        retorno = self.bot.processar_mensagem(
            f"whatsapp:{CLIENTE}", "meu pedido atrasou", CLIENTE
        )
        self.assertEqual(retorno, "")
        self.assertTrue(any(d == MARCOS and "atrasou" in t
                            for d, t in self.api.enviadas))
        # atendente responde pelo relay
        self.bot.processar_mensagem(
            f"whatsapp:{MARCOS}", f"@{CLIENTE} já está saindo!", MARCOS
        )
        self.assertTrue(any(d == CLIENTE and "já está saindo" in t
                            for d, t in self.api.enviadas))
        # cliente volta ao bot
        volta = self.bot.processar_mensagem(
            f"whatsapp:{CLIENTE}", "voltar ao bot", CLIENTE
        )
        self.assertIn("menu", volta.lower())

    def test_interativo_pagamento_e_menu(self):
        sessao = self.bot._obter_sessao(f"whatsapp:{CLIENTE}")
        sessao.estado = madebot.EstadoConversa.AGUARDANDO_FORMA_PAGAMENTO
        interativo = self.bot.interativo_para_sessao(sessao)
        self.assertEqual(interativo["tipo"], "lista")
        self.assertEqual(len(interativo["linhas"]), 6)
        sessao.estado = madebot.EstadoConversa.MENU
        interativo = self.bot.interativo_para_sessao(sessao, "menu")
        self.assertEqual(interativo["tipo"], "botoes")
        self.assertEqual(len(interativo["botoes"]), 3)

    def test_webhook_interativo_e_localizacao(self):
        payload_botao = {"entry": [{"changes": [{"value": {"messages": [{
            "id": "wamid.btn", "from": CLIENTE, "type": "interactive",
            "interactive": {"type": "button_reply",
                            "button_reply": {"id": "menu", "title": "Menu"}},
        }]}}]}]}
        respostas = self.api.processar_webhook_payload(payload_botao, self.bot)
        self.assertEqual(len(respostas), 1)
        self.assertTrue(self.api.botoes)

        payload_loc = {"entry": [{"changes": [{"value": {"messages": [{
            "id": "wamid.loc", "from": CLIENTE, "type": "location",
            "location": {"latitude": -14.79, "longitude": -39.27,
                         "address": "Centro, Itabuna"},
        }]}}]}]}
        respostas = self.api.processar_webhook_payload(payload_loc, self.bot)
        self.assertIn("Localização recebida", respostas[0]["resposta"])


if __name__ == "__main__":
    unittest.main()
