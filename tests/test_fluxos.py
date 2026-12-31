"""Testes de fluxos: parser, carrinho, frete, promocao, Decimal e sessao."""
import os
import sys
import unittest
from decimal import Decimal

os.environ.setdefault("WHATSAPP_APP_SECRET", "segredo-de-teste")
os.environ.setdefault("PIX_KEY", "loja@exemplo.com.br")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import bot as madebot  # noqa: E402
from madebot.dinheiro import arredondar, como_float, para_decimal  # noqa: E402


class TestDinheiro(unittest.TestCase):
    def test_decimal_sem_ruido(self):
        self.assertEqual(para_decimal(0.1) + para_decimal(0.2), Decimal("0.3"))
        self.assertEqual(arredondar("2.675"), Decimal("2.68"))
        self.assertEqual(como_float("10.005"), 10.01)


class TestFluxos(unittest.TestCase):
    def setUp(self):
        self.bot = madebot.MadBot()
        self.usuario = "cliente_teste"

    def test_pedido_texto_livre_vai_para_carrinho(self):
        resposta = self.bot.processar_mensagem(
            self.usuario, "1 pizza assada sem cebola e 1 acai"
        )
        sessao = self.bot.sessoes[self.usuario]
        chaves = {i.chave for i in sessao.carrinho}
        self.assertIn("pizza_assada", chaves)
        self.assertTrue(any("acai" in c for c in chaves), chaves)
        self.assertIn("carrinho", resposta.lower())

    def test_frete_jorge_amado_gratis_e_centro_pago(self):
        frete, bairro = madebot.calcular_frete("Jorge Amado")
        self.assertEqual(frete, 0.0)
        self.assertEqual(bairro, "Jorge Amado")
        frete, _ = madebot.calcular_frete("Centro")
        self.assertEqual(frete, 12.0)

    def test_promocao_desconto_e_frete_gratis(self):
        sessao = self.bot._obter_sessao(self.usuario)
        sessao.frete_base = 12.0
        # 4 pizzas assadas = 199.60 -> promo ativa (>= 170)
        sessao.carrinho = [madebot.ItemCarrinho(chave="pizza_assada", qtd=4)]
        calculo = self.bot._calcular_totais(sessao)
        self.assertTrue(calculo["promo_ativa"])
        self.assertEqual(calculo["subtotal"], 199.60)
        self.assertEqual(calculo["desconto"], 9.98)
        self.assertEqual(calculo["frete_cobrado"], 0.0)
        self.assertEqual(calculo["total_com_frete"], 189.62)

    def test_sessao_persiste_entre_instancias(self):
        self.bot.processar_mensagem(self.usuario, "2 hamburguer")
        # Novo MadBot com o MESMO repositorio (simula reinicio com banco)
        bot2 = madebot.MadBot(repositorio=self.bot.db)
        sessao2 = bot2._obter_sessao(self.usuario)
        self.assertTrue(sessao2.carrinho)
        self.assertEqual(sessao2.carrinho[0].qtd, 2)
        # Contador de pedidos tambem persiste (nao repete numero)
        self.assertGreaterEqual(bot2.contador_pedidos, self.bot.contador_pedidos)

    def test_serializacao_roundtrip(self):
        sessao = self.bot._obter_sessao(self.usuario)
        sessao.carrinho = [madebot.ItemCarrinho(chave="pizza_assada", qtd=1, obs="sem cebola")]
        sessao.bairro = "Centro"
        sessao.frete_base = 12.0
        restaurada = madebot.dict_para_sessao(madebot.sessao_para_dict(sessao))
        self.assertEqual(restaurada.carrinho[0].obs, "sem cebola")
        self.assertEqual(restaurada.bairro, "Centro")
        self.assertEqual(restaurada.frete_base, 12.0)


if __name__ == "__main__":
    unittest.main()
