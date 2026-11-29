# MadeBot - VERSÃO COMPLETA EM CAMADAS, PROMOÇÃO +170, STATUS E ENTREGA - ITABUNA/BA
import json
import re
import unicodedata
import urllib.request
from datetime import datetime

# ==============================================================================
# CAMADA 1: CATÁLOGO DE PRODUTOS (COMIDAS E BEBIDAS) E TABELA DE FRETES
# ==============================================================================
CARDAPIO = {}
_PADROES_ESPECIFICOS = []
_PADROES_GENERICOS = [
    ("pizza_indefinida", r"(?:(\d+)\s*)?pizzas?\b"),
    ("agua_indefinida", r"(?:(\d+)\s*)?aguas?\b"),
]


def registrar_produto(
    chave: str,
    nome: str,
    preco: float,
    categoria: str,
    padroes_regex: list,
    alcoolico: bool = False,
):
    """
    Função da Camada de Catálogo para cadastrar novos produtos facilmente.
    Ao registrar aqui, o bot já passa a reconhecer quantidade e observação no chat.
    """
    CARDAPIO[chave] = {
        "nome": nome,
        "preco": float(preco),
        "categoria": categoria,  # "comida" ou "bebida"
        "alcoolico": alcoolico,
    }
    for padrao in padroes_regex:
        _PADROES_ESPECIFICOS.append((chave, padrao))


# --- PRODUTOS: COMIDAS (Adicione novas comidas aqui usando registrar_produto) ---
registrar_produto(
    "pizza_pre_assada",
    "Pizza Grande (Pré-assada)",
    30.00,
    "comida",
    [r"(?:(\d+)\s*)?pizzas?\s+pre[\s\-]?assadas?\b"],
)
registrar_produto(
    "pizza_assada",
    "Pizza Grande (Assada)",
    49.90,
    "comida",
    [r"(?:(\d+)\s*)?pizzas?\s+assadas?\b"],
)
registrar_produto(
    "hamburguer",
    "Hambúrguer Artesanal",
    29.90,
    "comida",
    [r"(?:(\d+)\s*)?hamburgueres?\b", r"(?:(\d+)\s*)?hamburguer\b"],
)
registrar_produto(
    "acai",
    "Açaí 500ml",
    25.00,
    "comida",
    [r"(?:(\d+)\s*)?acais?\b"],
)

# EXEMPLO PARA ADICIONAR MAIS COMIDAS NO FUTURO (basta descomentar ou duplicar):
# registrar_produto(
#     "batata_frita",
#     "Batata Frita Grande",
#     22.00,
#     "comida",
#     [r"(?:(\d+)\s*)?batatas?\s*fritas?\b", r"(?:(\d+)\s*)?batatas?\b"],
# )

# --- PRODUTOS: BEBIDAS ---
registrar_produto(
    "refrigerante",
    "Refrigerante",
    6.00,
    "bebida",
    [r"(?:(\d+)\s*)?refrigerantes?\b", r"(?:(\d+)\s*)?refris?\b"],
)
registrar_produto(
    "agua_gas",
    "Água com gás",
    4.00,
    "bebida",
    [r"(?:(\d+)\s*)?aguas?\s+com\s+gas\b"],
)
registrar_produto(
    "agua_sem_gas",
    "Água sem gás",
    3.00,
    "bebida",
    [r"(?:(\d+)\s*)?aguas?\s+sem\s+gas\b"],
)
registrar_produto(
    "cerveja",
    "Cerveja 350ml",
    8.00,
    "bebida",
    [r"(?:(\d+)\s*)?cervejas?\b"],
    alcoolico=True,
)
registrar_produto(
    "vinho",
    "Vinho 750ml",
    45.00,
    "bebida",
    [r"(?:(\d+)\s*)?vinhos?\b"],
    alcoolico=True,
)

# --- FRETES, ATENDENTES E FROTA DE ENTREGA ---
VALOR_MINIMO_PROMO = 170.00
PERCENTUAL_DESCONTO_PROMO = 0.05  # 5% de desconto

FRETES_ITABUNA = {
    "jorge amado": ("Jorge Amado", 0.00),
    "centro": ("Centro", 5.00),
    "sao caetano": ("São Caetano", 6.00),
    "conceicao": ("Conceição", 6.00),
    "lomar": ("Lomar", 7.00),
    "california": ("Califórnia", 7.00),
    "santo antonio": ("Santo Antônio", 8.00),
    "pedro jeronimo": ("Pedro Jerônimo", 10.00),
    "ferrao": ("Ferrão", 10.00),
}

ATENDENTES = {
    "marcos": "Marcos",
    "priscila": "Priscila",
    "camila": "Camila",
}

NOME_ENTREGADOR = "Entregador C. Rápida"
PLACAS_FICTICIAS = {
    "Moto": ["RPK-4B29", "PLX-8J14", "MDE-9A41"],
    "Carro": ["QTS-7E52", "BRA-3C88", "JTB-5D10"],
}


# ==============================================================================
# CAMADA 2: UTILITÁRIOS, PARSER DE PEDIDOS E REGRAS DE NEGÓCIO
# ==============================================================================
def normalizar_texto(texto: str) -> str:
    sem_acento = unicodedata.normalize("NFD", texto.lower().strip())
    return "".join(ch for ch in sem_acento if unicodedata.category(ch) != "Mn")


def validar_cpf(cpf: str) -> bool:
    cpf_limpo = re.sub(r"\D", "", cpf)
    if len(cpf_limpo) != 11 or cpf_limpo == cpf_limpo[0] * 11:
        return False

    soma_1 = sum(int(cpf_limpo[i]) * (10 - i) for i in range(9))
    digito_1 = (soma_1 * 10) % 11
    digito_1 = 0 if digito_1 == 10 else digito_1
    if digito_1 != int(cpf_limpo[9]):
        return False

    soma_2 = sum(int(cpf_limpo[i]) * (11 - i) for i in range(10))
    digito_2 = (soma_2 * 10) % 11
    digito_2 = 0 if digito_2 == 10 else digito_2
    return digito_2 == int(cpf_limpo[10])


def pegar_saudacao():
    hora = datetime.now().hour
    if 5 <= hora < 12:
        return "Bom dia, meu povo! ☀️☕", "manhã"
    if 12 <= hora < 18:
        return "Boa tarde, turma! 🌤️🔥", "tarde"
    return "Boa noite, galera! 🌙🍕", "noite"


def pegar_tempo_itabuna() -> str:
    try:
        url = "https://wttr.in/Itabuna?format=j1"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=5) as resposta:
            dados = json.loads(resposta.read().decode())
            temp = dados["current_condition"][0]["temp_C"]
            desc = dados["current_condition"][0]["weatherDesc"][0]["value"]
            return f"{temp}°C ({desc})"
    except Exception:
        return "calorzinho clássico de Itabuna"


def calcular_frete(bairro_digitado: str):
    bairro_norm = normalizar_texto(bairro_digitado)
    for chave, (nome_oficial, valor) in FRETES_ITABUNA.items():
        if chave in bairro_norm:
            return valor, nome_oficial
    return 12.00, bairro_digitado.strip().title()


def _separar_item_e_observacao(segmento_original: str):
    """Separa o nome/quantidade do produto da observação escrita ao lado."""
    match_paren = re.search(r"\(([^)]+)\)", segmento_original)
    if match_paren:
        obs = match_paren.group(1).strip()
        parte_item = re.sub(r"\([^)]+\)", "", segmento_original).strip()
        return parte_item, obs

    match_sep = re.search(
        r"(?:\s+-\s+|\s+obs(?:ervacao|ervação)?\s*[:\-]?\s*)(.+)$",
        segmento_original,
        flags=re.IGNORECASE,
    )
    if match_sep:
        obs = match_sep.group(1).strip()
        parte_item = segmento_original[: match_sep.start()].strip()
        return parte_item, obs

    return segmento_original.strip(), ""


def extrair_itens_com_obs(texto_original: str) -> list:
    """Extrai produtos, quantidades e observações individuais."""
    texto_limpo = re.sub(
        r"^(?:quero|queria|me\s+ve|me\s+vê|manda|adicionar|adiciona|coloca|mais|incluir)\s+",
        "",
        texto_original.strip(),
        flags=re.IGNORECASE,
    )
    segmentos = re.split(r"[,;\n+]+|\s+e\s+(?=\d)", texto_limpo)
    padroes_completos = _PADROES_ESPECIFICOS + _PADROES_GENERICOS
    resultados = []

    for seg in segmentos:
        if not seg.strip():
            continue
        parte_item, obs = _separar_item_e_observacao(seg)
        texto_norm = normalizar_texto(parte_item)

        for chave, padrao in padroes_completos:
            for match in re.finditer(padrao, texto_norm):
                qtd_str = next((g for g in match.groups() if g is not None), "1")
                qtd = int(qtd_str)
                if qtd > 0:
                    resultados.append({"chave": chave, "qtd": qtd, "obs": obs})
            texto_norm = re.sub(padrao, " ", texto_norm)

    return resultados


# ==============================================================================
# CAMADA 3: PERSISTÊNCIA SAP HANA CLOUD (PASSO 11)
# ==============================================================================
def salvar_pedido_hana(pedido: dict) -> bool:
    """
    Stub pronto para conectar ao SAP HANA Cloud via hdbcli.
    Descomente e preencha suas credenciais quando o HANA Cloud Trial estiver ativo.
    """
    # from hdbcli import dbapi
    # conn = dbapi.connect(
    #     address="SEU-HOST.hanacloud.ondemand.com",
    #     port=443,
    #     user="DBADMIN",
    #     password="SUA_SENHA",
    #     encrypt=True,
    # )
    # cursor = conn.cursor()
    # sql = """
    #     INSERT INTO PEDIDOS (
    #         ID, CLIENTE_ID, PRODUTO, QUANTIDADE, OBSERVACAO, PRECO_UNIT,
    #         SUBTOTAL, DESCONTO, BAIRRO, FRETE, TOTAL, CPF, ENTREGADOR, VEICULO, PLACA, CRIADO_EM
    #     )
    #     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
    # """
    # for item in pedido["itens"]:
    #     cursor.execute(sql, (
    #         pedido["id_pedido"], pedido["usuario_id"], item["nome"], item["qtd"],
    #         item["obs"], item["preco_unit"], item["subtotal"], pedido["desconto"],
    #         pedido["bairro"], pedido["frete"], pedido["total"], pedido["cpf"],
    #         pedido["entregador"], pedido["veiculo"], pedido["placa"]
    #     ))
    # conn.commit()
    # cursor.close()
    # conn.close()
    return True


# ==============================================================================
# CAMADA 4: MOTOR CONVERSACIONAL MADEBOT (MÁQUINA DE ESTADOS)
# ==============================================================================
class MadeBot:
    def __init__(self):
        self.sessoes = {}
        self.contador_pedidos = 1000
        self.contador_atendimentos = 0
        self.contador_despachos = 0
        self.filas_atendentes = {
            "Marcos": [],
            "Priscila": [],
            "Camila": [],
        }

    def _gerar_numero_pedido(self) -> str:
        self.contador_pedidos += 1
        return f"#{self.contador_pedidos}"

    def _alocar_entrega(self, sessao: dict, total_final: float) -> dict:
        """Define o veículo (Carro ou Moto) e atribui placa fictícia ao Entregador C. Rápida."""
        self.contador_despachos += 1
        total_itens = sum(item["qtd"] for item in sessao["carrinho"])
        qtd_pizzas = sum(item["qtd"] for item in sessao["carrinho"] if "pizza" in item["chave"])

        # Pedidos maiores (>= R$ 170, >= 3 pizzas ou >= 6 itens) vão de Carro; demais vão de Moto
        veiculo = "Carro" if (total_final >= VALOR_MINIMO_PROMO or qtd_pizzas >= 3 or total_itens >= 6) else "Moto"
        lista_placas = PLACAS_FICTICIAS[veiculo]
        placa = lista_placas[(self.contador_despachos - 1) % len(lista_placas)]

        return {
            "entregador": NOME_ENTREGADOR,
            "veiculo": veiculo,
            "placa": placa,
        }

    def _obter_sessao(self, usuario_id: str) -> dict:
        if usuario_id not in self.sessoes:
            self.sessoes[usuario_id] = {
                "estado": "MENU",
                "numero_pedido": None,
                "ultimo_pedido_finalizado": None,
                "carrinho": [],
                "fila_pendencias": [],
                "itens_pendentes_18": [],
                "bairro": None,
                "frete_base": 0.0,
                "cpf": None,
                "maior_18_validado": False,
                "atendente_escolhido": None,
                "protocolo_atendimento": None,
                "posicao_fila": None,
            }
        return self.sessoes[usuario_id]

    def _garantir_numero_pedido(self, sessao: dict) -> str:
        if not sessao["numero_pedido"]:
            sessao["numero_pedido"] = self._gerar_numero_pedido()
        return sessao["numero_pedido"]

    def _calcular_totais(self, sessao: dict) -> dict:
        """Calcula subtotal, promoção >= R$ 170,00 (frete grátis + 5% OFF) e total final."""
        subtotal = sum(CARDAPIO[i["chave"]]["preco"] * i["qtd"] for i in sessao["carrinho"])
        promo_ativa = subtotal >= VALOR_MINIMO_PROMO
        desconto = round(subtotal * PERCENTUAL_DESCONTO_PROMO, 2) if promo_ativa else 0.0
        frete_cobrado = 0.0 if promo_ativa else sessao["frete_base"]
        total_com_frete = round(subtotal - desconto + frete_cobrado, 2)
        falta_promo = max(0.0, round(VALOR_MINIMO_PROMO - subtotal, 2))

        return {
            "subtotal": subtotal,
            "promo_ativa": promo_ativa,
            "desconto": desconto,
            "frete_cobrado": frete_cobrado,
            "total_com_frete": total_com_frete,
            "falta_promo": falta_promo,
        }

    def _adicionar_item_carrinho(self, sessao: dict, chave: str, qtd: int, obs: str = ""):
        self._garantir_numero_pedido(sessao)
        obs_limpa = obs.strip()
        for item in sessao["carrinho"]:
            if item["chave"] == chave and item["obs"].lower() == obs_limpa.lower():
                item["qtd"] += qtd
                return
        sessao["carrinho"].append({"chave": chave, "qtd": qtd, "obs": obs_limpa})

    def _formatar_lista_categoria(self, categoria: str) -> str:
        linhas = []
        for info in CARDAPIO.values():
            if info["categoria"] == categoria:
                tag_18 = " _(somente +18)_" if info["alcoolico"] else ""
                linhas.append(f"• {info['nome']}: *R$ {info['preco']:.2f}*{tag_18}")
        return "\n".join(linhas)

    def texto_menu_completo(self) -> str:
        comidas_txt = self._formatar_lista_categoria("comida")
        bebidas_txt = self._formatar_lista_categoria("bebida")

        return (
            "🌙 *MENU DA NOITE - LANCHONETE MADEBOT (ITABUNA/BA)*\n\n"
            f"*🍕 COMIDAS*\n{comidas_txt}\n\n"
            f"*🥤 BEBIDAS*\n{bebidas_txt}\n\n"
            "*🛵 FRETE ITABUNA*\n"
            "• Jorge Amado: *GRÁTIS* 🎉 | Centro: R$ 5,00\n"
            "• São Caetano / Conceição: R$ 6,00 | Lomar / Califórnia: R$ 7,00\n"
            "• Santo Antônio: R$ 8,00 | Pedro Jerônimo / Ferrão: R$ 10,00 | Outros: R$ 12,00\n"
            "🎁 *PROMOÇÃO ESPECIAL:* Compras a partir de *R$ 170,00* ganham *FRETE GRÁTIS + 5% DE DESCONTO*!\n\n"
            "💡 *Dicas rápidas (opções funcionais):*\n"
            "• *1* (Comidas) | *2* (Bebidas) | *3* (Atendente)\n"
            "• *adicionar [item]* ou digite direto (ex: _2 pizzas assadas - sem cebola_)\n"
            "• *diminuir 1 [item]* ou *remover [item]* (alterar carrinho)\n"
            "• *carrinho* (ver resumo) | *frete* (consultar entrega) | *fechar* (concluir)\n"
            "• *status* (acompanhar atendimento na fila e entrega do pedido)\n"
            "• *sair* (encerrar conversa)"
        )

    def _resumo_carrinho(self, sessao: dict) -> str:
        if not sessao["carrinho"]:
            if sessao["ultimo_pedido_finalizado"]:
                ult = sessao["ultimo_pedido_finalizado"]
                return (
                    f"Seu carrinho atual está vazio.\n"
                    f"📦 Último pedido finalizado: *{ult['id']}* (Total: R$ {ult['total']:.2f}).\n"
                    "Digite *status* para acompanhar a entrega ou *menu* para iniciar um novo pedido!"
                )
            return "Seu carrinho está vazio no momento. Digite *menu* para escolher algo!"

        num_pedido = self._garantir_numero_pedido(sessao)
        calculo = self._calcular_totais(sessao)
        linhas = [f"🧾 *SEU CARRINHO — PEDIDO {num_pedido}:*"]

        for item in sessao["carrinho"]:
            info = CARDAPIO[item["chave"]]
            valor_item = info["preco"] * item["qtd"]
            obs_txt = f" _(Obs: {item['obs']})_" if item["obs"] else ""
            linhas.append(f"• {item['qtd']}x {info['nome']} = R$ {valor_item:.2f}{obs_txt}")

        linhas.append(f"\nSubtotal dos produtos: *R$ {calculo['subtotal']:.2f}*")

        if calculo["promo_ativa"]:
            linhas.append("🎉 *PROMOÇÃO +R$ 170 ATIVADA!* Frete Grátis + 5% de Desconto!")
            linhas.append(f"🏷️ Desconto (5%): *- R$ {calculo['desconto']:.2f}*")
        else:
            linhas.append(
                f"💡 Faltam *R$ {calculo['falta_promo']:.2f}* para ganhar *Frete Grátis + 5% OFF*!"
            )

        if sessao["bairro"]:
            if calculo["promo_ativa"] or calculo["frete_cobrado"] == 0:
                frete_txt = "GRÁTIS 🎉"
            else:
                frete_txt = f"R$ {calculo['frete_cobrado']:.2f}"
            linhas.append(f"🛵 Entrega ({sessao['bairro']}): *{frete_txt}*")
            linhas.append(f"💰 *TOTAL FINAL: R$ {calculo['total_com_frete']:.2f}*")
        else:
            if calculo["promo_ativa"]:
                linhas.append(f"💰 *TOTAL COM DESCONTO (Frete Grátis): R$ {calculo['total_com_frete']:.2f}*")
            linhas.append("📍 Bairro ainda não informado (informe no fechamento ou digite *frete*).")

        linhas.append(
            "\nOpções: *fechar* | *adicionar [item]* | *diminuir 1 [item]* | "
            "*remover [item]* | *obs [item]: [nota]* | *status* | *sair*"
        )
        return "\n".join(linhas)

    def _consultar_status_geral(self, sessao: dict) -> str:
        linhas = ["📊 *STATUS DO SEU ATENDIMENTO E ENTREGA*\n"]

        # 1. Bloco de Pedido / Entrega
        if sessao["ultimo_pedido_finalizado"]:
            ult = sessao["ultimo_pedido_finalizado"]
            promo_info = " (com 5% OFF + Frete Grátis)" if ult["promo_aplicada"] else ""
            linhas.append(f"📦 *Pedido {ult['id']}:* Saiu para entrega! 🛵💨")
            linhas.append(f"• Bairro de destino: *{ult['bairro']}*")
            linhas.append(f"• Valor total: *R$ {ult['total']:.2f}*{promo_info}")
            linhas.append(f"• Entregador: *{ult['entregador']}*")
            linhas.append(f"• Veículo: *{ult['veiculo']}* | Placa (fictícia): *{ult['placa']}*")
            linhas.append("• Previsão de chegada: *30 a 40 min*\n")
        elif sessao["carrinho"]:
            num_ped = self._garantir_numero_pedido(sessao)
            linhas.append(f"🛒 *Pedido {num_ped}:* Em montagem no carrinho (digite *fechar* para concluir).\n")
        else:
            linhas.append("📦 *Entrega:* Nenhum pedido finalizado ainda.\n")

        # 2. Bloco de Atendimento Humano
        if sessao["protocolo_atendimento"]:
            pos = sessao["posicao_fila"]
            fila_txt = "Você é o próximo!" if pos == 1 else f"{pos - 1} pessoa(s) na frente"
            linhas.append(f"🎧 *Atendimento Humano ({sessao['protocolo_atendimento']}):*")
            linhas.append(f"• Atendente responsável: *{sessao['atendente_escolhido']}*")
            linhas.append(f"• Posição na fila: *{pos}º lugar* ({fila_txt})\n")
        else:
            linhas.append("🎧 *Atendimento Humano:* Nenhum chamado aberto (digite *3* para falar com atendente).\n")

        linhas.append("Digite *menu* para voltar ao cardápio ou *sair* para encerrar.")
        return "\n".join(linhas)

    def _proximo_passo_pos_adicao(self, sessao: dict) -> str:
        if sessao["fila_pendencias"]:
            prox = sessao["fila_pendencias"][0]
            obs_aviso = f" (Obs: _{prox['obs']}_)" if prox["obs"] else ""
            if prox["chave"] == "pizza_indefinida":
                sessao["estado"] = "AGUARDANDO_ESCOLHA_PIZZA"
                return (
                    f"🍕 Você selecionou *{prox['qtd']}x Pizza*{obs_aviso}. Qual opção deseja?\n"
                    "1️⃣ *Pizza Pré-assada* — R$ 30,00 cada\n"
                    "2️⃣ *Pizza Assada na hora* — R$ 49,90 cada\n\n"
                    "Digite *1* (Pré-assada) ou *2* (Assada):"
                )
            if prox["chave"] == "agua_indefinida":
                sessao["estado"] = "AGUARDANDO_ESCOLHA_AGUA"
                return (
                    f"💧 Você selecionou *{prox['qtd']}x Água*{obs_aviso}. Qual você prefere?\n"
                    "1️⃣ *Água sem gás* — R$ 3,00 cada\n"
                    "2️⃣ *Água com gás* — R$ 4,00 cada\n\n"
                    "Digite *1* (Sem gás) ou *2* (Com gás):"
                )

        if sessao["itens_pendentes_18"]:
            if sessao["cpf"]:
                sessao["estado"] = "AGUARDANDO_ANO_NASCIMENTO"
                return "🔞 Seu pedido inclui bebida alcoólica (+18). Digite seu *ano de nascimento* (ex: 1998) para liberar:"
            sessao["estado"] = "AGUARDANDO_CPF_18"
            return "🔞 Seu pedido inclui bebida alcoólica (+18). Para liberar, digite seu *CPF (11 números)*:"

        sessao["estado"] = "MENU"
        return f"🛒 Produto adicionado!\n\n{self._resumo_carrinho(sessao)}"

    def _processar_remocao_ou_diminuicao(self, sessao: dict, msg_raw: str) -> str:
        if not sessao["carrinho"]:
            return "Seu carrinho já está vazio! Nada para remover."

        msg_norm = normalizar_texto(msg_raw)
        eh_diminuir = msg_norm.startswith("diminuir")
        corpo = re.sub(r"^(diminuir|remover|retirar|tirar|excluir)\s+", "", msg_raw.strip(), flags=re.IGNORECASE)

        match_qtd = re.match(r"^(\d+)\s+(.+)$", corpo.strip())
        if match_qtd:
            qtd_remover = int(match_qtd.group(1))
            termo_item = normalizar_texto(match_qtd.group(2))
        else:
            qtd_remover = 1 if eh_diminuir else None
            termo_item = normalizar_texto(corpo)

        chaves_no_carrinho = list({item["chave"] for item in sessao["carrinho"]})
        chaves_compativeis = []

        for chave in chaves_no_carrinho:
            nome_norm = normalizar_texto(CARDAPIO[chave]["nome"])
            if (
                termo_item in chave
                or termo_item in nome_norm
                or ("pizza" in termo_item and "pizza" in chave)
                or ("agua" in termo_item and "agua" in chave)
                or ("hamburguer" in termo_item and "hamburguer" in chave)
                or ("acai" in termo_item and "acai" in chave)
                or ("refri" in termo_item and "refrigerante" in chave)
            ):
                chaves_compativeis.append(chave)

        if not chaves_compativeis:
            return f"Não encontrei *{corpo}* no seu carrinho.\n\n{self._resumo_carrinho(sessao)}"

        if len(chaves_compativeis) > 1:
            opcoes = " ou ".join(f"*{CARDAPIO[c]['nome']}*" for c in chaves_compativeis)
            return f"Você tem mais de um tipo no carrinho ({opcoes}). Especifique qual deseja remover!"

        chave_alvo = chaves_compativeis[0]
        nome_oficial = CARDAPIO[chave_alvo]["nome"]

        restante_para_tirar = qtd_remover
        novo_carrinho = []
        removido_total = 0

        for item in reversed(sessao["carrinho"]):
            if item["chave"] != chave_alvo:
                novo_carrinho.append(item)
                continue

            if restante_para_tirar is None:
                removido_total += item["qtd"]
                continue

            if restante_para_tirar >= item["qtd"]:
                removido_total += item["qtd"]
                restante_para_tirar -= item["qtd"]
            else:
                item["qtd"] -= restante_para_tirar
                removido_total += restante_para_tirar
                restante_para_tirar = 0
                novo_carrinho.append(item)

        sessao["carrinho"] = list(reversed(novo_carrinho))
        if not sessao["carrinho"]:
            sessao["numero_pedido"] = None

        return f"🗑️ Removido(s) *{removido_total}x {nome_oficial}* do carrinho!\n\n{self._resumo_carrinho(sessao)}"

    def _processar_observacao_posterior(self, sessao: dict, msg_raw: str) -> str:
        if not sessao["carrinho"]:
            return "Seu carrinho está vazio. Adicione um produto primeiro!"

        match = re.match(r"^obs(?:ervacao|ervação)?\s+([^:]+):\s*(.+)$", msg_raw.strip(), flags=re.IGNORECASE)
        if not match:
            return "Formato inválido. Use: *obs [produto]: [sua observação]* (ex: _obs pizza: sem cebola_)."

        termo_item = normalizar_texto(match.group(1))
        nova_obs = match.group(2).strip()

        for item in reversed(sessao["carrinho"]):
            nome_norm = normalizar_texto(CARDAPIO[item["chave"]]["nome"])
            if termo_item in item["chave"] or termo_item in nome_norm or (
                "pizza" in termo_item and "pizza" in item["chave"]
            ):
                item["obs"] = nova_obs
                return f"📝 Observação atualizada em *{CARDAPIO[item['chave']]['nome']}*: _{nova_obs}_\n\n{self._resumo_carrinho(sessao)}"

        return f"Não encontrei *{match.group(1).strip()}* no carrinho para adicionar observação."

    def _finalizar_pedido(self, usuario_id: str, sessao: dict) -> str:
        num_pedido = self._garantir_numero_pedido(sessao)
        calculo = self._calcular_totais(sessao)
        entrega = self._alocar_entrega(sessao, calculo["total_com_frete"])
        itens_estruturados = []

        for item in sessao["carrinho"]:
            info = CARDAPIO[item["chave"]]
            sub = info["preco"] * item["qtd"]
            itens_estruturados.append({
                "codigo": item["chave"],
                "nome": info["nome"],
                "qtd": item["qtd"],
                "obs": item["obs"],
                "preco_unit": info["preco"],
                "subtotal": sub,
            })

        cpf_formatado = f"{sessao['cpf'][:3]}.{sessao['cpf'][3:6]}.{sessao['cpf'][6:9]}-{sessao['cpf'][9:]}"

        payload_pedido = {
            "id_pedido": num_pedido,
            "usuario_id": usuario_id,
            "itens": itens_estruturados,
            "subtotal": calculo["subtotal"],
            "desconto": calculo["desconto"],
            "bairro": sessao["bairro"],
            "frete": calculo["frete_cobrado"],
            "total": calculo["total_com_frete"],
            "cpf": sessao["cpf"],
            "entregador": entrega["entregador"],
            "veiculo": entrega["veiculo"],
            "placa": entrega["placa"],
        }
        salvar_pedido_hana(payload_pedido)

        resumo_itens = "\n".join(
            f"  • {i['qtd']}x {i['nome']} (R$ {i['subtotal']:.2f})"
            + (f" — Obs: _{i['obs']}_" if i["obs"] else "")
            for i in itens_estruturados
        )

        sessao["ultimo_pedido_finalizado"] = {
            "id": num_pedido,
            "total": calculo["total_com_frete"],
            "bairro": sessao["bairro"],
            "promo_aplicada": calculo["promo_ativa"],
            "entregador": entrega["entregador"],
            "veiculo": entrega["veiculo"],
            "placa": entrega["placa"],
        }
        sessao["carrinho"] = []
        sessao["numero_pedido"] = None
        sessao["estado"] = "MENU"

        frete_txt = "GRÁTIS 🎉" if calculo["frete_cobrado"] == 0 else f"R$ {calculo['frete_cobrado']:.2f}"
        bloco_promo = ""
        if calculo["promo_ativa"]:
            bloco_promo = (
                f"🎉 *Promoção +R$ 170 aplicada:* Frete Grátis + 5% OFF (-R$ {calculo['desconto']:.2f})\n"
            )

        return (
            f"✅ *PEDIDO CONFIRMADO — NÚMERO {num_pedido}*\n\n"
            f"*Itens:*\n{resumo_itens}\n\n"
            f"• Subtotal: R$ {calculo['subtotal']:.2f}\n"
            f"{bloco_promo}"
            f"• CPF na nota: {cpf_formatado}\n"
            f"• Entrega: {sessao['bairro']} (Frete: {frete_txt})\n"
            f"• Total final: *R$ {calculo['total_com_frete']:.2f}*\n\n"
            f"🛵 *DADOS DA ENTREGA:*\n"
            f"• Entregador: *{entrega['entregador']}*\n"
            f"• Veículo: *{entrega['veiculo']}* | Placa (fictícia): *{entrega['placa']}*\n"
            f"• Previsão de entrega: *30 a 40 min*\n\n"
            f"Digite *status* a qualquer momento para acompanhar ou *sair* para encerrar!"
        )

    def _encaminhar_atendente(self, sessao: dict, nome_cliente: str) -> str:
        atendente = sessao["atendente_escolhido"]
        self.contador_atendimentos += 1
        protocolo = f"ATD-{self.contador_atendimentos:03d}"
        self.filas_atendentes[atendente].append({
            "protocolo": protocolo,
            "cliente": nome_cliente,
        })
        posicao = len(self.filas_atendentes[atendente])
        sessao["protocolo_atendimento"] = protocolo
        sessao["posicao_fila"] = posicao
        sessao["estado"] = "MENU"

        aviso_fila = (
            "Você é o próximo(a) e será atendido(a) em instantes!"
            if posicao == 1
            else f"Há *{posicao - 1} pessoa(s)* na sua frente."
        )

        return (
            f"🎧 *ATENDIMENTO ENCAMINHADO COM SUCESSO!*\n"
            f"• Cliente: *{nome_cliente}*\n"
            f"• Atendente: *{atendente}*\n"
            f"• Número do atendimento: *{protocolo}*\n"
            f"• Lugar na fila: *{posicao}º lugar* ({aviso_fila})\n\n"
            "Digite *status* para acompanhar sua fila, *menu* para o cardápio ou *sair* para encerrar."
        )

    def processar_mensagem(self, usuario_id: str, mensagem_original: str) -> str:
        sessao = self._obter_sessao(usuario_id)
        msg_raw = mensagem_original.strip()
        msg = normalizar_texto(msg_raw)

        # Comandos globais
        if msg in ["sair", "tchau", "exit", "5"]:
            saudacao, _ = pegar_saudacao()
            return f"{saudacao} Obrigado pela preferência! Se bater a fome de novo, o MadeBot tá sempre de prontidão! 🙏🍔"

        if msg in ["cancelar", "voltar", "menu"]:
            sessao["estado"] = "MENU"
            sessao["fila_pendencias"] = []
            sessao["itens_pendentes_18"] = []
            return self.texto_menu_completo()

        # ================= MÁQUINA DE ESTADOS =================
        estado = sessao["estado"]

        if estado == "AGUARDANDO_ESCOLHA_PIZZA":
            pendencia = sessao["fila_pendencias"][0]
            if msg in ["1", "pre", "pre assada", "pre-assada"]:
                chave_pizza = "pizza_pre_assada"
            elif msg in ["2", "assada"]:
                chave_pizza = "pizza_assada"
            else:
                return "Opção inválida. Digite *1* para *Pizza Pré-assada (R$ 30,00)* ou *2* para *Pizza Assada (R$ 49,90)*:"

            sessao["fila_pendencias"].pop(0)
            self._adicionar_item_carrinho(sessao, chave_pizza, pendencia["qtd"], pendencia["obs"])
            return self._proximo_passo_pos_adicao(sessao)

        if estado == "AGUARDANDO_ESCOLHA_AGUA":
            pendencia = sessao["fila_pendencias"][0]
            if msg in ["1", "sem gas", "agua sem gas"]:
                chave_agua = "agua_sem_gas"
            elif msg in ["2", "com gas", "agua com gas"]:
                chave_agua = "agua_gas"
            else:
                return "Opção inválida. Digite *1* para *Água sem gás (R$ 3,00)* ou *2* para *Água com gás (R$ 4,00)*:"

            sessao["fila_pendencias"].pop(0)
            self._adicionar_item_carrinho(sessao, chave_agua, pendencia["qtd"], pendencia["obs"])
            return self._proximo_passo_pos_adicao(sessao)

        if estado == "AGUARDANDO_CPF_18":
            cpf_limpo = re.sub(r"\D", "", msg_raw)
            if not validar_cpf(cpf_limpo):
                return "❌ CPF inválido! Digite um CPF válido com 11 números (ex: 12345678901) ou *cancelar*."
            sessao["cpf"] = cpf_limpo
            sessao["estado"] = "AGUARDANDO_ANO_NASCIMENTO"
            return "✅ CPF válido! Agora informe seu *ano de nascimento* (4 dígitos, ex: 1998) para confirmar maioridade:"

        if estado == "AGUARDANDO_ANO_NASCIMENTO":
            if not re.fullmatch(r"\d{4}", msg):
                return "❌ Ano inválido! Digite apenas o ano com 4 dígitos (ex: 1995)."
            ano = int(msg)
            ano_atual = datetime.now().year
            if ano < 1900 or ano > ano_atual:
                return "❌ Ano fora do intervalo válido. Tente novamente (ex: 1995)."

            idade = ano_atual - ano
            if idade < 18:
                sessao["itens_pendentes_18"] = []
                sessao["estado"] = "MENU"
                return (
                    f"🚫 Você tem {idade} anos. Bebidas alcoólicas são proibidas para menores de 18 anos. "
                    f"Os itens +18 foram descartados!\n\n{self._resumo_carrinho(sessao)}"
                )

            sessao["maior_18_validado"] = True
            for item_18 in sessao["itens_pendentes_18"]:
                self._adicionar_item_carrinho(sessao, item_18["chave"], item_18["qtd"], item_18["obs"])
            sessao["itens_pendentes_18"] = []
            sessao["estado"] = "MENU"
            return f"✅ {idade} anos confirmados — bebida liberada!\n\n{self._resumo_carrinho(sessao)}"

        if estado == "AGUARDANDO_BAIRRO_CONSULTA":
            frete, bairro_fmt = calcular_frete(msg_raw)
            sessao["bairro"] = bairro_fmt
            sessao["frete_base"] = frete
            sessao["estado"] = "MENU"
            if frete == 0:
                return f"🎉 Você é do bairro *{bairro_fmt}*! *FRETE GRÁTIS!* Faça seu pedido quando quiser."
            return (
                f"🛵 Frete padrão para *{bairro_fmt}*: *R$ {frete:.2f}* "
                f"(ou *GRÁTIS + 5% OFF* em compras a partir de R$ 170,00!)."
            )

        if estado == "AGUARDANDO_BAIRRO_FECHAMENTO":
            frete, bairro_fmt = calcular_frete(msg_raw)
            sessao["bairro"] = bairro_fmt
            sessao["frete_base"] = frete
            calculo = self._calcular_totais(sessao)

            if not sessao["cpf"]:
                sessao["estado"] = "AGUARDANDO_CPF_FECHAMENTO"
                if calculo["promo_ativa"]:
                    frete_txt = "GRÁTIS 🎉 (Promoção +R$ 170 ativada + 5% OFF!)"
                elif frete == 0:
                    frete_txt = "GRÁTIS 🎉"
                else:
                    frete_txt = f"R$ {frete:.2f}"
                return f"📍 Bairro *{bairro_fmt}* registrado (Frete: {frete_txt}).\nPara fechar a venda, digite seu *CPF (11 números)*:"
            return self._finalizar_pedido(usuario_id, sessao)

        if estado == "AGUARDANDO_CPF_FECHAMENTO":
            cpf_limpo = re.sub(r"\D", "", msg_raw)
            if not validar_cpf(cpf_limpo):
                return "❌ CPF inválido! Informe os 11 números de um CPF válido para concluir o pedido:"
            sessao["cpf"] = cpf_limpo
            return self._finalizar_pedido(usuario_id, sessao)

        if estado == "AGUARDANDO_ATENDENTE":
            escolhido = next((nome for chave, nome in ATENDENTES.items() if chave in msg), None)
            if not escolhido:
                escolhido = min(self.filas_atendentes, key=lambda k: len(self.filas_atendentes[k]))
            sessao["atendente_escolhido"] = escolhido
            sessao["estado"] = "AGUARDANDO_NOME_CLIENTE"
            return f"🙏 Perfeito! Vou te encaminhar para *{escolhido}*. Qual é o seu nome?"

        if estado == "AGUARDANDO_NOME_CLIENTE":
            return self._encaminhar_atendente(sessao, msg_raw)

        # ================= FLUXO NORMAL (ESTADO == "MENU") =================
        if msg in ["oi", "ola", "bom dia", "boa tarde", "boa noite", "cardapio"]:
            return self.texto_menu_completo()

        if msg == "1":
            comidas_txt = self._formatar_lista_categoria("comida")
            return (
                f"🍕 *COMIDAS DISPONÍVEIS:*\n{comidas_txt}\n\n"
                "👉 Digite seu pedido com observação se quiser (ex: _1 pizza assada - sem cebola e 1 acai_):"
            )

        if msg == "2":
            bebidas_txt = self._formatar_lista_categoria("bebida")
            return (
                f"🥤 *BEBIDAS DISPONÍVEIS:*\n{bebidas_txt}\n\n"
                "👉 Digite seu pedido (ex: _2 refrigerantes e 1 agua com gas_):"
            )

        if msg in ["3", "4", "atendente", "humano"]:
            sessao["estado"] = "AGUARDANDO_ATENDENTE"
            return "👤 Temos *Marcos*, *Priscila* ou *Camila* disponíveis. Com quem você prefere falar?"

        if any(chave in msg for chave in ATENDENTES):
            escolhido = next(nome for chave, nome in ATENDENTES.items() if chave in msg)
            sessao["atendente_escolhido"] = escolhido
            sessao["estado"] = "AGUARDANDO_NOME_CLIENTE"
            return f"🙏 Perfeito! Vou te encaminhar para *{escolhido}*. Qual é o seu nome?"

        if msg in ["frete", "valor do frete", "quanto e o frete", "entrega"]:
            sessao["estado"] = "AGUARDANDO_BAIRRO_CONSULTA"
            return "🛵 Qual é o seu bairro em Itabuna? (Ex: Jorge Amado, Centro, São Caetano, Conceição, Lomar...)"

        if msg in ["carrinho", "pedido", "meu pedido", "resumo", "numero do pedido"]:
            return self._resumo_carrinho(sessao)

        if msg in [
            "status",
            "estatus",
            "status pedido",
            "status entrega",
            "status atendimento",
            "acompanhar",
            "rastrear",
        ]:
            return self._consultar_status_geral(sessao)

        if msg in ["adicionar", "mais", "mais produtos", "adicionar produtos"]:
            return "🛒 Pode mandar o nome e a quantidade dos produtos que deseja adicionar (ex: _2 pizzas assadas e 1 refrigerante_)!"

        if msg in ["limpar", "zerar", "esvaziar"]:
            sessao["carrinho"] = []
            sessao["numero_pedido"] = None
            sessao["bairro"] = None
            sessao["frete_base"] = 0.0
            return "🗑️ Carrinho zerado! Digite *menu* para começar um novo pedido."

        if re.match(r"^(diminuir|remover|retirar|tirar|excluir)\b", msg):
            return self._processar_remocao_ou_diminuicao(sessao, msg_raw)

        if re.match(r"^obs(?:ervacao|ervação)?\b", msg):
            return self._processar_observacao_posterior(sessao, msg_raw)

        if msg in ["sim", "fechar", "finalizar", "concluir", "confirmar"]:
            if not sessao["carrinho"]:
                return "Seu carrinho ainda está vazio! Escolha um item do *menu* antes de confirmar."
            if not sessao["bairro"]:
                sessao["estado"] = "AGUARDANDO_BAIRRO_FECHAMENTO"
                return "📍 Para calcular o total final e despachar a entrega, qual é o seu *bairro* em Itabuna?"
            if not sessao["cpf"]:
                sessao["estado"] = "AGUARDANDO_CPF_FECHAMENTO"
                return "📄 Para fechar a venda, informe seu *CPF (11 números)*:"
            return self._finalizar_pedido(usuario_id, sessao)

        # Identificação de itens do cardápio (incluindo "adicionar 2 pizzas...")
        itens_detectados = extrair_itens_com_obs(msg_raw)
        if itens_detectados:
            for item in itens_detectados:
                chave = item["chave"]
                if chave in ["pizza_indefinida", "agua_indefinida"]:
                    sessao["fila_pendencias"].append(item)
                elif CARDAPIO[chave]["alcoolico"] and not sessao["maior_18_validado"]:
                    sessao["itens_pendentes_18"].append(item)
                else:
                    self._adicionar_item_carrinho(sessao, chave, item["qtd"], item["obs"])

            return self._proximo_passo_pos_adicao(sessao)

        return (
            "🤔 Não entendi. Digite *1* (Comidas), *2* (Bebidas), *3* (Atendente), "
            "*frete*, *carrinho*, *status*, *menu* ou *sair*."
        )


# ==============================================================================
# CAMADA 5: EXECUÇÃO LOCAL NO TERMINAL
# ==============================================================================
def iniciar_terminal():
    bot = MadeBot()
    agora = datetime.now()
    saudacao, periodo = pegar_saudacao()
    tempo = pegar_tempo_itabuna()

    print(f"🤖 MadeBot: {saudacao} Bem-vindo(a) à Lanchonete MadeBot — onde a fome perde e a barriga vence! 😋")
    print(f"🤖 MadeBot: Agora são {agora.strftime('%H:%M')} da {periodo} e está fazendo {tempo} em Itabuna-BA.")
    print("🤖 MadeBot: Digite 'menu' para ver o cardápio, 'status' para acompanhar ou 'sair' para encerrar.\n")

    while True:
        entrada = input("Você: ").strip()
        if not entrada:
            continue
        resposta = bot.processar_mensagem("cliente_terminal", entrada)
        print(f"\n🤖 MadeBot:\n{resposta}\n")
        if normalizar_texto(entrada) in ["sair", "tchau", "exit", "5"]:
            break


if __name__ == "__main__":
    iniciar_terminal()