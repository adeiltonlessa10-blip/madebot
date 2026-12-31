# ==============================================================================
# PROJETO: MadBot - Motor Conversacional de Delivery e Atendimento (Itabuna/BA)
# NÍVEL: Pleno (Arquitetura em Camadas, PostgreSQL Cloud, ViaCEP & WhatsApp API)
# ==============================================================================

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import io
import hmac
import json
import logging
import os
import queue
import re
import sys
import threading
import time
from typing import Any, Optional
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

from madebot.dinheiro import arredondar, como_float, para_decimal
from madebot.pix import crc16_ccitt  # noqa: F401  (reexportado)
from madebot.pix import gerar_payload_pix as _gerar_payload_pix_modulo
from madebot.pix import gerar_qrcode_pix_png as _gerar_qrcode_pix_png_modulo
from madebot.status import ALIASES_STATUS as _ALIASES_STATUS
from madebot.status import STATUS_PEDIDO

# Configuração de log estruturado para observabilidade em produção
logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("MadBot")


# ==============================================================================
# CAMADA 1: MODELOS DE DOMÍNIO, CATÁLOGO E REGRAS DE NEGÓCIO
# ==============================================================================
class EstadoConversa(str, Enum):
    """Define todos os estados possíveis da máquina de estados do MadBot."""
    MENU = "MENU"
    AGUARDANDO_DADOS_CADASTRO = "AGUARDANDO_DADOS_CADASTRO"
    AGUARDANDO_NUMERO_ANOTACAO_ENDERECO = "AGUARDANDO_NUMERO_ANOTACAO_ENDERECO"
    AGUARDANDO_ACAO_POS_CADASTRO = "AGUARDANDO_ACAO_POS_CADASTRO"
    AGUARDANDO_EDICAO_CADASTRO = "AGUARDANDO_EDICAO_CADASTRO"
    AGUARDANDO_CONFIRMACAO_REMOCAO_CADASTRO = "AGUARDANDO_CONFIRMACAO_REMOCAO_CADASTRO"
    AGUARDANDO_ESCOLHA_PIZZA = "AGUARDANDO_ESCOLHA_PIZZA"
    AGUARDANDO_ESCOLHA_AGUA = "AGUARDANDO_ESCOLHA_AGUA"
    AGUARDANDO_CPF_18 = "AGUARDANDO_CPF_18"
    AGUARDANDO_ANO_NASCIMENTO = "AGUARDANDO_ANO_NASCIMENTO"
    AGUARDANDO_BAIRRO_CONSULTA = "AGUARDANDO_BAIRRO_CONSULTA"
    AGUARDANDO_BAIRRO_FECHAMENTO = "AGUARDANDO_BAIRRO_FECHAMENTO"
    AGUARDANDO_CPF_FECHAMENTO = "AGUARDANDO_CPF_FECHAMENTO"
    AGUARDANDO_FORMA_PAGAMENTO = "AGUARDANDO_FORMA_PAGAMENTO"
    AGUARDANDO_PARCELAS_CREDITO = "AGUARDANDO_PARCELAS_CREDITO"
    AGUARDANDO_ATENDENTE = "AGUARDANDO_ATENDENTE"
    AGUARDANDO_NOME_CLIENTE = "AGUARDANDO_NOME_CLIENTE"


@dataclass(frozen=True)
class Produto:
    """Representa um item imutável do catálogo oficial da lanchonete."""
    chave: str
    nome: str
    preco: float
    categoria: str  # "comida" ou "bebida"
    alcoolico: bool = False


@dataclass
class ItemCarrinho:
    """Representa um item já validado e adicionado ao carrinho do cliente."""
    chave: str
    qtd: int
    obs: str = ""


@dataclass
class ItemExtraido:
    """Representa uma intenção de item capturada pelo parser de texto natural."""
    chave: str
    qtd: int
    obs: str = ""


@dataclass
class ClienteCadastro:
    """Representa o cadastro persistido do cliente identificado pelo CPF."""
    cpf: str
    apelido: str
    data_nascimento: str  # Formato DD/MM/AAAA
    cep: str = ""
    logradouro: str = ""
    bairro: str = ""
    numero_casa: str = ""
    anotacao_entrega: str = ""
    telefone_whatsapp: Optional[str] = None
    criado_em: Optional[str] = None
    atualizado_em: Optional[str] = None

    def formatar_endereco_completo(self) -> str:
        """Monta o endereço completo formatado para entrega e comprovantes."""
        partes: list[str] = []
        if self.logradouro:
            num_txt = f", Nº {self.numero_casa}" if self.numero_casa else ""
            partes.append(f"{self.logradouro}{num_txt}")
        elif self.numero_casa:
            partes.append(f"Nº {self.numero_casa}")

        if self.bairro:
            partes.append(f"Bairro {self.bairro}")

        if self.cep:
            partes.append(f"CEP {formatar_cep(self.cep)}")

        partes.append("Itabuna-BA")
        base = " — ".join(partes)
        if self.anotacao_entrega:
            return f"{base} (Obs. entrega: {self.anotacao_entrega})"
        return base


@dataclass
class PedidoFinalizado:
    """Snapshot dos dados de um pedido concluído (em sessão ou histórico do banco)."""
    id_pedido: str
    total: float
    bairro: str
    promo_aplicada: bool
    forma_pagamento: str
    parcelas: int
    entregador: str
    veiculo: str
    placa: str
    endereco_entrega: str = ""
    itens: list[ItemCarrinho] = field(default_factory=list)
    criado_em: Optional[str] = None
    status: str = "recebido"


@dataclass
class SessaoCliente:
    """Mantém o contexto isolado de cada usuário durante a conversa."""
    estado: EstadoConversa = EstadoConversa.MENU
    numero_pedido: Optional[str] = None
    ultimo_pedido_finalizado: Optional[PedidoFinalizado] = None
    cadastro: Optional[ClienteCadastro] = None
    carrinho: list[ItemCarrinho] = field(default_factory=list)
    fila_pendencias: list[ItemExtraido] = field(default_factory=list)
    itens_pendentes_18: list[ItemExtraido] = field(default_factory=list)
    bairro: Optional[str] = None
    endereco_entrega: Optional[str] = None
    frete_base: float = 0.0
    cpf: Optional[str] = None
    maior_18_validado: bool = False
    forma_pagamento: Optional[str] = None
    parcelas: int = 1
    atendente_escolhido: Optional[str] = None
    protocolo_atendimento: Optional[str] = None
    posicao_fila: Optional[int] = None
    telefone_whatsapp: Optional[str] = None
    pix_pendente: Optional[tuple[str, float]] = None
    atendimento_humano_ativo: bool = False
    atendente_numero: Optional[str] = None
    nome_cliente_atendimento: Optional[str] = None
    localizacao: Optional[dict[str, Any]] = None

    def limpar_carrinho(self) -> None:
        """Reseta todos os dados do pedido em andamento, preservando cadastro e histórico."""
        self.carrinho.clear()
        self.fila_pendencias.clear()
        self.itens_pendentes_18.clear()
        self.numero_pedido = None
        self.forma_pagamento = None
        self.parcelas = 1

    def desvincular_cadastro(self) -> None:
        """Remove os dados cadastrais da sessão ativa após exclusão no banco."""
        self.cadastro = None
        self.cpf = None
        self.maior_18_validado = False
        self.ultimo_pedido_finalizado = None
        self.endereco_entrega = None


# --- REGISTRO DO CATÁLOGO E TABELAS OPERACIONAIS ---
CARDAPIO: dict[str, Produto] = {}
_PADROES_ESPECIFICOS: list[tuple[str, str]] = []
_PADROES_GENERICOS: list[tuple[str, str]] = [
    ("pizza_indefinida", r"(?:(\d+)\s*)?pizzas?\b"),
    ("agua_indefinida", r"(?:(\d+)\s*)?aguas?\b"),
]


def registrar_produto(
    chave: str,
    nome: str,
    preco: float,
    categoria: str,
    padroes_regex: list[str],
    alcoolico: bool = False,
) -> None:
    """Registra um produto no catálogo e vincula seus padrões de reconhecimento (Regex)."""
    CARDAPIO[chave] = Produto(
        chave=chave,
        nome=nome,
        preco=float(preco),
        categoria=categoria,
        alcoolico=alcoolico,
    )
    for padrao in padroes_regex:
        _PADROES_ESPECIFICOS.append((chave, padrao))


# Cadastro de Comidas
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

# Cadastro de Bebidas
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

# Constantes de Negócio, Pagamento, Restrição +18 e Logística (Itabuna/BA)
VALOR_MINIMO_PROMO: float = 170.00
PERCENTUAL_DESCONTO_PROMO: float = 0.05  # 5% de desconto
FRETE_BAIRRO_GRATIS: str = "jorge amado"
FRETE_TAXA_FIXA_DEMAIS_BAIRROS: float = 12.00

LIMITE_BEBIDA_ALCOOLICA_POR_CPF: int = 2
LIMITE_CREDITO_2X: float = 80.00
LIMITE_CREDITO_3X: float = 140.00
# Chave Pix configurada SOMENTE por variavel de ambiente (PIX_KEY).
# Sem PIX_KEY definida, o bloco Pix informa indisponibilidade em vez de
# expor uma chave fixa no codigo-fonte publico.
CHAVE_PIX_LANCHONETE: str = os.getenv("PIX_KEY", "").strip()

# Todos os bairros oficiais e populares de Itabuna-BA:
# Regra: APENAS Jorge Amado possui frete grátis (R$ 0,00); todos os outros = R$ 12,00.
BAIRROS_ITABUNA: dict[str, tuple[str, float]] = {
    "jorge amado": ("Jorge Amado", 0.00),
    "alto maron": ("Alto Maron", 12.00),
    "antique": ("Antique", 12.00),
    "banco raso": ("Banco Raso", 12.00),
    "bananeira": ("Bananeira", 12.00),
    "bnh": ("BNH", 12.00),
    "california": ("Califórnia", 12.00),
    "carlos silva": ("Carlos Silva", 12.00),
    "castalia": ("Castália", 12.00),
    "centro": ("Centro", 12.00),
    "centro comercial": ("Centro Comercial", 12.00),
    "conceicao": ("Conceição", 12.00),
    "corbiniano freire": ("Corbiniano Freire", 12.00),
    "daniel gomes": ("Daniel Gomes", 12.00),
    "fatima": ("Fátima", 12.00),
    "ferradas": ("Ferradas", 12.00),
    "ferrao": ("Ferrão", 12.00),
    "fonseca": ("Fonseca", 12.00),
    "goes calmon": ("Góes Calmon", 12.00),
    "henriqueta prates": ("Henriqueta Prates", 12.00),
    "hidroeletrica": ("Hidroelétrica", 12.00),
    "itabunao": ("Itabunão", 12.00),
    "jacana": ("Jaçanã", 12.00),
    "jardim america": ("Jardim América", 12.00),
    "jardim cordier": ("Jardim Cordier", 12.00),
    "jardim grapiuna": ("Jardim Grapiúna", 12.00),
    "jardim itabuna": ("Jardim Itabuna", 12.00),
    "jardim primavera": ("Jardim Primavera", 12.00),
    "jardim vitoria": ("Jardim Vitória", 12.00),
    "joao soares": ("João Soares", 12.00),
    "lomanto": ("Lomanto", 12.00),
    "lomar": ("Lomar", 12.00),
    "loteamento bahia": ("Loteamento Bahia", 12.00),
    "loteamento gegeu rocha": ("Loteamento Gegeu Rocha", 12.00),
    "loteamento itamaraca": ("Loteamento Itamaracá", 12.00),
    "loteamento morumbi": ("Loteamento Morumbi", 12.00),
    "loteamento niteroi": ("Loteamento Niterói", 12.00),
    "loteamento paraiso": ("Loteamento Paraíso", 12.00),
    "loteamento santa clara": ("Loteamento Santa Clara", 12.00),
    "loteamento sao jose": ("Loteamento São José", 12.00),
    "loteamento sinval palmeira": ("Loteamento Sinval Palmeira", 12.00),
    "mangabinha": ("Mangabinha", 12.00),
    "maria matos": ("Maria Matos", 12.00),
    "maria pinheiro": ("Maria Pinheiro", 12.00),
    "monte cristo": ("Monte Cristo", 12.00),
    "mutirao": ("Mutirão", 12.00),
    "nossa senhora das gracas": ("Nossa Senhora das Graças", 12.00),
    "nova california": ("Nova Califórnia", 12.00),
    "nova esperanca": ("Nova Esperança", 12.00),
    "nova ferradas": ("Nova Ferradas", 12.00),
    "nova itabuna": ("Nova Itabuna", 12.00),
    "novo horizonte": ("Novo Horizonte", 12.00),
    "novo jacana": ("Novo Jaçanã", 12.00),
    "novo lomanto": ("Novo Lomanto", 12.00),
    "novo sao caetano": ("Novo São Caetano", 12.00),
    "odilon": ("Odilon", 12.00),
    "parque boa vista": ("Parque Boa Vista", 12.00),
    "parque santa clara": ("Parque Santa Clara", 12.00),
    "parque verde": ("Parque Verde", 12.00),
    "pedro jeronimo": ("Pedro Jerônimo", 12.00),
    "pontalzinho": ("Pontalzinho", 12.00),
    "primavera": ("Primavera", 12.00),
    "roca do povo": ("Roça do Povo", 12.00),
    "santa catarina": ("Santa Catarina", 12.00),
    "santa clara": ("Santa Clara", 12.00),
    "santa ines": ("Santa Inês", 12.00),
    "santo antonio": ("Santo Antônio", 12.00),
    "sao caetano": ("São Caetano", 12.00),
    "sao judas tadeu": ("São Judas Tadeu", 12.00),
    "sao lourenco": ("São Lourenço", 12.00),
    "sao pedro": ("São Pedro", 12.00),
    "sao roque": ("São Roque", 12.00),
    "sarinha alcantara": ("Sarinha Alcântara", 12.00),
    "sinval palmeira": ("Sinval Palmeira", 12.00),
    "tocaia": ("Tocaia", 12.00),
    "urbis iv": ("Urbis IV", 12.00),
    "vila analia": ("Vila Anália", 12.00),
    "vila das dores": ("Vila das Dores", 12.00),
    "vila zara": ("Vila Zara", 12.00),
    "zildolandia": ("Zildolândia", 12.00),
    "zizo": ("Zizo", 12.00),
}

ATENDENTES: dict[str, str] = {
    "marcos": "Marcos",
    "priscila": "Priscila",
    "camila": "Camila",
}

# Status reais do pedido: ver madebot/status.py (STATUS_PEDIDO importado).
# A equipe avanca o status pelo WhatsApp: "admin status #1001 em_preparo"
# (numeros em ADMIN_WHATSAPP_NUMBERS ou ATENDENTES_WHATSAPP).


def numeros_atendentes() -> dict[str, str]:
    """ATENDENTES_WHATSAPP='Marcos:5573999999999,Priscila:5573888888888'."""
    resultado: dict[str, str] = {}
    for parte in os.getenv("ATENDENTES_WHATSAPP", "").split(","):
        if ":" in parte:
            nome, numero = parte.split(":", 1)
            numero_limpo = re.sub(r"\D", "", numero)
            if nome.strip() and numero_limpo:
                resultado[normalizar_texto(nome)] = numero_limpo
    return resultado


def numeros_equipe() -> set[str]:
    """Numeros autorizados a comandar o bot (admins + atendentes)."""
    numeros = {
        re.sub(r"\D", "", n)
        for n in os.getenv("ADMIN_WHATSAPP_NUMBERS", "").split(",")
        if re.sub(r"\D", "", n)
    }
    numeros.update(numeros_atendentes().values())
    return numeros

NOME_ENTREGADOR: str = "Entregador C. Rápida"
PLACAS_FICTICIAS: dict[str, list[str]] = {
    "Moto": ["RPK-4B29", "PLX-8J14", "MDE-9A41"],
    "Carro": ["QTS-7E52", "BRA-3C88", "JTB-5D10"],
}


# ==============================================================================
# CAMADA 2: UTILITÁRIOS DE TEXTO, VALIDAÇÃO, CEP, CADASTRO E PARSER DE PEDIDOS
# ==============================================================================
def normalizar_texto(texto: str) -> str:
    """Converte para minúsculas, remove espaços excedentes e elimina acentos."""
    sem_acento = unicodedata.normalize("NFD", texto.lower().strip())
    return "".join(ch for ch in sem_acento if unicodedata.category(ch) != "Mn")


def formatar_cpf(cpf_limpo: str) -> str:
    """Formata 11 dígitos numéricos no padrão 000.000.000-00."""
    digitos = re.sub(r"\D", "", cpf_limpo)
    if len(digitos) != 11:
        return cpf_limpo
    return f"{digitos[:3]}.{digitos[3:6]}.{digitos[6:9]}-{digitos[9:]}"


def mascarar_cpf(cpf_limpo: str) -> str:
    """Mascara o CPF para exibicao (ex.: ***.456.789-**), sem expor o numero completo."""
    digitos = re.sub(r"\D", "", cpf_limpo or "")
    if len(digitos) != 11:
        return "***.***.***-**"
    return f"***.{digitos[3:6]}.{digitos[6:9]}-**"


def _normalizar_telefone(telefone: Optional[str]) -> str:
    """Normaliza telefone brasileiro para DDD + numero (remove +55 quando presente)."""
    digitos = re.sub(r"\D", "", telefone or "")
    if len(digitos) > 11 and digitos.startswith("55"):
        digitos = digitos[2:]
    return digitos


def telefones_iguais(a: Optional[str], b: Optional[str]) -> bool:
    """True somente se ambos os telefones existem e sao o mesmo numero."""
    na, nb = _normalizar_telefone(a), _normalizar_telefone(b)
    return bool(na) and bool(nb) and na == nb


def formatar_cep(cep_limpo: str) -> str:
    """Formata 8 dígitos numéricos no padrão 00000-000."""
    digitos = re.sub(r"\D", "", cep_limpo)
    if len(digitos) != 8:
        return cep_limpo
    return f"{digitos[:5]}-{digitos[5:]}"


def validar_cpf(cpf: str) -> bool:
    """Valida os dígitos verificadores do CPF brasileiro."""
    cpf_limpo = re.sub(r"\D", "", cpf)
    if len(cpf_limpo) != 11 or cpf_limpo == cpf_limpo[0] * 11:
        return False

    for tamanho_base in (9, 10):
        soma = sum(
            int(cpf_limpo[i]) * ((tamanho_base + 1) - i)
            for i in range(tamanho_base)
        )
        digito = (soma * 10) % 11
        digito = 0 if digito == 10 else digito
        if digito != int(cpf_limpo[tamanho_base]):
            return False

    return True


def validar_cep(cep: str) -> bool:
    """Valida se o CEP possui exatamente 8 dígitos numéricos."""
    cep_limpo = re.sub(r"\D", "", cep)
    return len(cep_limpo) == 8 and cep_limpo != "00000000"


def consultar_cep_localizacao(cep: str) -> dict[str, str]:
    """
    Consulta a localização exata pelo CEP via API ViaCEP com fallback resiliente
    para Itabuna-BA (faixa 45600-000 a 45613-999).
    """
    cep_limpo = re.sub(r"\D", "", cep)
    url = f"https://viacep.com.br/ws/{cep_limpo}/json/"
    req = urllib.request.Request(url, headers={"User-Agent": "MadBot/4.0"})
    try:
        with urllib.request.urlopen(req, timeout=4) as resposta:
            dados = json.loads(resposta.read().decode("utf-8"))
            if not dados.get("erro"):
                logradouro = (dados.get("logradouro") or "").strip()
                bairro_api = (dados.get("bairro") or "").strip()
                cidade = (dados.get("localidade") or "Itabuna").strip()
                uf = (dados.get("uf") or "BA").strip()

                if bairro_api:
                    _, bairro_fmt = calcular_frete(bairro_api)
                else:
                    bairro_fmt = "Centro"

                return {
                    "cep": cep_limpo,
                    "logradouro": logradouro or f"Área atendida CEP {formatar_cep(cep_limpo)}",
                    "bairro": bairro_fmt,
                    "cidade": cidade,
                    "uf": uf,
                    "origem": "ViaCEP",
                }
    except (urllib.error.URLError, json.JSONDecodeError, KeyError, TimeoutError) as erro:
        logger.warning("Fallback local ao consultar CEP %s: %s", cep_limpo, erro)

    # Fallback local inteligente para faixa de CEP de Itabuna-BA
    bairro_fallback = "Jorge Amado" if cep_limpo in ("45611000", "45611010", "45611020") else "Centro"
    return {
        "cep": cep_limpo,
        "logradouro": f"Logradouro CEP {formatar_cep(cep_limpo)}",
        "bairro": bairro_fallback,
        "cidade": "Itabuna",
        "uf": "BA",
        "origem": "Local",
    }


def validar_data_nascimento(data_str: str) -> tuple[bool, str, int]:
    """
    Valida uma data no formato DD/MM/AAAA (aceita '/', '-' ou '.').
    Retorna (valida, data_normalizada_dd_mm_aaaa, idade_anos).
    """
    match = re.fullmatch(r"(\d{2})[/\-.](\d{2})[/\-.](\d{4})", data_str.strip())
    if not match:
        return False, "", 0

    dia, mes, ano = int(match.group(1)), int(match.group(2)), int(match.group(3))
    try:
        nascimento = date(ano, mes, dia)
    except ValueError:
        return False, "", 0

    hoje = date.today()
    if nascimento > hoje or (hoje.year - nascimento.year) > 120:
        return False, "", 0

    idade = hoje.year - nascimento.year - (
        (hoje.month, hoje.day) < (nascimento.month, nascimento.day)
    )
    return True, f"{dia:02d}/{mes:02d}/{ano:04d}", idade


def parse_cadastro_linha_unica(
    texto: str,
) -> tuple[Optional[str], Optional[str], Optional[str], Optional[str], Optional[str]]:
    """
    Extrai [apelido, cpf_limpo, data_nascimento, cep_limpo, mensagem_erro] de uma linha.
    Exemplo aceito: 'João Silva 12345678901 15/05/1995 45600-080'.
    """
    bruto = texto.strip()

    # 1. Extrai data de nascimento (DD/MM/AAAA, DD-MM-AAAA ou DD.MM.AAAA)
    match_data = re.search(r"\b(\d{2}[/\-.]\d{2}[/\-.]\d{4})\b", bruto)
    if not match_data:
        return (
            None,
            None,
            None,
            None,
            "❌ Não encontrei a *data de nascimento* no formato DD/MM/AAAA (ex: `15/05/1995`).",
        )

    data_valida, data_fmt, _ = validar_data_nascimento(match_data.group(1))
    if not data_valida:
        return (
            None,
            None,
            None,
            None,
            "❌ Data de nascimento inválida! Informe uma data real no formato `DD/MM/AAAA`.",
        )

    sem_data = bruto[: match_data.start()] + " " + bruto[match_data.end() :]

    # 2. Extrai CPF (11 dígitos com ou sem máscara)
    match_cpf = re.search(r"(?<!\d)(\d{3}\.?\d{3}\.?\d{3}-?\d{2})(?!\d)", sem_data)
    if not match_cpf:
        return (
            None,
            None,
            None,
            None,
            "❌ Não encontrei um *CPF* com 11 dígitos na linha (ex: `12345678901`).",
        )

    cpf_limpo = re.sub(r"\D", "", match_cpf.group(1))
    if not validar_cpf(cpf_limpo):
        return (
            None,
            None,
            None,
            None,
            "❌ O CPF informado é inválido! Verifique os 11 dígitos e tente novamente.",
        )

    sem_cpf = sem_data[: match_cpf.start()] + " " + sem_data[match_cpf.end() :]

    # 3. Extrai CEP (8 dígitos com ou sem hífen, ex: 45600-080 ou 45600080)
    match_cep = re.search(r"(?<!\d)(\d{5}-?\d{3})(?!\d)", sem_cpf)
    if not match_cep:
        return (
            None,
            None,
            None,
            None,
            "❌ Não encontrei o *CEP* (8 dígitos) na linha (ex: `45600-080`).",
        )

    cep_limpo = re.sub(r"\D", "", match_cep.group(1))
    if not validar_cep(cep_limpo):
        return (
            None,
            None,
            None,
            None,
            "❌ O CEP informado é inválido! Digite um CEP válido com 8 números (ex: `45600-080`).",
        )

    sem_cep = sem_cpf[: match_cep.start()] + " " + sem_cpf[match_cep.end() :]

    # 4. O texto restante é como a pessoa quer ser chamada
    apelido = re.sub(r"[,;|/\-]+", " ", sem_cep)
    apelido = re.sub(r"\s+", " ", apelido).strip()

    if len(apelido) < 2 or not re.search(r"[A-Za-zÀ-ÖØ-öø-ÿ]", apelido):
        return (
            None,
            None,
            None,
            None,
            "❌ Informe também *como deseja ser chamado(a)* na mesma linha (mínimo 2 letras).",
        )

    return apelido.title(), cpf_limpo, data_fmt, cep_limpo, None


def calcular_max_parcelas_credito(valor_total: float) -> int:
    """Define o limite máximo de parcelas sem juros no Cartão de Crédito."""
    if valor_total >= LIMITE_CREDITO_3X:
        return 3
    if valor_total > LIMITE_CREDITO_2X:
        return 2
    return 1


def gerar_payload_pix(id_pedido: str, valor_total: float) -> str:
    """Payload Pix Copia e Cola (EMVCo) com CRC16 valido (madebot/pix.py)."""
    return _gerar_payload_pix_modulo(CHAVE_PIX_LANCHONETE, id_pedido, valor_total)


def gerar_qrcode_pix_png(id_pedido: str, valor_total: float) -> Optional[bytes]:
    """Imagem PNG real do QR Code Pix (madebot/pix.py)."""
    return _gerar_qrcode_pix_png_modulo(CHAVE_PIX_LANCHONETE, id_pedido, valor_total)


def gerar_bloco_qrcode_pix(id_pedido: str, valor_total: float) -> str:
    """Bloco de texto do Pix; a imagem do QR vai separada pelo WhatsApp."""
    if not CHAVE_PIX_LANCHONETE:
        return (
            "⚠️ *Pix temporariamente indisponível:* a chave Pix da loja ainda não foi "
            "configurada (variável de ambiente PIX_KEY). Escolha outra forma de "
            "pagamento ou fale com um atendente.\n"
        )
    return (
        "📲 *PAGAMENTO VIA PIX:*\n"
        f"• *Chave Pix:* `{CHAVE_PIX_LANCHONETE}`\n"
        f"• *Valor exato:* R$ {valor_total:.2f}\n"
        f"• *Pix Copia e Cola:*\n`{gerar_payload_pix(id_pedido, valor_total)}`\n"
        "_Assim que o pagamento cair, a loja confirma e o preparo começa. "
        "Digite *status* para acompanhar._\n"
    )


def pegar_saudacao() -> tuple[str, str, str]:
    """Retorna a saudação oficial da lanchonete virtual Madbot conforme o horário local."""
    hora_atual = datetime.now().hour
    if 5 <= hora_atual < 12:
        return (
            "Bom dia! seja bem-vindo a lanchonete virtual Madbot! obrigado pela preferencia.",
            "manhã",
            "☀️",
        )
    if 12 <= hora_atual < 18:
        return (
            "Boa tarde! seja bem-vindo a lanchonete virtual Madbot! obrigado pela preferencia.",
            "tarde",
            "🌤️",
        )
    return (
        "Boa noite! seja bem-vindo a lanchonete virtual Madbot! obrigado pela preferencia.",
        "noite",
        "🌙",
    )


def pegar_tempo_itabuna() -> str:
    """Consulta a condição climática atual de Itabuna-BA com fallback resiliente."""
    url = "https://wttr.in/Itabuna?format=j1"
    req = urllib.request.Request(url, headers={"User-Agent": "MadBot/4.0"})
    try:
        with urllib.request.urlopen(req, timeout=4) as resposta:
            dados = json.loads(resposta.read().decode("utf-8"))
            condicao_atual = dados["current_condition"][0]
            temp = condicao_atual["temp_C"]
            desc = condicao_atual["weatherDesc"][0]["value"]
            return f"{temp}°C ({desc})"
    except (urllib.error.URLError, json.JSONDecodeError, KeyError, TimeoutError) as erro:
        logger.warning("Falha ao consultar clima externo: %s", erro)
        return "26°C (Parcialmente nublado)"


def calcular_frete(bairro_digitado: str) -> tuple[float, str]:
    """
    Calcula a taxa de entrega para qualquer bairro de Itabuna-BA:
    - ÚNICO bairro com frete grátis: Jorge Amado (R$ 0,00)
    - Todos os demais bairros de Itabuna-BA: taxa fixa de R$ 12,00
    """
    bairro_norm = normalizar_texto(bairro_digitado)
    if not bairro_norm:
        return FRETE_TAXA_FIXA_DEMAIS_BAIRROS, "Itabuna"

    # Ordena chaves da maior para a menor para evitar captura parcial (ex: 'novo sao caetano' antes de 'sao caetano')
    for chave in sorted(BAIRROS_ITABUNA.keys(), key=len, reverse=True):
        if chave in bairro_norm:
            nome_oficial, valor = BAIRROS_ITABUNA[chave]
            return valor, nome_oficial

    return FRETE_TAXA_FIXA_DEMAIS_BAIRROS, bairro_digitado.strip().title()


def _separar_item_e_observacao(segmento_original: str) -> tuple[str, str]:
    """Isola a descrição do produto de eventuais observações do cliente."""
    match_paren = re.search(r"\(([^)]+)\)", segmento_original)
    if match_paren:
        obs = match_paren.group(1).strip()
        parte_item = re.sub(r"\([^)]+\)", "", segmento_original).strip()
        return parte_item, obs

    match_sep = re.search(
        r"(?:^|\s+)(?:-\s+|\bobs(?:ervacao|ervação)?\s*[:\-]\s*)(.+)$",
        segmento_original,
        flags=re.IGNORECASE,
    )
    if match_sep:
        obs = match_sep.group(1).strip()
        parte_item = segmento_original[: match_sep.start()].strip()
        return parte_item, obs

    return segmento_original.strip(), ""


def extrair_itens_com_obs(texto_original: str) -> list[ItemExtraido]:
    """Analisa uma frase em linguagem natural e extrai produtos, quantidades e observações."""
    texto_limpo = re.sub(
        r"^(?:quero|queria|me\s+ve|me\s+vê|manda|adicionar|adiciona|coloca|mais|incluir)\s+",
        "",
        texto_original.strip(),
        flags=re.IGNORECASE,
    )
    segmentos = re.split(r"[,;\n+]+|\s+e\s+(?=\d)", texto_limpo)
    padroes_completos = _PADROES_ESPECIFICOS + _PADROES_GENERICOS
    resultados: list[ItemExtraido] = []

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
                    resultados.append(ItemExtraido(chave=chave, qtd=qtd, obs=obs))
            texto_norm = re.sub(padrao, " ", texto_norm)

    return resultados


# ==============================================================================
# CAMADA 3: REPOSITÓRIO DE PERSISTÊNCIA EM NUVEM (POSTGRESQL)
# ==============================================================================
# A URL do PostgreSQL vem SOMENTE de variavel de ambiente
# (DATABASE_URL ou POSTGRES_CLOUD_URL). Nunca cole credenciais neste arquivo:
# o repositorio e publico. Sem a variavel, o bot usa o fallback em memoria.
POSTGRES_CLOUD_URL: str = (
    os.getenv("DATABASE_URL") or os.getenv("POSTGRES_CLOUD_URL") or ""
).strip()


class RepositorioPostgres:
    """
    Repositório transacional para PostgreSQL em Nuvem.
    Cria e migra automaticamente as tabelas 'clientes' e 'pedidos' na nuvem.
    Se a URL placeholder ainda não tiver sido substituída por credenciais reais,
    opera de forma transparente em memória local sem interromper o atendimento.
    """

    def __init__(self, database_url: Optional[str] = None) -> None:
        self.database_url = (database_url or POSTGRES_CLOUD_URL).strip()
        self._driver_nome: Optional[str] = None
        self._driver_mod: Any = None
        self.conectado_nuvem: bool = False

        # Armazenamento espelho em memória (fallback automático)
        self._mem_clientes: dict[str, ClienteCadastro] = {}
        self._mem_pedidos: list[dict[str, Any]] = []
        self._mem_sessoes: dict[str, dict[str, Any]] = {}
        self._mem_estado: dict[str, Any] = {}

        self._detectar_driver()
        if self.database_url and self._driver_mod:
            try:
                self._inicializar_schema()
                self.conectado_nuvem = True
            except Exception as erro:
                logger.error("Falha ao conectar no PostgreSQL Cloud (usando fallback local): %s", erro)
                self.conectado_nuvem = False

    def _detectar_driver(self) -> None:
        """Detecta psycopg (v3) ou psycopg2 disponíveis no ambiente."""
        try:
            import psycopg  # type: ignore
            self._driver_nome = "psycopg"
            self._driver_mod = psycopg
            return
        except ImportError:
            pass

        try:
            import psycopg2  # type: ignore
            self._driver_nome = "psycopg2"
            self._driver_mod = psycopg2
        except ImportError:
            self._driver_nome = None
            self._driver_mod = None

    def _conectar(self) -> Any:
        """Abre conexão segura com SSL para PostgreSQL em nuvem."""
        if not self._driver_mod or not self.database_url:
            raise RuntimeError("Driver PostgreSQL ou URL de nuvem indisponível.")
        if "sslmode=" in self.database_url:
            return self._driver_mod.connect(self.database_url)
        return self._driver_mod.connect(self.database_url, sslmode="require")

    def _inicializar_schema(self) -> None:
        """Cria e atualiza automaticamente as tabelas 'clientes' e 'pedidos' no PostgreSQL Cloud."""
        ddl_clientes = """
        CREATE TABLE IF NOT EXISTS clientes (
            cpf VARCHAR(11) PRIMARY KEY,
            apelido VARCHAR(100) NOT NULL,
            data_nascimento VARCHAR(10) NOT NULL,
            cep VARCHAR(8) DEFAULT '',
            logradouro VARCHAR(180) DEFAULT '',
            bairro VARCHAR(100) DEFAULT '',
            numero_casa VARCHAR(30) DEFAULT '',
            anotacao_entrega VARCHAR(255) DEFAULT '',
            telefone_whatsapp VARCHAR(30),
            criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            atualizado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """
        alter_clientes = [
            "ALTER TABLE clientes ADD COLUMN IF NOT EXISTS cep VARCHAR(8) DEFAULT '';",
            "ALTER TABLE clientes ADD COLUMN IF NOT EXISTS logradouro VARCHAR(180) DEFAULT '';",
            "ALTER TABLE clientes ADD COLUMN IF NOT EXISTS bairro VARCHAR(100) DEFAULT '';",
            "ALTER TABLE clientes ADD COLUMN IF NOT EXISTS numero_casa VARCHAR(30) DEFAULT '';",
            "ALTER TABLE clientes ADD COLUMN IF NOT EXISTS anotacao_entrega VARCHAR(255) DEFAULT '';",
        ]
        ddl_pedidos = """
        CREATE TABLE IF NOT EXISTS pedidos (
            id SERIAL PRIMARY KEY,
            id_pedido VARCHAR(20) NOT NULL,
            usuario_id VARCHAR(60) NOT NULL,
            cpf VARCHAR(11) NOT NULL,
            itens_json JSONB NOT NULL,
            subtotal NUMERIC(10, 2) NOT NULL,
            desconto NUMERIC(10, 2) NOT NULL,
            bairro VARCHAR(80) NOT NULL,
            endereco_entrega TEXT DEFAULT '',
            frete NUMERIC(10, 2) NOT NULL,
            total NUMERIC(10, 2) NOT NULL,
            forma_pagamento VARCHAR(50) NOT NULL,
            parcelas INT NOT NULL DEFAULT 1,
            entregador VARCHAR(80) NOT NULL,
            veiculo VARCHAR(30) NOT NULL,
            placa VARCHAR(20) NOT NULL,
            status VARCHAR(30) NOT NULL DEFAULT 'recebido',
            criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """
        alter_pedidos = [
            "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS endereco_entrega TEXT DEFAULT '';",
            "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS status VARCHAR(30) NOT NULL DEFAULT 'recebido';",
        ]
        ddl_idx = "CREATE INDEX IF NOT EXISTS idx_pedidos_cpf_criado ON pedidos (cpf, id DESC);"
        ddl_sessoes = """
        CREATE TABLE IF NOT EXISTS sessoes (
            usuario_id VARCHAR(80) PRIMARY KEY,
            dados JSONB NOT NULL,
            atualizado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """
        ddl_estado = """
        CREATE TABLE IF NOT EXISTS estado_bot (
            chave VARCHAR(80) PRIMARY KEY,
            valor JSONB NOT NULL,
            atualizado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """

        conn = self._conectar()
        try:
            with conn.cursor() as cur:
                cur.execute(ddl_clientes)
                for stmt in alter_clientes:
                    cur.execute(stmt)
                cur.execute(ddl_pedidos)
                for stmt in alter_pedidos:
                    cur.execute(stmt)
                cur.execute(ddl_idx)
                cur.execute(ddl_sessoes)
                cur.execute(ddl_estado)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # --- Sessoes e estado generico (sobrevivem a reinicio com PostgreSQL) ---
    def salvar_sessao(self, usuario_id: str, dados: dict[str, Any]) -> None:
        if not self.conectado_nuvem:
            self._mem_sessoes[usuario_id] = dados
            return
        conn = self._conectar()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO sessoes (usuario_id, dados, atualizado_em) "
                    "VALUES (%s, %s::jsonb, CURRENT_TIMESTAMP) "
                    "ON CONFLICT (usuario_id) DO UPDATE SET "
                    "dados = EXCLUDED.dados, atualizado_em = CURRENT_TIMESTAMP;",
                    (usuario_id, json.dumps(dados, ensure_ascii=False)),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            logger.exception("Erro ao salvar sessao %s", usuario_id)
        finally:
            conn.close()

    def carregar_sessao(self, usuario_id: str) -> Optional[dict[str, Any]]:
        if not self.conectado_nuvem:
            return self._mem_sessoes.get(usuario_id)
        conn = self._conectar()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT dados FROM sessoes WHERE usuario_id = %s;",
                            (usuario_id,))
                row = cur.fetchone()
                if not row:
                    return None
                return row[0] if isinstance(row[0], dict) else json.loads(row[0])
        finally:
            conn.close()

    def salvar_estado(self, chave: str, valor: Any) -> None:
        if not self.conectado_nuvem:
            self._mem_estado[chave] = valor
            return
        conn = self._conectar()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO estado_bot (chave, valor, atualizado_em) "
                    "VALUES (%s, %s::jsonb, CURRENT_TIMESTAMP) "
                    "ON CONFLICT (chave) DO UPDATE SET "
                    "valor = EXCLUDED.valor, atualizado_em = CURRENT_TIMESTAMP;",
                    (chave, json.dumps(valor, ensure_ascii=False)),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            logger.exception("Erro ao salvar estado %s", chave)
        finally:
            conn.close()

    def carregar_estado(self, chave: str) -> Any:
        if not self.conectado_nuvem:
            return self._mem_estado.get(chave)
        conn = self._conectar()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT valor FROM estado_bot WHERE chave = %s;", (chave,))
                row = cur.fetchone()
                if not row:
                    return None
                return row[0] if isinstance(row[0], (dict, list)) else json.loads(row[0])
        finally:
            conn.close()

    def listar_pedidos_recentes(self, limite: int = 20) -> list[dict[str, Any]]:
        """Pedidos recentes para o painel administrativo (sem CPF completo)."""
        if not self.conectado_nuvem:
            recentes = list(reversed(self._mem_pedidos[-limite:]))
            return [{
                "id_pedido": r["id_pedido"], "status": r.get("status", "recebido"),
                "total": float(r["total"]), "bairro": r["bairro"],
                "forma_pagamento": r["forma_pagamento"],
                "criado_em": r.get("criado_em"),
            } for r in recentes]
        conn = self._conectar()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id_pedido, COALESCE(status, 'recebido'), total, bairro, "
                    "forma_pagamento, TO_CHAR(criado_em, 'DD/MM/YYYY HH24:MI') "
                    "FROM pedidos ORDER BY id DESC LIMIT %s;",
                    (limite,),
                )
                return [{
                    "id_pedido": row[0], "status": row[1],
                    "total": float(row[2]), "bairro": row[3],
                    "forma_pagamento": row[4], "criado_em": row[5],
                } for row in cur.fetchall()]
        finally:
            conn.close()

    # --- Operações CRUD de Clientes (CPF como Chave Primária) ---
    def buscar_cliente_por_cpf(self, cpf: str) -> Optional[ClienteCadastro]:
        cpf_limpo = re.sub(r"\D", "", cpf)
        if not self.conectado_nuvem:
            return self._mem_clientes.get(cpf_limpo)

        sql = """
        SELECT cpf, apelido, data_nascimento,
               COALESCE(cep, ''), COALESCE(logradouro, ''), COALESCE(bairro, ''),
               COALESCE(numero_casa, ''), COALESCE(anotacao_entrega, ''),
               telefone_whatsapp,
               TO_CHAR(criado_em, 'DD/MM/YYYY HH24:MI'),
               TO_CHAR(atualizado_em, 'DD/MM/YYYY HH24:MI')
        FROM clientes
        WHERE cpf = %s;
        """
        conn = self._conectar()
        try:
            with conn.cursor() as cur:
                cur.execute(sql, (cpf_limpo,))
                row = cur.fetchone()
                if not row:
                    return None
                return ClienteCadastro(
                    cpf=row[0],
                    apelido=row[1],
                    data_nascimento=row[2],
                    cep=row[3],
                    logradouro=row[4],
                    bairro=row[5],
                    numero_casa=row[6],
                    anotacao_entrega=row[7],
                    telefone_whatsapp=row[8],
                    criado_em=row[9],
                    atualizado_em=row[10],
                )
        finally:
            conn.close()

    def salvar_ou_atualizar_cliente(
        self,
        cpf: str,
        apelido: str,
        data_nascimento: str,
        cep: str = "",
        logradouro: str = "",
        bairro: str = "",
        numero_casa: str = "",
        anotacao_entrega: str = "",
        telefone_whatsapp: Optional[str] = None,
    ) -> ClienteCadastro:
        cpf_limpo = re.sub(r"\D", "", cpf)
        cep_limpo = re.sub(r"\D", "", cep)
        agora_fmt = datetime.now().strftime("%d/%m/%Y %H:%M")

        if not self.conectado_nuvem:
            existente = self._mem_clientes.get(cpf_limpo)
            cliente = ClienteCadastro(
                cpf=cpf_limpo,
                apelido=apelido,
                data_nascimento=data_nascimento,
                cep=cep_limpo or (existente.cep if existente else ""),
                logradouro=logradouro or (existente.logradouro if existente else ""),
                bairro=bairro or (existente.bairro if existente else ""),
                numero_casa=numero_casa if numero_casa != "" else (existente.numero_casa if existente else ""),
                anotacao_entrega=anotacao_entrega if anotacao_entrega != "" else (existente.anotacao_entrega if existente else ""),
                telefone_whatsapp=telefone_whatsapp or (existente.telefone_whatsapp if existente else None),
                criado_em=existente.criado_em if existente else agora_fmt,
                atualizado_em=agora_fmt,
            )
            self._mem_clientes[cpf_limpo] = cliente
            return cliente

        sql = """
        INSERT INTO clientes (
            cpf, apelido, data_nascimento, cep, logradouro, bairro,
            numero_casa, anotacao_entrega, telefone_whatsapp, criado_em, atualizado_em
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        ON CONFLICT (cpf) DO UPDATE SET
            apelido = EXCLUDED.apelido,
            data_nascimento = EXCLUDED.data_nascimento,
            cep = COALESCE(NULLIF(EXCLUDED.cep, ''), clientes.cep),
            logradouro = COALESCE(NULLIF(EXCLUDED.logradouro, ''), clientes.logradouro),
            bairro = COALESCE(NULLIF(EXCLUDED.bairro, ''), clientes.bairro),
            numero_casa = COALESCE(NULLIF(EXCLUDED.numero_casa, ''), clientes.numero_casa),
            anotacao_entrega = CASE
                WHEN EXCLUDED.anotacao_entrega <> '' THEN EXCLUDED.anotacao_entrega
                ELSE clientes.anotacao_entrega
            END,
            telefone_whatsapp = COALESCE(EXCLUDED.telefone_whatsapp, clientes.telefone_whatsapp),
            atualizado_em = CURRENT_TIMESTAMP
        RETURNING cpf, apelido, data_nascimento,
                  COALESCE(cep, ''), COALESCE(logradouro, ''), COALESCE(bairro, ''),
                  COALESCE(numero_casa, ''), COALESCE(anotacao_entrega, ''),
                  telefone_whatsapp,
                  TO_CHAR(criado_em, 'DD/MM/YYYY HH24:MI'),
                  TO_CHAR(atualizado_em, 'DD/MM/YYYY HH24:MI');
        """
        conn = self._conectar()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    (
                        cpf_limpo,
                        apelido,
                        data_nascimento,
                        cep_limpo,
                        logradouro,
                        bairro,
                        numero_casa,
                        anotacao_entrega,
                        telefone_whatsapp,
                    ),
                )
                row = cur.fetchone()
            conn.commit()
            return ClienteCadastro(
                cpf=row[0],
                apelido=row[1],
                data_nascimento=row[2],
                cep=row[3],
                logradouro=row[4],
                bairro=row[5],
                numero_casa=row[6],
                anotacao_entrega=row[7],
                telefone_whatsapp=row[8],
                criado_em=row[9],
                atualizado_em=row[10],
            )
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def remover_cliente(self, cpf: str) -> bool:
        cpf_limpo = re.sub(r"\D", "", cpf)
        if not self.conectado_nuvem:
            return self._mem_clientes.pop(cpf_limpo, None) is not None

        sql = "DELETE FROM clientes WHERE cpf = %s;"
        conn = self._conectar()
        try:
            with conn.cursor() as cur:
                cur.execute(sql, (cpf_limpo,))
                removido = cur.rowcount > 0
            conn.commit()
            return removido
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # --- Persistência e Consulta de Pedidos por CPF ---
    def salvar_pedido(self, pedido: dict[str, Any]) -> bool:
        chaves_obrigatorias = {"id_pedido", "usuario_id", "itens", "total", "cpf", "forma_pagamento"}
        if not pedido or not chaves_obrigatorias.issubset(pedido.keys()) or not pedido["itens"]:
            logger.error("Tentativa de persistir pedido incompleto: %s", pedido)
            return False

        cpf_limpo = re.sub(r"\D", "", pedido["cpf"])

        if not self.conectado_nuvem:
            registro = dict(pedido)
            registro["cpf"] = cpf_limpo
            registro["criado_em"] = datetime.now().strftime("%d/%m/%Y %H:%M")
            self._mem_pedidos.append(registro)
            return True

        sql = """
        INSERT INTO pedidos (
            id_pedido, usuario_id, cpf, itens_json, subtotal, desconto,
            bairro, endereco_entrega, frete, total, forma_pagamento, parcelas,
            entregador, veiculo, placa, status, criado_em
        )
        VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP);
        """
        conn = self._conectar()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    sql,
                    (
                        pedido["id_pedido"],
                        pedido["usuario_id"],
                        cpf_limpo,
                        json.dumps(pedido["itens"], ensure_ascii=False),
                        pedido["subtotal"],
                        pedido["desconto"],
                        pedido["bairro"],
                        pedido.get("endereco_entrega", ""),
                        pedido["frete"],
                        pedido["total"],
                        pedido["forma_pagamento"],
                        pedido["parcelas"],
                        pedido["entregador"],
                        pedido["veiculo"],
                        pedido["placa"],
                        pedido.get("status", "recebido"),
                    ),
                )
            conn.commit()
            return True
        except Exception as erro:
            conn.rollback()
            logger.exception("Erro ao salvar pedido no PostgreSQL Cloud (salvando espelho local): %s", erro)
            registro = dict(pedido)
            registro["cpf"] = cpf_limpo
            registro["criado_em"] = datetime.now().strftime("%d/%m/%Y %H:%M")
            self._mem_pedidos.append(registro)
            return False
        finally:
            conn.close()

    def buscar_ultimo_pedido_por_cpf(self, cpf: str) -> Optional[PedidoFinalizado]:
        """Recupera a compra anterior mais recente vinculada ao CPF do cliente."""
        cpf_limpo = re.sub(r"\D", "", cpf)
        if not cpf_limpo or cpf_limpo == "00000000000":
            return None

        if not self.conectado_nuvem:
            for reg in reversed(self._mem_pedidos):
                if reg["cpf"] == cpf_limpo:
                    itens_obj = [
                        ItemCarrinho(chave=i["codigo"], qtd=int(i["qtd"]), obs=i.get("obs", ""))
                        for i in reg["itens"]
                        if i.get("codigo") in CARDAPIO
                    ]
                    return PedidoFinalizado(
                        id_pedido=reg["id_pedido"],
                        total=float(reg["total"]),
                        bairro=reg["bairro"],
                        promo_aplicada=float(reg.get("desconto", 0)) > 0,
                        forma_pagamento=reg["forma_pagamento"],
                        parcelas=int(reg.get("parcelas", 1)),
                        entregador=reg["entregador"],
                        veiculo=reg["veiculo"],
                        placa=reg["placa"],
                        endereco_entrega=reg.get("endereco_entrega", ""),
                        itens=itens_obj,
                        criado_em=reg.get("criado_em"),
                        status=reg.get("status", "recebido"),
                    )
            return None

        sql = """
        SELECT id_pedido, total, bairro, desconto, forma_pagamento, parcelas,
               entregador, veiculo, placa, COALESCE(endereco_entrega, ''), itens_json,
               TO_CHAR(criado_em, 'DD/MM/YYYY HH24:MI'), COALESCE(status, 'recebido')
        FROM pedidos
        WHERE cpf = %s
        ORDER BY id DESC
        LIMIT 1;
        """
        conn = self._conectar()
        try:
            with conn.cursor() as cur:
                cur.execute(sql, (cpf_limpo,))
                row = cur.fetchone()
                if not row:
                    return None
                itens_raw = row[10] if isinstance(row[10], list) else json.loads(row[10])
                itens_obj = [
                    ItemCarrinho(chave=i["codigo"], qtd=int(i["qtd"]), obs=i.get("obs", ""))
                    for i in itens_raw
                    if i.get("codigo") in CARDAPIO
                ]
                return PedidoFinalizado(
                    id_pedido=row[0],
                    total=float(row[1]),
                    bairro=row[2],
                    promo_aplicada=float(row[3]) > 0,
                    forma_pagamento=row[4],
                    parcelas=int(row[5]),
                    entregador=row[6],
                    veiculo=row[7],
                    placa=row[8],
                    endereco_entrega=row[9],
                    itens=itens_obj,
                    criado_em=row[11],
                    status=row[12],
                )
        finally:
            conn.close()

    def atualizar_status_pedido(self, id_pedido: str, status: str) -> bool:
        """Atualiza o status do pedido mais recente com este numero."""
        if not self.conectado_nuvem:
            for reg in reversed(self._mem_pedidos):
                if reg["id_pedido"] == id_pedido:
                    reg["status"] = status
                    return True
            return False
        conn = self._conectar()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE pedidos SET status = %s WHERE id = "
                    "(SELECT id FROM pedidos WHERE id_pedido = %s ORDER BY id DESC LIMIT 1);",
                    (status, id_pedido),
                )
                atualizado = cur.rowcount > 0
            conn.commit()
            return atualizado
        except Exception:
            conn.rollback()
            logger.exception("Erro ao atualizar status do pedido %s", id_pedido)
            return False
        finally:
            conn.close()

    def consultar_total_alcool_cpf(self, cpf: str) -> int:
        """Soma todas as bebidas alcoólicas já adquiridas por este CPF no histórico."""
        cpf_limpo = re.sub(r"\D", "", cpf)
        if not cpf_limpo:
            return 0

        if not self.conectado_nuvem:
            total = 0
            for reg in self._mem_pedidos:
                if reg["cpf"] == cpf_limpo:
                    for item in reg["itens"]:
                        prod = CARDAPIO.get(item.get("codigo", ""))
                        if prod and prod.alcoolico:
                            total += int(item.get("qtd", 0))
            return total

        sql = "SELECT itens_json FROM pedidos WHERE cpf = %s;"
        conn = self._conectar()
        try:
            total = 0
            with conn.cursor() as cur:
                cur.execute(sql, (cpf_limpo,))
                for (itens_raw,) in cur.fetchall():
                    lista = itens_raw if isinstance(itens_raw, list) else json.loads(itens_raw)
                    for item in lista:
                        prod = CARDAPIO.get(item.get("codigo", ""))
                        if prod and prod.alcoolico:
                            total += int(item.get("qtd", 0))
            return total
        finally:
            conn.close()


# ==============================================================================
# CAMADA 4: INTEGRAÇÃO WHATSAPP CLOUD API (META GRAPH API & WEBHOOK)
# ==============================================================================
class WhatsAppCloudAPI:
    """
    Cliente oficial para integração com a WhatsApp Cloud API (Meta).
    Configuração via variáveis de ambiente:
      - WHATSAPP_TOKEN (token permanente do usuário do sistema)
      - WHATSAPP_PHONE_NUMBER_ID
      - WHATSAPP_VERIFY_TOKEN (verificação do webhook)
      - WHATSAPP_APP_SECRET (segredo do app, valida X-Hub-Signature-256)
      - WHATSAPP_API_VERSION (opcional)

    Produção (prioridade 2):
      - assinatura do webhook validada com HMAC-SHA256;
      - idempotência por ID da mensagem (wamid), sem processar duplicidades;
      - status de entrega/leitura registrados em log (telefone mascarado);
      - envio com retry e backoff em erros transitórios (429/5xx/rede);
      - janela de atendimento de 24h e opt-in acompanhados por número;
      - envio de template aprovado para mensagens fora da janela de 24h.

    Idempotência, janela e opt-in são persistidos via repositório
    (PostgreSQL quando configurado; memória como fallback).
    """

    JANELA_ATENDIMENTO_SEGUNDOS = 24 * 60 * 60
    _MAX_IDS_PROCESSADOS = 10000

    def __init__(self, repositorio: Optional[RepositorioPostgres] = None) -> None:
        self.repositorio = repositorio
        self.token = os.getenv("WHATSAPP_TOKEN", "").strip()
        self.phone_number_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
        self.verify_token = os.getenv("WHATSAPP_VERIFY_TOKEN", "").strip()
        self.app_secret = os.getenv("WHATSAPP_APP_SECRET", "").strip()
        self.api_version = os.getenv("WHATSAPP_API_VERSION", "v21.0").strip()
        self._ids_processados: dict[str, float] = {}
        self._ultima_mensagem_cliente: dict[str, float] = {}
        self._opt_in: dict[str, bool] = {}
        self._lock = threading.Lock()
        self._carregar_estado_persistido()

    def _carregar_estado_persistido(self) -> None:
        if not self.repositorio:
            return
        try:
            estado = self.repositorio.carregar_estado("whatsapp") or {}
            self._ids_processados = {
                k: float(v) for k, v in estado.get("ids", {}).items()
            }
            self._ultima_mensagem_cliente = {
                k: float(v) for k, v in estado.get("janela", {}).items()
            }
            self._opt_in = {k: bool(v) for k, v in estado.get("opt_in", {}).items()}
        except Exception:
            logger.exception("Erro ao carregar estado persistido do WhatsApp")

    def _persistir_estado(self) -> None:
        if not self.repositorio:
            return
        try:
            self.repositorio.salvar_estado("whatsapp", {
                "ids": self._ids_processados,
                "janela": self._ultima_mensagem_cliente,
                "opt_in": self._opt_in,
            })
        except Exception:
            logger.exception("Erro ao persistir estado do WhatsApp")

    @property
    def configurado(self) -> bool:
        return bool(self.token and self.phone_number_id)

    # --- Segurança do webhook ---
    def validar_assinatura(self, corpo_bytes: bytes, assinatura_header: str) -> bool:
        """Valida o header X-Hub-Signature-256 (HMAC-SHA256 com o segredo do app)."""
        if not self.app_secret or not assinatura_header:
            return False
        esperado = "sha256=" + hmac.new(
            self.app_secret.encode("utf-8"), corpo_bytes, hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(esperado, assinatura_header.strip())

    # --- Idempotência, janela de 24h e opt-in ---
    def _ja_processada(self, wamid: str) -> bool:
        """Marca o wamid como processado; True se já tinha sido processado."""
        if not wamid:
            return False
        agora = time.time()
        with self._lock:
            if wamid in self._ids_processados:
                return True
            self._ids_processados[wamid] = agora
            if len(self._ids_processados) > self._MAX_IDS_PROCESSADOS:
                limite = agora - self.JANELA_ATENDIMENTO_SEGUNDOS
                self._ids_processados = {
                    k: v for k, v in self._ids_processados.items() if v >= limite
                }
        self._persistir_estado()
        return False

    def registrar_mensagem_cliente(self, wa_id: str) -> None:
        """Abre/renova a janela de atendimento de 24h deste cliente."""
        with self._lock:
            self._ultima_mensagem_cliente[wa_id] = time.time()
        self._persistir_estado()

    def dentro_janela_24h(self, wa_id: str) -> bool:
        ultima = self._ultima_mensagem_cliente.get(wa_id)
        return bool(ultima) and (time.time() - ultima) < self.JANELA_ATENDIMENTO_SEGUNDOS

    def registrar_opt_in(self, wa_id: str, aceitou: bool) -> None:
        with self._lock:
            self._opt_in[wa_id] = aceitou
        self._persistir_estado()

    def tem_opt_in(self, wa_id: str) -> bool:
        return self._opt_in.get(wa_id, False)

    # --- Envio para a Graph API (com retry) ---
    def _post_graph_api(self, payload: dict[str, Any]) -> bool:
        if not self.configurado:
            logger.warning("WhatsApp API não configurada (WHATSAPP_TOKEN / WHATSAPP_PHONE_NUMBER_ID ausentes).")
            return False
        url = f"https://graph.facebook.com/{self.api_version}/{self.phone_number_id}/messages"
        dados_bytes = json.dumps(payload).encode("utf-8")
        for tentativa in range(3):
            req = urllib.request.Request(
                url,
                data=dados_bytes,
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    return 200 <= resp.status < 300
            except urllib.error.HTTPError as erro:
                detalhe = erro.read().decode("utf-8", errors="ignore")[:500]
                if erro.code == 429 or erro.code >= 500:
                    logger.warning("WhatsApp API HTTP %s (tentativa %s/3): %s",
                                   erro.code, tentativa + 1, detalhe)
                else:
                    logger.error("Erro HTTP WhatsApp API (%s): %s", erro.code, detalhe)
                    return False
            except urllib.error.URLError as erro:
                logger.warning("Falha de rede WhatsApp API (tentativa %s/3): %s",
                               tentativa + 1, erro)
            if tentativa < 2:
                time.sleep(2 ** tentativa)  # backoff: 1s, 2s
        return False

    def enviar_mensagem_texto(self, telefone_destino: str, texto: str) -> bool:
        """Envia mensagem de texto livre (válida dentro da janela de 24h)."""
        destino_limpo = re.sub(r"\D", "", telefone_destino)
        return self._post_graph_api({
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": destino_limpo,
            "type": "text",
            "text": {"preview_url": False, "body": texto},
        })

    def enviar_template(
        self,
        telefone_destino: str,
        nome_template: str,
        idioma: str = "pt_BR",
        parametros: Optional[list[str]] = None,
    ) -> bool:
        """Envia template aprovado pela Meta (necessário fora da janela de 24h)."""
        destino_limpo = re.sub(r"\D", "", telefone_destino)
        template: dict[str, Any] = {
            "name": nome_template,
            "language": {"code": idioma},
        }
        if parametros:
            template["components"] = [{
                "type": "body",
                "parameters": [{"type": "text", "text": p} for p in parametros],
            }]
        return self._post_graph_api({
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": destino_limpo,
            "type": "template",
            "template": template,
        })

    def enviar_botoes(self, telefone_destino: str, texto: str,
                      botoes: list[tuple[str, str]]) -> bool:
        """Mensagem interativa com ate 3 botoes de resposta (id, titulo)."""
        destino_limpo = re.sub(r"\D", "", telefone_destino)
        return self._post_graph_api({
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": destino_limpo,
            "type": "interactive",
            "interactive": {
                "type": "button",
                "body": {"text": texto[:1024]},
                "action": {"buttons": [
                    {"type": "reply", "reply": {"id": bid, "title": titulo[:20]}}
                    for bid, titulo in botoes[:3]
                ]},
            },
        })

    def enviar_lista(self, telefone_destino: str, texto: str, rotulo_botao: str,
                     linhas: list[tuple[str, str, str]]) -> bool:
        """Mensagem interativa de lista (id, titulo, descricao) por linha."""
        destino_limpo = re.sub(r"\D", "", telefone_destino)
        return self._post_graph_api({
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": destino_limpo,
            "type": "interactive",
            "interactive": {
                "type": "list",
                "body": {"text": texto[:1024]},
                "action": {
                    "button": rotulo_botao[:20],
                    "sections": [{
                        "title": "Opções",
                        "rows": [
                            {"id": rid, "title": titulo[:24],
                             "description": descricao[:72]}
                            for rid, titulo, descricao in linhas[:10]
                        ],
                    }],
                },
            },
        })

    def enviar_imagem_png(self, telefone_destino: str, png_bytes: bytes,
                          legenda: str = "") -> bool:
        """Faz upload da imagem e envia pelo media id (QR Code Pix, por ex.)."""
        if not self.configurado:
            return False
        fronteira = "----MadBotMediaBoundary7MA4YWxkTrZu0gW"
        corpo = (
            f"--{fronteira}\r\n"
            'Content-Disposition: form-data; name="messaging_product"\r\n\r\n'
            "whatsapp\r\n"
            f"--{fronteira}\r\n"
            'Content-Disposition: form-data; name="file"; filename="qrcode-pix.png"\r\n'
            "Content-Type: image/png\r\n\r\n"
        ).encode("utf-8") + png_bytes + f"\r\n--{fronteira}--\r\n".encode("utf-8")
        req = urllib.request.Request(
            f"https://graph.facebook.com/{self.api_version}/{self.phone_number_id}/media",
            data=corpo,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": f"multipart/form-data; boundary={fronteira}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                media_id = json.loads(resp.read().decode("utf-8")).get("id", "")
        except Exception as erro:
            logger.error("Falha no upload de imagem WhatsApp: %s", erro)
            return False
        if not media_id:
            return False
        destino_limpo = re.sub(r"\D", "", telefone_destino)
        return self._post_graph_api({
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": destino_limpo,
            "type": "image",
            "image": {"id": media_id, "caption": legenda[:1024]},
        })

    def _enviar_extras_pos_resposta(self, bot: "MadBot", wa_id: str,
                                    texto_recebido: str) -> None:
        """Apos o texto: QR Pix em imagem e botoes/lista conforme o estado."""
        sessao = bot.sessoes.get(f"whatsapp:{wa_id}")
        if not sessao:
            return
        if sessao.pix_pendente:
            id_pedido, valor = sessao.pix_pendente
            sessao.pix_pendente = None
            png = gerar_qrcode_pix_png(id_pedido, valor)
            if png:
                self.enviar_imagem_png(
                    wa_id, png,
                    f"QR Code Pix do pedido {id_pedido} — R$ {valor:.2f}",
                )
        interativo = bot.interativo_para_sessao(sessao, texto_recebido)
        if not interativo:
            return
        if interativo["tipo"] == "botoes":
            self.enviar_botoes(wa_id, interativo["texto"], interativo["botoes"])
        elif interativo["tipo"] == "lista":
            self.enviar_lista(wa_id, interativo["texto"],
                              interativo["rotulo"], interativo["linhas"])

    # --- Recebimento do webhook ---
    def processar_webhook_payload(
        self,
        payload: dict[str, Any],
        bot: "MadBot",
    ) -> list[dict[str, str]]:
        """Processa o JSON do webhook: mensagens, status e duplicidades."""
        respostas_enviadas: list[dict[str, str]] = []

        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})

                for status in value.get("statuses", []):
                    destino = re.sub(r"\D", "", status.get("recipient_id", ""))
                    logger.info(
                        "WhatsApp status=%s wamid=%s destino=***%s",
                        status.get("status"), status.get("id"), destino[-4:],
                    )
                    if status.get("status") == "failed":
                        logger.error("WhatsApp entrega falhou: %s",
                                     json.dumps(status.get("errors", []))[:500])

                for msg in value.get("messages", []):
                    wa_id = msg.get("from", "")
                    if not wa_id:
                        continue
                    if self._ja_processada(msg.get("id", "")):
                        logger.info("WhatsApp mensagem duplicada ignorada: %s", msg.get("id"))
                        continue
                    self.registrar_mensagem_cliente(wa_id)

                    tipo = msg.get("type")
                    if tipo == "interactive":
                        interativo = msg.get("interactive", {})
                        resposta = (
                            interativo.get("button_reply")
                            or interativo.get("list_reply")
                            or {}
                        )
                        corpo_texto = resposta.get("id", "")
                        if not corpo_texto:
                            continue
                    elif tipo == "location":
                        loc = msg.get("location", {})
                        resposta_bot = bot.registrar_localizacao(
                            usuario_id=f"whatsapp:{wa_id}",
                            latitude=loc.get("latitude"),
                            longitude=loc.get("longitude"),
                            nome=loc.get("name", ""),
                            endereco=loc.get("address", ""),
                            telefone_whatsapp=wa_id,
                        )
                        enviado = self.enviar_mensagem_texto(wa_id, resposta_bot)
                        respostas_enviadas.append({
                            "para": wa_id, "recebido": "[location]",
                            "resposta": resposta_bot, "enviado_api": str(enviado),
                        })
                        continue
                    elif tipo != "text":
                        if tipo in ("image", "audio", "video", "document",
                                    "contacts", "sticker"):
                            aviso = (
                                "Recebi seu arquivo, mas por enquanto atendo por "
                                "*texto* (se for o comprovante do Pix, a loja confere "
                                "e confirma por aqui). Digite *menu* para as opções! 🍔"
                            )
                            enviado = self.enviar_mensagem_texto(wa_id, aviso)
                            respostas_enviadas.append({
                                "para": wa_id, "recebido": f"[{tipo}]",
                                "resposta": aviso, "enviado_api": str(enviado),
                            })
                        continue
                    else:
                        corpo_texto = msg.get("text", {}).get("body", "")
                    if not corpo_texto:
                        continue

                    texto_norm = normalizar_texto(corpo_texto)
                    if texto_norm in ("quero receber ofertas", "aceito ofertas", "opt in"):
                        self.registrar_opt_in(wa_id, True)
                    elif texto_norm in ("parar ofertas", "cancelar ofertas", "opt out", "sair das ofertas"):
                        self.registrar_opt_in(wa_id, False)

                    resposta_bot = bot.processar_mensagem(
                        usuario_id=f"whatsapp:{wa_id}",
                        mensagem_original=corpo_texto,
                        telefone_whatsapp=wa_id,
                    )
                    enviado = True
                    if resposta_bot:
                        enviado = self.enviar_mensagem_texto(wa_id, resposta_bot)
                    respostas_enviadas.append({
                        "para": wa_id,
                        "recebido": corpo_texto,
                        "resposta": resposta_bot,
                        "enviado_api": str(enviado),
                    })
                    self._enviar_extras_pos_resposta(bot, wa_id, corpo_texto)

        return respostas_enviadas


# ==============================================================================
# CAMADA 5: MOTOR CONVERSACIONAL MADBOT (MÁQUINA DE ESTADOS)
# ==============================================================================
def sessao_para_dict(sessao: SessaoCliente) -> dict[str, Any]:
    """Serializa a sessao para persistencia (PostgreSQL/JSON)."""
    def itens(lista):
        return [{"chave": i.chave, "qtd": i.qtd, "obs": i.obs} for i in lista]

    cadastro = None
    if sessao.cadastro:
        c = sessao.cadastro
        cadastro = {
            "cpf": c.cpf, "apelido": c.apelido,
            "data_nascimento": c.data_nascimento, "cep": c.cep,
            "logradouro": c.logradouro, "bairro": c.bairro,
            "numero_casa": c.numero_casa, "anotacao_entrega": c.anotacao_entrega,
            "telefone_whatsapp": c.telefone_whatsapp,
        }
    ultimo = None
    if sessao.ultimo_pedido_finalizado:
        u = sessao.ultimo_pedido_finalizado
        ultimo = {
            "id_pedido": u.id_pedido, "total": u.total, "bairro": u.bairro,
            "promo_aplicada": u.promo_aplicada,
            "forma_pagamento": u.forma_pagamento, "parcelas": u.parcelas,
            "entregador": u.entregador, "veiculo": u.veiculo, "placa": u.placa,
            "endereco_entrega": u.endereco_entrega, "itens": itens(u.itens),
            "criado_em": u.criado_em, "status": u.status,
        }
    return {
        "estado": sessao.estado.value,
        "numero_pedido": sessao.numero_pedido,
        "ultimo_pedido_finalizado": ultimo,
        "cadastro": cadastro,
        "carrinho": itens(sessao.carrinho),
        "fila_pendencias": itens(sessao.fila_pendencias),
        "itens_pendentes_18": itens(sessao.itens_pendentes_18),
        "bairro": sessao.bairro,
        "endereco_entrega": sessao.endereco_entrega,
        "frete_base": sessao.frete_base,
        "cpf": sessao.cpf,
        "maior_18_validado": sessao.maior_18_validado,
        "forma_pagamento": sessao.forma_pagamento,
        "parcelas": sessao.parcelas,
        "atendente_escolhido": sessao.atendente_escolhido,
        "protocolo_atendimento": sessao.protocolo_atendimento,
        "posicao_fila": sessao.posicao_fila,
        "telefone_whatsapp": sessao.telefone_whatsapp,
        "atendimento_humano_ativo": sessao.atendimento_humano_ativo,
        "atendente_numero": sessao.atendente_numero,
        "nome_cliente_atendimento": sessao.nome_cliente_atendimento,
        "localizacao": sessao.localizacao,
    }


def dict_para_sessao(dados: dict[str, Any]) -> SessaoCliente:
    """Reconstrói a sessao persistida (tolera campos ausentes)."""
    def itens_carrinho(lista):
        return [ItemCarrinho(chave=i["chave"], qtd=int(i["qtd"]), obs=i.get("obs", ""))
                for i in (lista or []) if i.get("chave") in CARDAPIO]

    def itens_extraidos(lista):
        return [ItemExtraido(chave=i["chave"], qtd=int(i["qtd"]), obs=i.get("obs", ""))
                for i in (lista or [])]

    sessao = SessaoCliente()
    try:
        sessao.estado = EstadoConversa(dados.get("estado", "MENU"))
    except ValueError:
        sessao.estado = EstadoConversa.MENU
    sessao.numero_pedido = dados.get("numero_pedido")
    if dados.get("cadastro"):
        sessao.cadastro = ClienteCadastro(**dados["cadastro"])
    if dados.get("ultimo_pedido_finalizado"):
        u = dict(dados["ultimo_pedido_finalizado"])
        u["itens"] = itens_carrinho(u.get("itens"))
        sessao.ultimo_pedido_finalizado = PedidoFinalizado(**u)
    sessao.carrinho = itens_carrinho(dados.get("carrinho"))
    sessao.fila_pendencias = itens_extraidos(dados.get("fila_pendencias"))
    sessao.itens_pendentes_18 = itens_extraidos(dados.get("itens_pendentes_18"))
    sessao.bairro = dados.get("bairro")
    sessao.endereco_entrega = dados.get("endereco_entrega")
    sessao.frete_base = float(dados.get("frete_base") or 0.0)
    sessao.cpf = dados.get("cpf")
    sessao.maior_18_validado = bool(dados.get("maior_18_validado"))
    sessao.forma_pagamento = dados.get("forma_pagamento")
    sessao.parcelas = int(dados.get("parcelas") or 1)
    sessao.atendente_escolhido = dados.get("atendente_escolhido")
    sessao.protocolo_atendimento = dados.get("protocolo_atendimento")
    sessao.posicao_fila = dados.get("posicao_fila")
    sessao.telefone_whatsapp = dados.get("telefone_whatsapp")
    sessao.atendimento_humano_ativo = bool(dados.get("atendimento_humano_ativo"))
    sessao.atendente_numero = dados.get("atendente_numero")
    sessao.nome_cliente_atendimento = dados.get("nome_cliente_atendimento")
    sessao.localizacao = dados.get("localizacao")
    return sessao


class MadBot:
    """
    Orquestrador de atendimento e vendas da Lanchonete Virtual MadBot.
    """

    def __init__(
        self,
        repositorio: Optional[RepositorioPostgres] = None,
        whatsapp_api: Optional[WhatsAppCloudAPI] = None,
    ) -> None:
        self.db = repositorio or RepositorioPostgres()
        self.whatsapp = whatsapp_api or WhatsAppCloudAPI(repositorio=self.db)
        if self.whatsapp.repositorio is None:
            self.whatsapp.repositorio = self.db
            self.whatsapp._carregar_estado_persistido()
        self.sessoes: dict[str, SessaoCliente] = {}
        contadores = {}
        try:
            contadores = self.db.carregar_estado("contadores") or {}
        except Exception:
            logger.exception("Erro ao carregar contadores persistidos")
        self.contador_pedidos: int = int(contadores.get("pedidos", 1000))
        self.contador_atendimentos: int = int(contadores.get("atendimentos", 0))
        self.contador_despachos: int = int(contadores.get("despachos", 0))
        self.filas_atendentes: dict[str, list[dict[str, str]]] = {
            "Marcos": [],
            "Priscila": [],
            "Camila": [],
        }

    # --- Gestão de Sessão e Identificadores ---
    def _obter_sessao(self, usuario_id: str) -> SessaoCliente:
        if usuario_id not in self.sessoes:
            dados = None
            try:
                dados = self.db.carregar_sessao(usuario_id)
            except Exception:
                logger.exception("Erro ao carregar sessao %s", usuario_id)
            self.sessoes[usuario_id] = (
                dict_para_sessao(dados) if dados else SessaoCliente()
            )
        return self.sessoes[usuario_id]

    def _salvar_sessao(self, usuario_id: str) -> None:
        sessao = self.sessoes.get(usuario_id)
        if sessao:
            try:
                self.db.salvar_sessao(usuario_id, sessao_para_dict(sessao))
            except Exception:
                logger.exception("Erro ao salvar sessao %s", usuario_id)

    def _salvar_contadores(self) -> None:
        try:
            self.db.salvar_estado("contadores", {
                "pedidos": self.contador_pedidos,
                "atendimentos": self.contador_atendimentos,
                "despachos": self.contador_despachos,
            })
        except Exception:
            logger.exception("Erro ao salvar contadores")

    def _gerar_numero_pedido(self) -> str:
        self.contador_pedidos += 1
        self._salvar_contadores()
        return f"#{self.contador_pedidos}"

    def _garantir_numero_pedido(self, sessao: SessaoCliente) -> str:
        if not sessao.numero_pedido:
            sessao.numero_pedido = self._gerar_numero_pedido()
        return sessao.numero_pedido

    def _vincular_cliente_na_sessao(
        self,
        sessao: SessaoCliente,
        cliente: ClienteCadastro,
    ) -> Optional[PedidoFinalizado]:
        """Carrega os dados do cliente cadastrado na sessão, valida +18 e busca compra anterior."""
        sessao.cadastro = cliente
        sessao.cpf = cliente.cpf

        data_ok, _, idade = validar_data_nascimento(cliente.data_nascimento)
        sessao.maior_18_validado = bool(data_ok and idade >= 18)

        if cliente.bairro:
            frete, bairro_fmt = calcular_frete(cliente.bairro)
            sessao.bairro = bairro_fmt
            sessao.frete_base = frete
            sessao.endereco_entrega = cliente.formatar_endereco_completo()

        ultimo_pedido = self.db.buscar_ultimo_pedido_por_cpf(cliente.cpf)
        if ultimo_pedido:
            sessao.ultimo_pedido_finalizado = ultimo_pedido
            if not sessao.bairro and ultimo_pedido.bairro:
                frete, bairro_fmt = calcular_frete(ultimo_pedido.bairro)
                sessao.bairro = bairro_fmt
                sessao.frete_base = frete
        return ultimo_pedido

    # --- Controle de Limite de Bebidas Alcoólicas (+18 e Máx. 2 por Compra/CPF) ---
    def _contar_alcool_em_aberto(self, sessao: SessaoCliente) -> int:
        no_carrinho = sum(
            item.qtd
            for item in sessao.carrinho
            if CARDAPIO.get(item.chave) and CARDAPIO[item.chave].alcoolico
        )
        pendentes = sum(item.qtd for item in sessao.itens_pendentes_18)
        return no_carrinho + pendentes

    def _consultar_saldo_alcool_disponivel(self, sessao: SessaoCliente) -> int:
        em_aberto = self._contar_alcool_em_aberto(sessao)
        historico_cpf = self.db.consultar_total_alcool_cpf(sessao.cpf) if sessao.cpf else 0
        return max(0, LIMITE_BEBIDA_ALCOOLICA_POR_CPF - (em_aberto + historico_cpf))

    # --- Regras de Negócio: Cálculos, Logística e Carrinho ---
    def _alocar_entrega(self, sessao: SessaoCliente, total_final: float) -> dict[str, str]:
        self.contador_despachos += 1
        total_itens = sum(item.qtd for item in sessao.carrinho)
        qtd_pizzas = sum(item.qtd for item in sessao.carrinho if "pizza" in item.chave)

        eh_pedido_grande = (
            total_final >= VALOR_MINIMO_PROMO
            or qtd_pizzas >= 3
            or total_itens >= 6
        )
        veiculo = "Carro" if eh_pedido_grande else "Moto"
        lista_placas = PLACAS_FICTICIAS[veiculo]
        placa = lista_placas[(self.contador_despachos - 1) % len(lista_placas)]

        return {
            "entregador": NOME_ENTREGADOR,
            "veiculo": veiculo,
            "placa": placa,
        }

    def _calcular_totais(self, sessao: SessaoCliente) -> dict[str, Any]:
        if not sessao.carrinho:
            return {
                "subtotal": 0.0,
                "promo_ativa": False,
                "desconto": 0.0,
                "frete_cobrado": 0.0,
                "total_com_frete": 0.0,
                "falta_promo": VALOR_MINIMO_PROMO,
            }

        subtotal_dec = sum(
            (para_decimal(CARDAPIO[item.chave].preco) * item.qtd
             for item in sessao.carrinho if item.chave in CARDAPIO),
            para_decimal(0),
        )
        subtotal_dec = arredondar(subtotal_dec)
        promo_ativa = subtotal_dec >= para_decimal(VALOR_MINIMO_PROMO)
        desconto_dec = (
            arredondar(subtotal_dec * para_decimal(PERCENTUAL_DESCONTO_PROMO))
            if promo_ativa else para_decimal(0)
        )
        frete_dec = para_decimal(0) if promo_ativa else arredondar(sessao.frete_base)
        subtotal = como_float(subtotal_dec)
        desconto = como_float(desconto_dec)
        frete_cobrado = como_float(frete_dec)
        total_com_frete = como_float(subtotal_dec - desconto_dec + frete_dec)
        falta_promo = como_float(
            max(para_decimal(0), para_decimal(VALOR_MINIMO_PROMO) - subtotal_dec)
        )

        return {
            "subtotal": subtotal,
            "promo_ativa": promo_ativa,
            "desconto": desconto,
            "frete_cobrado": frete_cobrado,
            "total_com_frete": total_com_frete,
            "falta_promo": falta_promo,
        }

    def _adicionar_item_carrinho(
        self,
        sessao: SessaoCliente,
        chave: str,
        qtd: int,
        obs: str = "",
    ) -> None:
        if chave not in CARDAPIO or qtd <= 0:
            return
        self._garantir_numero_pedido(sessao)
        obs_limpa = obs.strip()

        for item in sessao.carrinho:
            if item.chave == chave and item.obs.lower() == obs_limpa.lower():
                item.qtd += qtd
                return

        sessao.carrinho.append(ItemCarrinho(chave=chave, qtd=qtd, obs=obs_limpa))

    def _consolidar_itens_carrinho(self, sessao: SessaoCliente) -> None:
        consolidado: list[ItemCarrinho] = []
        for item in sessao.carrinho:
            existente = next(
                (
                    c
                    for c in consolidado
                    if c.chave == item.chave and c.obs.lower() == item.obs.lower()
                ),
                None,
            )
            if existente:
                existente.qtd += item.qtd
            else:
                consolidado.append(item)
        sessao.carrinho = consolidado

    def _resolver_chaves_carrinho(self, sessao: SessaoCliente, termo_item: str) -> list[str]:
        chaves_no_carrinho = list(dict.fromkeys(item.chave for item in sessao.carrinho))
        correspondencias: list[str] = []

        for chave in chaves_no_carrinho:
            produto = CARDAPIO.get(chave)
            if not produto:
                continue
            nome_norm = normalizar_texto(produto.nome)
            if (
                termo_item in chave
                or termo_item in nome_norm
                or ("pizza" in termo_item and "pizza" in chave)
                or ("agua" in termo_item and "agua" in chave)
                or ("hamburguer" in termo_item and "hamburguer" in chave)
                or ("acai" in termo_item and "acai" in chave)
                or ("refri" in termo_item and "refrigerante" in chave)
                or ("cerveja" in termo_item and "cerveja" in chave)
                or ("vinho" in termo_item and "vinho" in chave)
            ):
                correspondencias.append(chave)

        return correspondencias

    def _carregar_itens_compra_anterior(
        self,
        sessao: SessaoCliente,
        ultimo_pedido: PedidoFinalizado,
        limpar_antes: bool,
    ) -> list[str]:
        """Carrega os itens da compra anterior no carrinho atual."""
        if limpar_antes:
            sessao.limpar_carrinho()

        avisos: list[str] = []
        for item_ant in ultimo_pedido.itens:
            produto = CARDAPIO.get(item_ant.chave)
            if not produto:
                continue

            if produto.alcoolico:
                if not sessao.maior_18_validado:
                    avisos.append(
                        f"🚫 *{item_ant.qtd}x {produto.nome}* não foi carregado (restrito a +18)."
                    )
                    continue
                saldo = self._consultar_saldo_alcool_disponivel(sessao)
                if item_ant.qtd > saldo:
                    avisos.append(
                        f"🚫 *{item_ant.qtd}x {produto.nome}* excede o limite de "
                        f"{LIMITE_BEBIDA_ALCOOLICA_POR_CPF} bebidas alcoólicas por CPF (saldo: {saldo} un.)."
                    )
                    continue

            self._adicionar_item_carrinho(sessao, item_ant.chave, item_ant.qtd, item_ant.obs)

        if ultimo_pedido.bairro and not sessao.bairro:
            frete, bairro_fmt = calcular_frete(ultimo_pedido.bairro)
            sessao.bairro = bairro_fmt
            sessao.frete_base = frete

        return avisos

    # --- Renderização de Mensagens e Relatórios ---
    def _formatar_lista_categoria(self, categoria: str) -> str:
        linhas = [
            f"• {produto.nome}: *R$ {produto.preco:.2f}*"
            + (" _(somente +18)_" if produto.alcoolico else "")
            for produto in CARDAPIO.values()
            if produto.categoria == categoria
        ]
        return "\n".join(linhas)

    def _texto_formas_pagamento_caixinhas(self, total: Optional[float] = None) -> str:
        """Exibe as formas de pagamento enumeradas em caixinhas claras."""
        if total is not None:
            max_p = calcular_max_parcelas_credito(total)
            if max_p == 1:
                info_cred = f"1x de R$ {total:.2f} à vista"
            elif max_p == 2:
                info_cred = f"até 2x de R$ {total / 2:.2f} sem juros"
            else:
                info_cred = f"até 3x de R$ {total / 3:.2f} sem juros"
        else:
            info_cred = "até 3x sem juros conforme valor"

        return (
            "*💳 FORMAS DE PAGAMENTO:*\n"
            "[ 1 ] *Pix* _(À vista — QR Code na hora)_\n"
            "[ 2 ] *Cartão de Débito* _(À vista - 1x)_\n"
            f"[ 3 ] *Cartão de Crédito* _({info_cred})_\n"
            "[ 4 ] *Ticket Alimentação* _(1x)_\n"
            "[ 5 ] *VR Alimentação* _(1x)_\n"
            "[ 6 ] *Alelo* _(1x)_"
        )

    def _bloco_status_cadastro_topo(self, sessao: SessaoCliente) -> str:
        """Exibe a opção de cadastro/identificação de forma enxuta no topo."""
        if sessao.cadastro:
            cad = sessao.cadastro
            end_curto = cad.formatar_endereco_completo() if cad.cep else "CEP não informado"
            return (
                f"👤 *Cadastro:* *{cad.apelido}* (`{mascarar_cpf(cad.cpf)}`)\n"
                f"📍 *Entrega:* {end_curto}\n"
                "   ↳ _editar cadastro_ | _remover cadastro_\n\n"
            )
        return (
            "[ 0 ] *Cadastro / Entrar com CPF* _(Apelido + CPF + Nascimento + CEP)_\n\n"
        )

    def texto_boas_vindas_inicial(self, sessao: Optional[SessaoCliente] = None) -> str:
        """
        Tela inicial limpa e essencial:
        Saudação oficial + Data/Hora + Cidade/Temperatura + Cadastro + Menu.
        """
        agora = datetime.now()
        saudacao, _, _ = pegar_saudacao()
        tempo = pegar_tempo_itabuna()
        menu_txt = self.texto_menu_completo(sessao)

        return (
            f"{saudacao}\n"
            f"📅 *Data/Hora:* {agora.strftime('%d/%m/%Y às %H:%M')}\n"
            f"📍 *Cidade:* Itabuna-BA | 🌡️ *Temperatura:* {tempo}\n\n"
            f"{menu_txt}"
        )

    def texto_menu_completo(self, sessao: Optional[SessaoCliente] = None) -> str:
        """Renderiza o menu de forma objetiva, sem poluição visual."""
        _, periodo, icone = pegar_saudacao()
        titulos_turno = {
            "manhã": "MENU DA MANHÃ",
            "tarde": "MENU DA TARDE",
            "noite": "MENU DA NOITE",
        }
        titulo_atual = titulos_turno[periodo]

        topo_cadastro = self._bloco_status_cadastro_topo(sessao) if sessao else ""
        comidas_txt = self._formatar_lista_categoria("comida")
        bebidas_txt = self._formatar_lista_categoria("bebida")

        return (
            f"{icone} *{titulo_atual} — MADBOT*\n\n"
            f"{topo_cadastro}"
            f"*🍕 COMIDAS*\n{comidas_txt}\n\n"
            f"*🥤 BEBIDAS*\n{bebidas_txt}\n\n"
            "*🛵 FRETE ITABUNA-BA:* Jorge Amado: *GRÁTIS* | Demais bairros: *R$ 12,00* "
            "_(Grátis + 5% OFF a partir de R$ 170,00)_\n\n"
            "📌 *OPÇÕES:* [ 0 ] Cadastro | [ 1 ] Comidas | [ 2 ] Bebidas | [ 3 ] Atendente | "
            "*carrinho* | *fechar* | *status* | *sair*"
        )

    def _formatar_resumo_compra_anterior(self, ult: PedidoFinalizado) -> str:
        """Formata os detalhes do pedido anterior salvo no PostgreSQL."""
        linhas_itens = "\n".join(
            f"   • {i.qtd}x {CARDAPIO[i.chave].nome}"
            + (f" _(Obs: {i.obs})_" if i.obs else "")
            for i in ult.itens
            if i.chave in CARDAPIO
        )
        data_txt = f" em {ult.criado_em}" if ult.criado_em else ""
        return (
            f"📦 *COMPRA ANTERIOR ({ult.id_pedido}{data_txt}):*\n"
            f"{linhas_itens}\n"
            f"   • Bairro: *{ult.bairro}* | Total: *R$ {ult.total:.2f}* ({ult.forma_pagamento})"
        )

    def _montar_tela_pos_cadastro(
        self,
        sessao: SessaoCliente,
        titulo_status: str,
        ultimo_pedido: Optional[PedidoFinalizado],
    ) -> str:
        """Exibe os dados cadastrais completos (incluindo CEP/endereço) e ações da compra anterior."""
        cad = sessao.cadastro
        assert cad is not None

        _, _, idade = validar_data_nascimento(cad.data_nascimento)
        faixa_txt = "+18 liberado" if idade >= 18 else "Menor de 18 anos"
        banco_txt = "PostgreSQL Nuvem ☁️" if self.db.conectado_nuvem else "Armazenamento Local"

        linhas = [
            f"{titulo_status}\n",
            "🪪 *DADOS DO CADASTRO:*",
            f"• Apelido: *{cad.apelido}*",
            f"• CPF: `{mascarar_cpf(cad.cpf)}`",
            f"• Nascimento: *{cad.data_nascimento}* ({idade} anos — {faixa_txt})",
            f"• Endereço: *{cad.formatar_endereco_completo()}*",
            f"• Banco: _{banco_txt}_\n",
            "🛠️ *Gerenciar:* *editar cadastro* | *remover cadastro*\n",
        ]

        if ultimo_pedido and ultimo_pedido.itens:
            sessao.estado = EstadoConversa.AGUARDANDO_ACAO_POS_CADASTRO
            linhas.extend([
                self._formatar_resumo_compra_anterior(ultimo_pedido),
                "\n🔄 *O que deseja fazer?*",
                "[ 1 ] *Novo pedido* (começar carrinho vazio)",
                "[ 2 ] *Adicionar no existente* (mesclar compra anterior no carrinho)",
                "[ 3 ] *Pedir de novo* (repetir compra anterior)",
                "\nDigite *1*, *2* ou *3*:",
            ])
        else:
            sessao.estado = EstadoConversa.MENU
            linhas.append("Digite *menu* ou envie seu pedido diretamente!")

        return "\n".join(linhas)

    def _resumo_carrinho(self, sessao: SessaoCliente) -> str:
        saudacao_nome = f", *{sessao.cadastro.apelido}*" if sessao.cadastro else ""
        if not sessao.carrinho:
            if sessao.ultimo_pedido_finalizado:
                ult = sessao.ultimo_pedido_finalizado
                return (
                    f"Seu carrinho atual está vazio{saudacao_nome}.\n"
                    f"📦 Último pedido: *{ult.id_pedido}* (Total: R$ {ult.total:.2f}).\n"
                    "Digite *pedir de novo*, *status* ou *menu*!"
                )
            return f"Seu carrinho está vazio{saudacao_nome}. Digite *menu* para escolher!"

        num_pedido = self._garantir_numero_pedido(sessao)
        calculo = self._calcular_totais(sessao)
        linhas = [f"🧾 *SEU CARRINHO{saudacao_nome.upper()} — PEDIDO {num_pedido}:*"]

        for item in sessao.carrinho:
            produto = CARDAPIO[item.chave]
            valor_item = produto.preco * item.qtd
            obs_txt = f" _(Obs: {item.obs})_" if item.obs else ""
            linhas.append(f"• {item.qtd}x {produto.nome} = R$ {valor_item:.2f}{obs_txt}")

        linhas.append(f"\nSubtotal: *R$ {calculo['subtotal']:.2f}*")

        if calculo["promo_ativa"]:
            linhas.append("🎉 *PROMOÇÃO +R$ 170 ATIVADA!* Frete Grátis + 5% OFF!")
            linhas.append(f"🏷️ Desconto (5%): *- R$ {calculo['desconto']:.2f}*")
        else:
            linhas.append(
                f"💡 Faltam *R$ {calculo['falta_promo']:.2f}* para *Frete Grátis + 5% OFF*!"
            )

        if sessao.bairro:
            frete_txt = "GRÁTIS 🎉" if calculo["frete_cobrado"] == 0 else f"R$ {calculo['frete_cobrado']:.2f}"
            linhas.append(f"🛵 Entrega ({sessao.bairro}): *{frete_txt}*")
            if sessao.endereco_entrega:
                linhas.append(f"📍 Local: _{sessao.endereco_entrega}_")
            linhas.append(f"💰 *TOTAL FINAL: R$ {calculo['total_com_frete']:.2f}*")
        else:
            linhas.append(f"💰 *TOTAL PARCIAL (sem frete): R$ {calculo['total_com_frete']:.2f}*")
            linhas.append("📍 Informe seu bairro ou faça o cadastro (*0*) para calcular a entrega.")

        linhas.append(
            "\nOpções: *fechar* | *adicionar [item]* | *diminuir 1 [item]* | *remover [item]* | *sair*"
        )
        return "\n".join(linhas)

    def _consultar_status_geral(self, sessao: SessaoCliente) -> str:
        linhas = ["📊 *STATUS DO ATENDIMENTO E ENTREGA*\n"]

        if sessao.cadastro:
            linhas.append(
                f"🪪 *Cliente:* *{sessao.cadastro.apelido}* (`{mascarar_cpf(sessao.cadastro.cpf)}`)\n"
            )

        if sessao.ultimo_pedido_finalizado:
            ult = sessao.ultimo_pedido_finalizado
            promo_info = " (5% OFF + Frete Grátis)" if ult.promo_aplicada else ""
            pag_info = (
                f"{ult.forma_pagamento} ({ult.parcelas}x de R$ {ult.total / ult.parcelas:.2f} sem juros)"
                if ult.forma_pagamento == "Cartão de Crédito" and ult.parcelas > 1
                else f"{ult.forma_pagamento} (À vista / 1x)"
            )
            rotulo_status = STATUS_PEDIDO.get(ult.status, ult.status)
            linhas.extend([
                f"📦 *Pedido {ult.id_pedido}:* {rotulo_status}",
                f"• Destino: *{ult.endereco_entrega or ult.bairro}*",
                f"• Total: *R$ {ult.total:.2f}*{promo_info}",
                f"• Pagamento: *{pag_info}*\n",
            ])
        elif sessao.carrinho:
            num_ped = self._garantir_numero_pedido(sessao)
            linhas.append(f"🛒 *Pedido {num_ped}:* Em montagem (digite *fechar* para concluir).\n")
        else:
            linhas.append("📦 *Entrega:* Nenhum pedido finalizado ainda.\n")

        if sessao.protocolo_atendimento and sessao.posicao_fila is not None:
            pos = sessao.posicao_fila
            fila_txt = "Você é o próximo!" if pos == 1 else f"{pos - 1} pessoa(s) na frente"
            linhas.extend([
                f"🎧 *Atendimento ({sessao.protocolo_atendimento}):* {sessao.atendente_escolhido} — *{pos}º lugar* ({fila_txt})\n",
            ])

        linhas.append("Digite *menu* para voltar ou *sair* para encerrar.")
        return "\n".join(linhas)

    # --- Fluxos Auxiliares de Pagamento e Fechamento ---
    def _iniciar_escolha_pagamento(self, sessao: SessaoCliente) -> str:
        calculo = self._calcular_totais(sessao)
        total = calculo["total_com_frete"]
        sessao.estado = EstadoConversa.AGUARDANDO_FORMA_PAGAMENTO

        return (
            "💳 *ESCOLHA A FORMA DE PAGAMENTO*\n"
            f"💰 Total a pagar: *R$ {total:.2f}*\n\n"
            f"{self._texto_formas_pagamento_caixinhas(total)}\n\n"
            "Digite o *número (1 a 6)* ou o *nome* da opção desejada:"
        )

    def _proximo_passo_pos_adicao(self, sessao: SessaoCliente, prefixo_aviso: str = "") -> str:
        bloco_prefixo = f"{prefixo_aviso}\n\n" if prefixo_aviso else ""

        if sessao.fila_pendencias:
            prox = sessao.fila_pendencias[0]
            obs_aviso = f" (Obs: _{prox.obs}_)" if prox.obs else ""

            if prox.chave == "pizza_indefinida":
                sessao.estado = EstadoConversa.AGUARDANDO_ESCOLHA_PIZZA
                return (
                    f"{bloco_prefixo}"
                    f"🍕 Você selecionou *{prox.qtd}x Pizza*{obs_aviso}. Qual opção deseja?\n"
                    "[ 1 ] *Pizza Pré-assada* — R$ 30,00 cada\n"
                    "[ 2 ] *Pizza Assada na hora* — R$ 49,90 cada\n\n"
                    "Digite *1* ou *2*:"
                )

            if prox.chave == "agua_indefinida":
                sessao.estado = EstadoConversa.AGUARDANDO_ESCOLHA_AGUA
                return (
                    f"{bloco_prefixo}"
                    f"💧 Você selecionou *{prox.qtd}x Água*{obs_aviso}. Qual você prefere?\n"
                    "[ 1 ] *Água sem gás* — R$ 3,00 cada\n"
                    "[ 2 ] *Água com gás* — R$ 4,00 cada\n\n"
                    "Digite *1* ou *2*:"
                )

        if sessao.itens_pendentes_18:
            if sessao.cpf:
                sessao.estado = EstadoConversa.AGUARDANDO_ANO_NASCIMENTO
                return (
                    f"{bloco_prefixo}"
                    "🔞 Seu pedido inclui bebida alcoólica (+18). Digite seu *ano de nascimento* (ex: 1998):"
                )
            sessao.estado = EstadoConversa.AGUARDANDO_CPF_18
            return (
                f"{bloco_prefixo}"
                f"🔞 Bebida alcoólica (+18, máx. {LIMITE_BEBIDA_ALCOOLICA_POR_CPF} un. por compra/CPF). "
                "Digite seu *CPF (11 números)* (ou *0* para cadastro completo):"
            )

        sessao.estado = EstadoConversa.MENU
        if sessao.carrinho:
            return f"{bloco_prefixo}🛒 Produto adicionado!\n\n{self._resumo_carrinho(sessao)}"
        return prefixo_aviso

    def _processar_remocao_ou_diminuicao(self, sessao: SessaoCliente, msg_raw: str) -> str:
        if not sessao.carrinho:
            return "Seu carrinho já está vazio! Nada para remover."

        msg_norm = normalizar_texto(msg_raw)
        eh_diminuir = msg_norm.startswith("diminuir")
        corpo = re.sub(r"^(diminuir|remover|retirar|tirar|excluir)\s+", "", msg_raw.strip(), flags=re.IGNORECASE)

        match_qtd = re.match(r"^(\d+)\s+(.+)$", corpo.strip())
        if match_qtd:
            qtd_remover = int(match_qtd.group(1))
            if qtd_remover <= 0:
                return "Informe uma quantidade maior que zero para remover."
            termo_item = normalizar_texto(match_qtd.group(2))
        else:
            qtd_remover = 1 if eh_diminuir else None
            termo_item = normalizar_texto(corpo)

        chaves_compativeis = self._resolver_chaves_carrinho(sessao, termo_item)

        if not chaves_compativeis:
            return f"Não encontrei *{corpo}* no seu carrinho.\n\n{self._resumo_carrinho(sessao)}"

        if len(chaves_compativeis) > 1:
            opcoes = " ou ".join(f"*{CARDAPIO[c].nome}*" for c in chaves_compativeis)
            return f"Você tem mais de um tipo no carrinho ({opcoes}). Especifique qual deseja remover!"

        chave_alvo = chaves_compativeis[0]
        nome_oficial = CARDAPIO[chave_alvo].nome
        restante_para_tirar = qtd_remover
        novo_carrinho: list[ItemCarrinho] = []
        removido_total = 0

        for item in reversed(sessao.carrinho):
            if item.chave != chave_alvo:
                novo_carrinho.append(item)
                continue

            if restante_para_tirar is None:
                removido_total += item.qtd
                continue

            if restante_para_tirar >= item.qtd:
                removido_total += item.qtd
                restante_para_tirar -= item.qtd
            else:
                nova_qtd = item.qtd - restante_para_tirar
                removido_total += restante_para_tirar
                restante_para_tirar = 0
                novo_carrinho.append(ItemCarrinho(chave=item.chave, qtd=nova_qtd, obs=item.obs))

        sessao.carrinho = list(reversed(novo_carrinho))
        if not sessao.carrinho:
            sessao.limpar_carrinho()

        return f"🗑️ Removido(s) *{removido_total}x {nome_oficial}*!\n\n{self._resumo_carrinho(sessao)}"

    def _processar_observacao_posterior(self, sessao: SessaoCliente, msg_raw: str) -> str:
        if not sessao.carrinho:
            return "Seu carrinho está vazio. Adicione um produto primeiro!"

        match = re.match(
            r"^obs(?:ervacao|ervação)?\s+([^:=\-]+?)\s*[:=\-]\s*(.+)$",
            msg_raw.strip(),
            flags=re.IGNORECASE,
        )
        if not match:
            return "Formato inválido. Use: *obs [produto]: [sua observação]* (ex: _obs pizza: sem cebola_)."

        termo_bruto = match.group(1).strip()
        termo_item = normalizar_texto(termo_bruto)
        nova_obs = match.group(2).strip()

        if not nova_obs:
            return "Informe o texto da observação após os dois-pontos."

        chaves_compativeis = self._resolver_chaves_carrinho(sessao, termo_item)
        if not chaves_compativeis:
            return f"Não encontrei *{termo_bruto}* no carrinho."

        if len(chaves_compativeis) > 1:
            opcoes = " ou ".join(f"*{CARDAPIO[c].nome}*" for c in chaves_compativeis)
            return f"Você tem mais de um tipo no carrinho ({opcoes}). Especifique qual deseja alterar!"

        chave_alvo = chaves_compativeis[0]
        produto = CARDAPIO.get(chave_alvo)
        nome_exibicao = produto.nome if produto else chave_alvo

        for item in reversed(sessao.carrinho):
            if item.chave == chave_alvo:
                item.obs = nova_obs
                self._consolidar_itens_carrinho(sessao)
                return (
                    f"📝 Observação atualizada em *{nome_exibicao}*: _{nova_obs}_\n\n"
                    f"{self._resumo_carrinho(sessao)}"
                )

        return f"Não encontrei *{termo_bruto}* no carrinho."

    def _finalizar_pedido(self, usuario_id: str, sessao: SessaoCliente) -> str:
        num_pedido = self._garantir_numero_pedido(sessao)
        calculo = self._calcular_totais(sessao)
        entrega = self._alocar_entrega(sessao, calculo["total_com_frete"])
        bairro_destino = sessao.bairro or "Itabuna"
        endereco_completo = (
            sessao.cadastro.formatar_endereco_completo()
            if sessao.cadastro and sessao.cadastro.cep
            else (sessao.endereco_entrega or f"Bairro {bairro_destino} — Itabuna-BA")
        )
        cpf_cliente = sessao.cpf or "00000000000"
        forma_pag = sessao.forma_pagamento or "Pix"
        parcelas = sessao.parcelas

        itens_estruturados: list[dict[str, Any]] = []
        itens_snapshot: list[ItemCarrinho] = []

        for item in sessao.carrinho:
            produto = CARDAPIO[item.chave]
            sub = round(produto.preco * item.qtd, 2)
            itens_snapshot.append(ItemCarrinho(chave=item.chave, qtd=item.qtd, obs=item.obs))
            itens_estruturados.append({
                "codigo": item.chave,
                "nome": produto.nome,
                "qtd": item.qtd,
                "obs": item.obs,
                "preco_unit": produto.preco,
                "subtotal": sub,
            })

        cpf_formatado = mascarar_cpf(cpf_cliente)

        status_inicial = "aguardando_pagamento" if forma_pag == "Pix" else "recebido"
        payload_pedido = {
            "status": status_inicial,
            "id_pedido": num_pedido,
            "usuario_id": usuario_id,
            "itens": itens_estruturados,
            "subtotal": calculo["subtotal"],
            "desconto": calculo["desconto"],
            "bairro": bairro_destino,
            "endereco_entrega": endereco_completo,
            "frete": calculo["frete_cobrado"],
            "total": calculo["total_com_frete"],
            "cpf": cpf_cliente,
            "forma_pagamento": forma_pag,
            "parcelas": parcelas,
            "entregador": entrega["entregador"],
            "veiculo": entrega["veiculo"],
            "placa": entrega["placa"],
        }
        self.db.salvar_pedido(payload_pedido)

        resumo_itens = "\n".join(
            f"  • {i['qtd']}x {i['nome']} (R$ {i['subtotal']:.2f})"
            + (f" — Obs: _{i['obs']}_" if i["obs"] else "")
            for i in itens_estruturados
        )

        sessao.ultimo_pedido_finalizado = PedidoFinalizado(
            id_pedido=num_pedido,
            total=calculo["total_com_frete"],
            bairro=bairro_destino,
            promo_aplicada=calculo["promo_ativa"],
            forma_pagamento=forma_pag,
            parcelas=parcelas,
            entregador=entrega["entregador"],
            veiculo=entrega["veiculo"],
            placa=entrega["placa"],
            endereco_entrega=endereco_completo,
            itens=itens_snapshot,
            criado_em=datetime.now().strftime("%d/%m/%Y %H:%M"),
            status=status_inicial,
        )
        if forma_pag == "Pix" and CHAVE_PIX_LANCHONETE:
            sessao.pix_pendente = (num_pedido, calculo["total_com_frete"])
        sessao.limpar_carrinho()
        sessao.estado = EstadoConversa.MENU

        frete_txt = "GRÁTIS 🎉" if calculo["frete_cobrado"] == 0 else f"R$ {calculo['frete_cobrado']:.2f}"
        bloco_promo = (
            f"🎉 *Promoção +R$ 170 aplicada:* Frete Grátis + 5% OFF (-R$ {calculo['desconto']:.2f})\n"
            if calculo["promo_ativa"]
            else ""
        )

        if forma_pag == "Cartão de Crédito" and parcelas > 1:
            valor_parcela = round(calculo["total_com_frete"] / parcelas, 2)
            detalhe_pagamento = f"{forma_pag} — *{parcelas}x de R$ {valor_parcela:.2f} sem juros*"
        else:
            detalhe_pagamento = f"{forma_pag} — *À vista (1x)*"

        bloco_pix = (
            f"\n{gerar_bloco_qrcode_pix(num_pedido, calculo['total_com_frete'])}"
            if forma_pag == "Pix"
            else ""
        )

        saudacao_cliente = f" para *{sessao.cadastro.apelido}*" if sessao.cadastro else ""

        titulo_pedido = (
            f"🧾 *PEDIDO REGISTRADO{saudacao_cliente.upper()} — NÚMERO {num_pedido}*\n"
            "_Aguardando o pagamento Pix para confirmar e iniciar o preparo._\n\n"
            if forma_pag == "Pix"
            else f"✅ *PEDIDO CONFIRMADO{saudacao_cliente.upper()} — NÚMERO {num_pedido}*\n\n"
        )
        return (
            f"{titulo_pedido}"
            f"*Itens:*\n{resumo_itens}\n\n"
            f"• Subtotal: R$ {calculo['subtotal']:.2f}\n"
            f"{bloco_promo}"
            f"• CPF na nota: {cpf_formatado}\n"
            f"• Local de entrega: *{endereco_completo}*\n"
            f"• Frete: {frete_txt}\n"
            f"• Total final: *R$ {calculo['total_com_frete']:.2f}*\n"
            f"• Pagamento: {detalhe_pagamento}\n"
            f"{bloco_pix}\n"
            f"📦 *Status:* {STATUS_PEDIDO[status_inicial]}\n\n"
            "Digite *status* para acompanhar ou *sair* para encerrar!"
        )

    def _encaminhar_atendente(self, sessao: SessaoCliente, nome_cliente: str) -> str:
        atendente = sessao.atendente_escolhido or "Marcos"
        self.contador_atendimentos += 1
        self._salvar_contadores()
        protocolo = f"ATD-{self.contador_atendimentos:03d}"

        self.filas_atendentes[atendente].append({
            "protocolo": protocolo,
            "cliente": nome_cliente,
        })
        posicao = len(self.filas_atendentes[atendente])
        sessao.protocolo_atendimento = protocolo
        sessao.posicao_fila = posicao
        sessao.estado = EstadoConversa.MENU
        sessao.nome_cliente_atendimento = nome_cliente

        numero_atendente = numeros_atendentes().get(normalizar_texto(atendente))
        if numero_atendente and sessao.telefone_whatsapp:
            sessao.atendimento_humano_ativo = True
            sessao.atendente_numero = numero_atendente
            self.whatsapp.enviar_mensagem_texto(
                numero_atendente,
                f"🎧 *Novo atendimento {protocolo}*\n"
                f"Cliente: *{nome_cliente}* (WhatsApp {sessao.telefone_whatsapp})\n"
                f"Para responder pelo bot: *@{sessao.telefone_whatsapp} sua mensagem*\n"
                f"Para encerrar: *encerrar @{sessao.telefone_whatsapp}*",
            )
            return (
                "🎧 *ATENDIMENTO ENCAMINHADO!*\n"
                f"• Cliente: *{nome_cliente}* | Atendente: *{atendente}*\n"
                f"• Protocolo: *{protocolo}*\n\n"
                f"Já avisei *{atendente}* no WhatsApp. Suas próximas mensagens "
                "serão encaminhadas para a equipe por aqui mesmo.\n"
                "Para voltar ao robô, digite *voltar ao bot*."
            )

        aviso_fila = (
            "Você é o próximo(a)!"
            if posicao == 1
            else f"Há *{posicao - 1} pessoa(s)* na sua frente."
        )
        return (
            "🎧 *ATENDIMENTO ENCAMINHADO!*\n"
            f"• Cliente: *{nome_cliente}* | Atendente: *{atendente}*\n"
            f"• Protocolo: *{protocolo}* | Fila: *{posicao}º lugar* ({aviso_fila})\n\n"
            "Digite *status*, *menu* ou *sair*."
        )

    # --- Manipuladores de Cadastro, CEP, Número/Anotação, Edição e Remoção ---
    def _iniciar_fluxo_cadastro(self, sessao: SessaoCliente) -> str:
        if sessao.cadastro:
            ultimo = self.db.buscar_ultimo_pedido_por_cpf(sessao.cadastro.cpf)
            return self._montar_tela_pos_cadastro(
                sessao,
                f"👋 Olá novamente, *{sessao.cadastro.apelido}*!",
                ultimo,
            )

        sessao.estado = EstadoConversa.AGUARDANDO_DADOS_CADASTRO
        return (
            "🪪 *CADASTRO SIMPLES / ENTRAR COM CPF*\n\n"
            "Digite **na mesma linha**:\n"
            "👉 *Como quer ser chamado(a)* + *CPF* + *Data de Nascimento* + *CEP*\n"
            "📌 Exemplo: `João Silva 12345678901 15/05/1995 45600-080`\n\n"
            "💡 _Já tem cadastro neste número? Digite apenas o seu **CPF** para carregar seus dados._"
        )

    def _tratar_estado_dados_cadastro(
        self,
        sessao: SessaoCliente,
        msg_raw: str,
        telefone_whatsapp: Optional[str] = None,
    ) -> str:
        texto = msg_raw.strip()

        # Caso 1: Usuário digitou apenas o CPF (login / reconhecimento rápido)
        apenas_digitos = re.sub(r"\D", "", texto)
        if re.fullmatch(r"[\d.\-]+", texto) and len(apenas_digitos) == 11:
            if not validar_cpf(apenas_digitos):
                return "❌ CPF inválido! Digite um CPF válido ou envie: *Apelido + CPF + Nascimento + CEP*."

            cliente_existente = self.db.buscar_cliente_por_cpf(apenas_digitos)
            if not cliente_existente:
                return (
                    f"🔍 Cadastro não encontrado para `{mascarar_cpf(apenas_digitos)}`.\n"
                    "Digite **na mesma linha**: *Apelido + CPF + Data de Nascimento + CEP*\n"
                    "📌 Exemplo: `Maria Souza 12345678901 20/08/1992 45600-080`"
                )

            # Seguranca: CPF sozinho nao e senha. O login rapido so carrega o
            # cadastro se a mensagem vier do MESMO numero de WhatsApp vinculado.
            if not telefones_iguais(telefone_whatsapp, cliente_existente.telefone_whatsapp):
                if cliente_existente.telefone_whatsapp:
                    return (
                        "🔒 Por segurança, este cadastro só pode ser acessado pelo "
                        "número de WhatsApp já vinculado a ele.\n"
                        "Se você trocou de número, fale com um atendente para atualizar o cadastro."
                    )
                return (
                    "🔒 Por segurança, o CPF sozinho não libera o cadastro.\n"
                    "Para vincular este número ao seu cadastro, envie na mesma linha: "
                    "*Apelido + CPF + Data de Nascimento + CEP* exatamente como no cadastro."
                )

            ultimo_pedido = self._vincular_cliente_na_sessao(sessao, cliente_existente)
            return self._montar_tela_pos_cadastro(
                sessao,
                f"✅ Bem-vindo(a) de volta, *{cliente_existente.apelido}*!",
                ultimo_pedido,
            )

        # Caso 2: Linha única com Apelido + CPF + Data de Nascimento + CEP
        apelido, cpf_limpo, data_nasc, cep_limpo, erro = parse_cadastro_linha_unica(texto)
        if erro or not apelido or not cpf_limpo or not data_nasc or not cep_limpo:
            return (
                f"{erro}\n\n"
                "Formato esperado na mesma linha:\n"
                "📌 `Apelido + CPF + Data de Nascimento + CEP`\n"
                "Exemplo: `Carlos Lima 12345678901 10/04/1990 45600-080`"
            )

        # Seguranca: se ja existe cadastro para este CPF, so permite atualizar/
        # vincular numero quando (a) a mensagem vem do numero ja vinculado, ou
        # (b) nascimento + CEP conferem com o cadastro (vinculo inicial).
        cadastro_previo = self.db.buscar_cliente_por_cpf(cpf_limpo)
        if cadastro_previo:
            mesmo_numero = telefones_iguais(
                telefone_whatsapp, cadastro_previo.telefone_whatsapp
            )
            dados_conferem = (
                cadastro_previo.data_nascimento == data_nasc
                and re.sub(r"\D", "", cadastro_previo.cep or "") == cep_limpo
            )
            if cadastro_previo.telefone_whatsapp and not mesmo_numero:
                return (
                    "🔒 Este CPF já possui cadastro vinculado a outro número de WhatsApp.\n"
                    "Por segurança, ele não pode ser alterado por aqui. "
                    "Fale com um atendente se você trocou de número."
                )
            if not mesmo_numero and not dados_conferem:
                return (
                    "🔒 Já existe um cadastro para este CPF e os dados informados não conferem.\n"
                    "Confira apelido, data de nascimento e CEP do cadastro ou fale com um atendente."
                )

        info_cep = consultar_cep_localizacao(cep_limpo)
        cliente_parcial = self.db.salvar_ou_atualizar_cliente(
            cpf=cpf_limpo,
            apelido=apelido,
            data_nascimento=data_nasc,
            cep=cep_limpo,
            logradouro=info_cep["logradouro"],
            bairro=info_cep["bairro"],
            telefone_whatsapp=telefone_whatsapp,
        )
        self._vincular_cliente_na_sessao(sessao, cliente_parcial)
        sessao.estado = EstadoConversa.AGUARDANDO_NUMERO_ANOTACAO_ENDERECO

        frete_est, bairro_fmt = calcular_frete(info_cep["bairro"])
        frete_info = "GRÁTIS 🎉" if frete_est == 0 else f"R$ {frete_est:.2f}"

        return (
            f"📍 *LOCALIZAÇÃO ENCONTRADA PELO CEP `{formatar_cep(cep_limpo)}`:*\n"
            f"• Logradouro: *{info_cep['logradouro']}*\n"
            f"• Bairro: *{bairro_fmt}* ({info_cep['cidade']}-{info_cep['uf']}) — Frete: *{frete_info}*\n\n"
            "🏠 Agora confirme **apenas o número da casa** e, se quiser, deixe sua **anotação** de entrega:\n"
            "📌 Exemplo: `142 - Portão branco, ao lado da padaria` (ou apenas `142`)"
        )

    def _tratar_estado_numero_anotacao_endereco(
        self,
        sessao: SessaoCliente,
        msg_raw: str,
    ) -> str:
        """Registra o número da casa e a anotação opcional do cliente no cadastro."""
        if not sessao.cadastro:
            sessao.estado = EstadoConversa.MENU
            return "Sessão expirada. Digite *0* ou *cadastro* para iniciar novamente."

        entrada = msg_raw.strip()
        if not entrada:
            return "❌ Informe o *número da casa* (ex: `142` ou `142 - Portão branco`):"

        # Separa número da casa e anotação por '-', ',', ';' ou 'obs:'
        match_sep = re.match(
            r"^([A-Za-z0-9/\-]+(?:\s*(?:casa|apto|ap|bloco|bl|fundos|s/n)\s*[A-Za-z0-9]*)?)"
            r"(?:\s*(?:[-,;]|obs(?:ervacao|ervação)?\s*[:\-])\s*(.+))?$",
            entrada,
            flags=re.IGNORECASE,
        )
        if match_sep:
            numero_casa = match_sep.group(1).strip().upper()
            anotacao = (match_sep.group(2) or "").strip()
        else:
            partes = entrada.split(" ", 1)
            numero_casa = partes[0].strip().upper()
            anotacao = partes[1].strip() if len(partes) > 1 else ""

        if not re.search(r"(\d|s/n|sn)", numero_casa, flags=re.IGNORECASE):
            return (
                "❌ Informe um *número de casa* válido (ou `S/N` se não houver número), "
                "seguido da anotação opcional. Ex: `142 - Casa de esquina`:"
            )

        cad = sessao.cadastro
        cliente_atualizado = self.db.salvar_ou_atualizar_cliente(
            cpf=cad.cpf,
            apelido=cad.apelido,
            data_nascimento=cad.data_nascimento,
            cep=cad.cep,
            logradouro=cad.logradouro,
            bairro=cad.bairro,
            numero_casa=numero_casa,
            anotacao_entrega=anotacao,
            telefone_whatsapp=cad.telefone_whatsapp,
        )
        ultimo_pedido = self._vincular_cliente_na_sessao(sessao, cliente_atualizado)
        return self._montar_tela_pos_cadastro(
            sessao,
            f"🎉 Cadastro concluído com sucesso, *{cliente_atualizado.apelido}*!",
            ultimo_pedido,
        )

    def _tratar_estado_acao_pos_cadastro(
        self,
        sessao: SessaoCliente,
        msg_raw: str,
        msg: str,
    ) -> str:
        """Processa a escolha sobre a compra anterior: novo pedido, adicionar ou pedir de novo."""
        if msg in ("editar", "editar cadastro", "alterar cadastro"):
            return self._iniciar_edicao_cadastro(sessao)

        if msg in ("remover", "remover cadastro", "excluir cadastro", "apagar cadastro"):
            return self._iniciar_remocao_cadastro(sessao)

        ultimo = sessao.ultimo_pedido_finalizado

        if msg in ("1", "novo", "novo pedido"):
            sessao.limpar_carrinho()
            sessao.estado = EstadoConversa.MENU
            nome = sessao.cadastro.apelido if sessao.cadastro else "cliente"
            return (
                f"🆕 Perfeito, *{nome}*! Iniciamos um *novo pedido* do zero.\n\n"
                f"{self.texto_menu_completo(sessao)}"
            )

        if msg in ("2", "adicionar", "adicionar existente", "adicionar no existente", "somar"):
            if not ultimo or not ultimo.itens:
                sessao.estado = EstadoConversa.MENU
                return "Você não possui itens na compra anterior. Digite o que deseja pedir!"

            avisos = self._carregar_itens_compra_anterior(sessao, ultimo, limpar_antes=False)
            sessao.estado = EstadoConversa.MENU
            bloco_aviso = ("\n".join(avisos) + "\n\n") if avisos else ""
            return (
                f"{bloco_aviso}➕ Itens da compra anterior (*{ultimo.id_pedido}*) adicionados ao pedido atual!\n\n"
                f"{self._resumo_carrinho(sessao)}"
            )

        if msg in ("3", "pedir de novo", "repetir", "repetir pedido"):
            if not ultimo or not ultimo.itens:
                sessao.estado = EstadoConversa.MENU
                return "Você não possui uma compra anterior para repetir."

            avisos = self._carregar_itens_compra_anterior(sessao, ultimo, limpar_antes=True)
            sessao.estado = EstadoConversa.MENU
            bloco_aviso = ("\n".join(avisos) + "\n\n") if avisos else ""
            return (
                f"{bloco_aviso}🔁 Pedido anterior (*{ultimo.id_pedido}*) carregado no carrinho!\n\n"
                f"{self._resumo_carrinho(sessao)}"
            )

        return (
            "Escolha uma opção:\n"
            "[ 1 ] *Novo pedido*\n"
            "[ 2 ] *Adicionar no existente*\n"
            "[ 3 ] *Pedir de novo*\n"
            "Ou digite *editar cadastro* | *remover cadastro* | *menu*"
        )

    def _iniciar_edicao_cadastro(self, sessao: SessaoCliente) -> str:
        if not sessao.cadastro:
            return "Você ainda não possui cadastro ativo. Digite *0* ou *cadastro* para criar!"

        sessao.estado = EstadoConversa.AGUARDANDO_EDICAO_CADASTRO
        cad = sessao.cadastro
        return (
            f"✏️ *EDITAR CADASTRO (CPF: `{mascarar_cpf(cad.cpf)}`)*\n"
            f"• Atual: *{cad.apelido}* | Nasc.: *{cad.data_nascimento}* | CEP: *{formatar_cep(cad.cep)}*\n"
            f"• Endereço: *{cad.formatar_endereco_completo()}*\n\n"
            "Digite os novos dados na mesma linha (Apelido, Data DD/MM/AAAA e/ou CEP 00000-000):\n"
            "📌 Exemplo: `Carlinhos 15/05/1995 45600-080`\n"
            "_(Ou digite *cancelar* para voltar)_"
        )

    def _tratar_estado_edicao_cadastro(self, sessao: SessaoCliente, msg_raw: str) -> str:
        if not sessao.cadastro:
            sessao.estado = EstadoConversa.MENU
            return "Nenhum cadastro ativo para editar."

        texto = msg_raw.strip()
        novo_apelido = sessao.cadastro.apelido
        nova_data = sessao.cadastro.data_nascimento
        novo_cep = sessao.cadastro.cep
        novo_logradouro = sessao.cadastro.logradouro
        novo_bairro = sessao.cadastro.bairro
        cep_alterado = False

        match_data = re.search(r"\b(\d{2}[/\-.]\d{2}[/\-.]\d{4})\b", texto)
        if match_data:
            valida, data_fmt, _ = validar_data_nascimento(match_data.group(1))
            if not valida:
                return "❌ Data de nascimento inválida! Use `DD/MM/AAAA`."
            nova_data = data_fmt
            texto = (texto[: match_data.start()] + " " + texto[match_data.end() :]).strip()

        match_cep = re.search(r"(?<!\d)(\d{5}-?\d{3})(?!\d)", texto)
        if match_cep:
            cep_digitos = re.sub(r"\D", "", match_cep.group(1))
            if not validar_cep(cep_digitos):
                return "❌ CEP inválido! Informe 8 dígitos (ex: `45600-080`)."
            novo_cep = cep_digitos
            info_cep = consultar_cep_localizacao(cep_digitos)
            novo_logradouro = info_cep["logradouro"]
            novo_bairro = info_cep["bairro"]
            cep_alterado = True
            texto = (texto[: match_cep.start()] + " " + texto[match_cep.end() :]).strip()

        texto_limpo = re.sub(r"[,;|/\-]+", " ", texto)
        texto_limpo = re.sub(r"\s+", " ", texto_limpo).strip()
        if texto_limpo:
            if len(texto_limpo) < 2 or not re.search(r"[A-Za-zÀ-ÖØ-öø-ÿ]", texto_limpo):
                return "❌ Apelido inválido! Informe pelo menos 2 letras."
            novo_apelido = texto_limpo.title()

        atualizado = self.db.salvar_ou_atualizar_cliente(
            cpf=sessao.cadastro.cpf,
            apelido=novo_apelido,
            data_nascimento=nova_data,
            cep=novo_cep,
            logradouro=novo_logradouro,
            bairro=novo_bairro,
            numero_casa=sessao.cadastro.numero_casa,
            anotacao_entrega=sessao.cadastro.anotacao_entrega,
            telefone_whatsapp=sessao.cadastro.telefone_whatsapp,
        )
        ultimo = self._vincular_cliente_na_sessao(sessao, atualizado)

        if cep_alterado:
            sessao.estado = EstadoConversa.AGUARDANDO_NUMERO_ANOTACAO_ENDERECO
            return (
                f"📍 Novo CEP `{formatar_cep(novo_cep)}` localizado: *{novo_logradouro}* — Bairro *{novo_bairro}*.\n"
                "🏠 Confirme **apenas o número da casa** e sua **anotação** (ex: `142 - Portão azul`):"
            )

        return self._montar_tela_pos_cadastro(
            sessao,
            "✅ Dados do cadastro atualizados!",
            ultimo,
        )

    def _iniciar_remocao_cadastro(self, sessao: SessaoCliente) -> str:
        if not sessao.cadastro:
            return "Você não possui cadastro ativo para remover."

        sessao.estado = EstadoConversa.AGUARDANDO_CONFIRMACAO_REMOCAO_CADASTRO
        return (
            f"⚠️ Remover permanentemente o cadastro de *{sessao.cadastro.apelido}* "
            f"(CPF: `{mascarar_cpf(sessao.cadastro.cpf)}`)?\n"
            "Digite *sim* para confirmar ou *nao* para cancelar:"
        )

    def _tratar_estado_confirmacao_remocao_cadastro(
        self,
        sessao: SessaoCliente,
        msg: str,
    ) -> str:
        if msg in ("sim", "confirmar", "excluir", "remover"):
            if sessao.cadastro:
                cpf_removido = mascarar_cpf(sessao.cadastro.cpf)
                self.db.remover_cliente(sessao.cadastro.cpf)
                sessao.desvincular_cadastro()
                sessao.estado = EstadoConversa.MENU
                return (
                    f"🗑️ Cadastro `{cpf_removido}` removido com sucesso!\n"
                    "Digite *0* ou *cadastro* para criar um novo quando quiser."
                )

        sessao.estado = EstadoConversa.MENU
        return "👍 Exclusão cancelada! Seus dados cadastrais foram mantidos."

    # --- Manipuladores Isolados por Estado (Pedidos, Frete, Pagamento e Suporte) ---
    def _tratar_estado_escolha_pizza(self, sessao: SessaoCliente, msg: str) -> str:
        if not sessao.fila_pendencias:
            sessao.estado = EstadoConversa.MENU
            return self.texto_menu_completo(sessao)

        pendencia = sessao.fila_pendencias[0]
        if msg in ("1", "pre", "pre assada", "pre-assada", "pizza pre assada", "pizza pre-assada"):
            chave_pizza = "pizza_pre_assada"
        elif msg in ("2", "assada", "pizza assada"):
            chave_pizza = "pizza_assada"
        else:
            return "Opção inválida. Digite *1* (Pré-assada — R$ 30,00) ou *2* (Assada — R$ 49,90):"

        sessao.fila_pendencias.pop(0)
        self._adicionar_item_carrinho(sessao, chave_pizza, pendencia.qtd, pendencia.obs)
        return self._proximo_passo_pos_adicao(sessao)

    def _tratar_estado_escolha_agua(self, sessao: SessaoCliente, msg: str) -> str:
        if not sessao.fila_pendencias:
            sessao.estado = EstadoConversa.MENU
            return self.texto_menu_completo(sessao)

        pendencia = sessao.fila_pendencias[0]
        if msg in ("1", "sem", "sem gas", "agua sem gas"):
            chave_agua = "agua_sem_gas"
        elif msg in ("2", "com", "com gas", "agua com gas"):
            chave_agua = "agua_gas"
        else:
            return "Opção inválida. Digite *1* (Água sem gás — R$ 3,00) ou *2* (Água com gás — R$ 4,00):"

        sessao.fila_pendencias.pop(0)
        self._adicionar_item_carrinho(sessao, chave_agua, pendencia.qtd, pendencia.obs)
        return self._proximo_passo_pos_adicao(sessao)

    def _tratar_estado_cpf_18(
        self, sessao: SessaoCliente, msg_raw: str, telefone_whatsapp: Optional[str] = None
    ) -> str:
        cpf_limpo = re.sub(r"\D", "", msg_raw)
        if not validar_cpf(cpf_limpo):
            return "❌ CPF inválido! Digite um CPF válido com 11 números (ex: 12345678901) ou *cancelar*."

        cadastro_existente = self.db.buscar_cliente_por_cpf(cpf_limpo)
        ja_comprado_cpf = self.db.consultar_total_alcool_cpf(cpf_limpo)
        qtd_pendente = sum(item.qtd for item in sessao.itens_pendentes_18)
        saldo_cpf = max(0, LIMITE_BEBIDA_ALCOOLICA_POR_CPF - ja_comprado_cpf)

        if qtd_pendente > saldo_cpf:
            sessao.cpf = cpf_limpo
            sessao.itens_pendentes_18.clear()
            sessao.estado = EstadoConversa.MENU
            aviso_cota = (
                f"🚫 *Limite por CPF atingido!* Este CPF já adquiriu *{ja_comprado_cpf}* bebida(s) alcoólica(s) "
                f"(teto: *{LIMITE_BEBIDA_ALCOOLICA_POR_CPF} un.* | saldo: *{saldo_cpf} un.*)."
            )
            return f"{aviso_cota}\n\n{self._resumo_carrinho(sessao)}"

        if cadastro_existente and telefones_iguais(
            telefone_whatsapp, cadastro_existente.telefone_whatsapp
        ):
            self._vincular_cliente_na_sessao(sessao, cadastro_existente)
            if not sessao.maior_18_validado:
                sessao.itens_pendentes_18.clear()
                sessao.estado = EstadoConversa.MENU
                return (
                    f"🚫 Cadastro de *{cadastro_existente.apelido}* identificado, porém menor de 18 anos. "
                    f"Os itens +18 foram descartados!\n\n{self._resumo_carrinho(sessao)}"
                )
            for item_18 in sessao.itens_pendentes_18:
                self._adicionar_item_carrinho(sessao, item_18.chave, item_18.qtd, item_18.obs)
            sessao.itens_pendentes_18.clear()
            sessao.estado = EstadoConversa.MENU
            return (
                f"✅ Cadastro de *{cadastro_existente.apelido}* reconhecido (+18 confirmado)!\n\n"
                f"{self._resumo_carrinho(sessao)}"
            )

        sessao.cpf = cpf_limpo
        sessao.estado = EstadoConversa.AGUARDANDO_ANO_NASCIMENTO
        return "✅ CPF válido! Agora informe seu *ano de nascimento* (4 dígitos, ex: 1998):"

    def _tratar_estado_ano_nascimento(self, sessao: SessaoCliente, msg: str) -> str:
        if not re.fullmatch(r"\d{4}", msg):
            return "❌ Ano inválido! Digite apenas o ano com 4 dígitos (ex: 1995)."

        ano = int(msg)
        ano_atual = datetime.now().year
        if ano < (ano_atual - 120) or ano > ano_atual:
            return "❌ Ano fora do intervalo válido. Tente novamente (ex: 1995)."

        idade = ano_atual - ano
        if idade < 18:
            sessao.itens_pendentes_18.clear()
            sessao.estado = EstadoConversa.MENU
            return (
                f"🚫 Você tem {idade} anos. Bebidas alcoólicas são proibidas para menores de 18 anos.\n\n"
                f"{self._resumo_carrinho(sessao)}"
            )

        sessao.maior_18_validado = True
        for item_18 in sessao.itens_pendentes_18:
            self._adicionar_item_carrinho(sessao, item_18.chave, item_18.qtd, item_18.obs)
        sessao.itens_pendentes_18.clear()
        sessao.estado = EstadoConversa.MENU
        return f"✅ {idade} anos confirmados — bebida liberada!\n\n{self._resumo_carrinho(sessao)}"

    def _tratar_estado_bairro_consulta(self, sessao: SessaoCliente, msg_raw: str) -> str:
        bairro_limpo = msg_raw.strip()
        if len(bairro_limpo) < 2 or bairro_limpo.isdigit():
            return "Informe um nome de bairro válido em Itabuna-BA (ex: Jorge Amado, Centro, São Caetano):"

        frete, bairro_fmt = calcular_frete(bairro_limpo)
        sessao.bairro = bairro_fmt
        sessao.frete_base = frete
        sessao.estado = EstadoConversa.MENU
        if frete == 0:
            return f"🎉 Você é do bairro *{bairro_fmt}*! *FRETE GRÁTIS!* Faça seu pedido quando quiser."
        return (
            f"🛵 Frete para *{bairro_fmt}*: *R$ {frete:.2f}* "
            "(ou *GRÁTIS + 5% OFF* em compras a partir de R$ 170,00!)."
        )

    def _tratar_estado_bairro_fechamento(self, sessao: SessaoCliente, msg_raw: str) -> str:
        bairro_limpo = msg_raw.strip()
        if len(bairro_limpo) < 2 or bairro_limpo.isdigit():
            return "❌ Bairro inválido! Digite o nome do seu bairro em Itabuna-BA (ex: Jorge Amado, Centro, Conceição):"

        frete, bairro_fmt = calcular_frete(bairro_limpo)
        sessao.bairro = bairro_fmt
        sessao.frete_base = frete
        calculo = self._calcular_totais(sessao)

        if calculo["promo_ativa"]:
            frete_txt = "GRÁTIS 🎉 (Promoção +R$ 170 + 5% OFF!)"
        elif frete == 0:
            frete_txt = "GRÁTIS 🎉"
        else:
            frete_txt = f"R$ {frete:.2f}"

        if not sessao.cpf:
            sessao.estado = EstadoConversa.AGUARDANDO_CPF_FECHAMENTO
            return (
                f"📍 Bairro *{bairro_fmt}* registrado (Frete: {frete_txt}).\n"
                "Para prosseguir com o fechamento, digite seu *CPF (11 números)*:"
            )

        return (
            f"📍 Bairro *{bairro_fmt}* registrado (Frete: {frete_txt}).\n\n"
            f"{self._iniciar_escolha_pagamento(sessao)}"
        )

    def _tratar_estado_cpf_fechamento(
        self, sessao: SessaoCliente, msg_raw: str, telefone_whatsapp: Optional[str] = None
    ) -> str:
        cpf_limpo = re.sub(r"\D", "", msg_raw)
        if not validar_cpf(cpf_limpo):
            return "❌ CPF inválido! Informe os 11 números de um CPF válido para continuar:"

        cadastro_existente = self.db.buscar_cliente_por_cpf(cpf_limpo)
        if cadastro_existente and telefones_iguais(
            telefone_whatsapp, cadastro_existente.telefone_whatsapp
        ):
            self._vincular_cliente_na_sessao(sessao, cadastro_existente)
            return (
                f"✅ Cadastro de *{cadastro_existente.apelido}* reconhecido!\n\n"
                f"{self._iniciar_escolha_pagamento(sessao)}"
            )

        sessao.cpf = cpf_limpo
        return f"✅ CPF registrado!\n\n{self._iniciar_escolha_pagamento(sessao)}"

    def _tratar_estado_forma_pagamento(
        self,
        usuario_id: str,
        sessao: SessaoCliente,
        msg: str,
    ) -> str:
        """
        Processa todas as formas de pagamento (Pix, Débito, Crédito, Ticket, VR, Alelo),
        aceitando números, caixinhas '[2]', '[3]', nomes completos ou abreviações.
        """
        msg_limpa = re.sub(r"[\[\]\(\)\.\-:]", " ", msg)
        msg_limpa = re.sub(r"\s+", " ", msg_limpa).strip()

        # [ 1 ] Pix
        if msg_limpa in ("1", "pix", "1 pix"):
            sessao.forma_pagamento = "Pix"
            sessao.parcelas = 1
            return self._finalizar_pedido(usuario_id, sessao)

        # [ 2 ] Cartão de Débito
        if (
            msg_limpa in ("2", "debito", "2 debito", "cartao de debito", "cartao debito", "2 cartao de debito", "2 cartao debito")
            or ("debito" in msg_limpa and "credito" not in msg_limpa)
        ):
            sessao.forma_pagamento = "Cartão de Débito"
            sessao.parcelas = 1
            return self._finalizar_pedido(usuario_id, sessao)

        # [ 3 ] Cartão de Crédito (com detecção opcional de parcelas na mesma mensagem)
        eh_credito = (
            msg_limpa in ("3", "credito", "3 credito", "cartao de credito", "cartao credito", "3 cartao de credito", "3 cartao credito")
            or ("credito" in msg_limpa and "debito" not in msg_limpa)
        )
        if eh_credito:
            sessao.forma_pagamento = "Cartão de Crédito"
            calculo = self._calcular_totais(sessao)
            total = calculo["total_com_frete"]
            max_parcelas = calcular_max_parcelas_credito(total)

            # Verifica se o usuário já informou a parcela junto (ex: "credito 2x" ou "3 2x")
            match_parc_inline = re.search(r"(?:^|\s)(\d+)\s*x\b", msg_limpa)
            if not match_parc_inline:
                match_parc_inline = re.fullmatch(r"(?:3|credito|cartao\s+(?:de\s+)?credito)\s+(\d+)", msg_limpa)

            if match_parc_inline:
                qtd_parcelas = int(match_parc_inline.group(1))
                if 1 <= qtd_parcelas <= max_parcelas:
                    sessao.parcelas = qtd_parcelas
                    return self._finalizar_pedido(usuario_id, sessao)
                return (
                    f"❌ Para o valor de R$ {total:.2f}, o parcelamento permitido é de "
                    f"*1x* até *{max_parcelas}x sem juros*. Escolha novamente:"
                )

            if max_parcelas == 1:
                sessao.parcelas = 1
                return self._finalizar_pedido(usuario_id, sessao)

            sessao.estado = EstadoConversa.AGUARDANDO_PARCELAS_CREDITO
            opcoes_linhas = [
                f"💳 *PARCELAMENTO NO CARTÃO DE CRÉDITO (Total: R$ {total:.2f})*",
                f"[ 1 ] *1x* de R$ {total:.2f} _(à vista)_",
                f"[ 2 ] *2x* de R$ {total / 2:.2f} _(sem juros)_",
            ]
            if max_parcelas == 3:
                opcoes_linhas.append(f"[ 3 ] *3x* de R$ {total / 3:.2f} _(sem juros)_")
            opcoes_linhas.append(f"\nDigite o número de parcelas (*1* a *{max_parcelas}*):")
            return "\n".join(opcoes_linhas)

        # [ 4 ] Ticket Alimentação
        if msg_limpa in ("4", "4 ticket", "ticket", "ticket alimentacao", "vale alimentacao"):
            sessao.forma_pagamento = "Ticket Alimentação"
            sessao.parcelas = 1
            return self._finalizar_pedido(usuario_id, sessao)

        # [ 5 ] VR Alimentação
        if msg_limpa in ("5", "5 vr", "vr", "vr alimentacao", "vale refeicao"):
            sessao.forma_pagamento = "VR Alimentação"
            sessao.parcelas = 1
            return self._finalizar_pedido(usuario_id, sessao)

        # [ 6 ] Alelo
        if msg_limpa in ("6", "6 alelo", "alelo"):
            sessao.forma_pagamento = "Alelo"
            sessao.parcelas = 1
            return self._finalizar_pedido(usuario_id, sessao)

        calculo = self._calcular_totais(sessao)
        return (
            "❌ Opção inválida. Escolha uma das caixinhas abaixo:\n\n"
            f"{self._texto_formas_pagamento_caixinhas(calculo['total_com_frete'])}\n\n"
            "Digite o *número (1 a 6)* ou o *nome* da opção desejada:"
        )

    def _tratar_estado_parcelas_credito(
        self,
        usuario_id: str,
        sessao: SessaoCliente,
        msg: str,
    ) -> str:
        calculo = self._calcular_totais(sessao)
        max_parcelas = calcular_max_parcelas_credito(calculo["total_com_frete"])
        msg_limpa = re.sub(r"[\[\]\(\)\.\-:]", " ", msg).strip()
        match_parcela = re.fullmatch(r"(\d+)\s*x?", msg_limpa)

        if not match_parcela:
            return f"❌ Opção inválida. Digite o número de parcelas (*1* a *{max_parcelas}*):"

        qtd_parcelas = int(match_parcela.group(1))
        if qtd_parcelas < 1 or qtd_parcelas > max_parcelas:
            return f"❌ Para este valor, o parcelamento permitido é de *1x* até *{max_parcelas}x sem juros*:"

        sessao.parcelas = qtd_parcelas
        return self._finalizar_pedido(usuario_id, sessao)

    def _tratar_estado_atendente(self, sessao: SessaoCliente, msg: str) -> str:
        escolhido = next(
            (nome for chave, nome in ATENDENTES.items() if re.search(rf"\b{chave}\b", msg)),
            None,
        )
        if not escolhido:
            escolhido = min(self.filas_atendentes, key=lambda k: len(self.filas_atendentes[k]))
        sessao.atendente_escolhido = escolhido

        if sessao.cadastro:
            return self._encaminhar_atendente(sessao, sessao.cadastro.apelido)

        sessao.estado = EstadoConversa.AGUARDANDO_NOME_CLIENTE
        return f"🙏 Perfeito! Vou te encaminhar para *{escolhido}*. Qual é o seu nome?"

    def _tratar_estado_nome_cliente(self, sessao: SessaoCliente, msg_raw: str) -> str:
        nome_limpo = msg_raw.strip()
        if not re.fullmatch(r"[A-Za-zÀ-ÖØ-öø-ÿ\s]{2,50}", nome_limpo):
            return "❌ Informe um nome válido (apenas letras, mínimo 2 caracteres):"
        return self._encaminhar_atendente(sessao, nome_limpo.title())

    # --- Prioridade 3: status real, equipe, localizacao e interativos ---
    def atualizar_status_pedido(self, id_pedido: str, novo_status: str) -> bool:
        """Atualiza o status, persiste e avisa o cliente (texto ou template)."""
        if novo_status not in STATUS_PEDIDO:
            return False
        if not id_pedido.startswith("#"):
            id_pedido = f"#{id_pedido}"
        atualizado = self.db.atualizar_status_pedido(id_pedido, novo_status)
        for usuario_id, sessao in self.sessoes.items():
            ult = sessao.ultimo_pedido_finalizado
            if ult and ult.id_pedido == id_pedido:
                ult.status = novo_status
                atualizado = True
                if usuario_id.startswith("whatsapp:"):
                    wa_id = usuario_id.split(":", 1)[1]
                    rotulo = STATUS_PEDIDO[novo_status]
                    if self.whatsapp.dentro_janela_24h(wa_id):
                        self.whatsapp.enviar_mensagem_texto(
                            wa_id, f"📦 *Pedido {id_pedido}:* {rotulo}"
                        )
                    else:
                        self.whatsapp.enviar_template(
                            wa_id, "status_pedido", "pt_BR", [id_pedido, rotulo]
                        )
        return atualizado

    def _comando_equipe(self, msg_raw: str, msg: str) -> Optional[str]:
        """Comandos de quem e da equipe: status do pedido e relay de atendimento."""
        match_status = re.fullmatch(
            r"(?:admin\s+)?status\s+#?(\d+)\s+([a-z_]+)", msg
        )
        if match_status:
            novo = _ALIASES_STATUS.get(match_status.group(2))
            if not novo:
                return ("Status válido: aguardando, recebido, preparo, saiu, "
                        "entregue ou cancelado. Ex: *admin status #1001 preparo*")
            id_pedido = f"#{match_status.group(1)}"
            if self.atualizar_status_pedido(id_pedido, novo):
                return f"✅ Pedido {id_pedido} atualizado: {STATUS_PEDIDO[novo]}"
            return f"❌ Pedido {id_pedido} não encontrado."

        match_encerrar = re.fullmatch(r"encerrar\s+@?(\d{10,15})", msg)
        if match_encerrar:
            wa_cliente = match_encerrar.group(1)
            sessao = self.sessoes.get(f"whatsapp:{wa_cliente}")
            if sessao and sessao.atendimento_humano_ativo:
                sessao.atendimento_humano_ativo = False
                sessao.atendente_numero = None
                self.whatsapp.enviar_mensagem_texto(
                    wa_cliente,
                    "🎧 Atendimento encerrado. Digite *menu* para continuar com o robô! 🍔",
                )
                return f"✅ Atendimento com {wa_cliente} encerrado."
            return "Nenhum atendimento ativo para esse número."

        match_relay = re.match(r"@?(\d{10,15})\s+(.+)$", msg_raw.strip(), flags=re.S)
        if match_relay:
            wa_cliente, texto = match_relay.group(1), match_relay.group(2).strip()
            sessao = self.sessoes.get(f"whatsapp:{wa_cliente}")
            if sessao and sessao.atendimento_humano_ativo:
                nome = sessao.atendente_escolhido or "Atendente"
                self.whatsapp.enviar_mensagem_texto(wa_cliente, f"🎧 *{nome}:* {texto}")
                return f"✅ Mensagem enviada para {wa_cliente}."
            return "Nenhum atendimento ativo para esse número (formato: *@numero mensagem*)."

        return None

    def registrar_localizacao(
        self,
        usuario_id: str,
        latitude: Any,
        longitude: Any,
        nome: str = "",
        endereco: str = "",
        telefone_whatsapp: Optional[str] = None,
    ) -> str:
        """Guarda a localizacao enviada pelo cliente e pede o bairro p/ o frete."""
        sessao = self._obter_sessao(usuario_id)
        if telefone_whatsapp:
            sessao.telefone_whatsapp = telefone_whatsapp
        sessao.localizacao = {
            "latitude": latitude, "longitude": longitude,
            "nome": nome, "endereco": endereco,
        }
        detalhe = f" ({endereco})" if endereco else ""
        if sessao.carrinho:
            sessao.estado = EstadoConversa.AGUARDANDO_BAIRRO_FECHAMENTO
            return (
                f"📍 Localização recebida{detalhe}!\n"
                "Para calcular o frete e fechar o pedido, confirme seu *bairro* "
                "em Itabuna-BA (ex: Jorge Amado, Centro, São Caetano):"
            )
        sessao.estado = EstadoConversa.AGUARDANDO_BAIRRO_CONSULTA
        self._salvar_sessao(usuario_id)
        return (
            f"📍 Localização recebida{detalhe}!\n"
            "Qual é o seu *bairro* em Itabuna-BA para eu calcular o frete? "
            "(ex: Jorge Amado, Centro, São Caetano)"
        )

    def interativo_para_sessao(
        self, sessao: SessaoCliente, texto_recebido: str = ""
    ) -> Optional[dict[str, Any]]:
        """Botoes/lista do WhatsApp conforme o estado atual da conversa."""
        estado = sessao.estado
        if estado == EstadoConversa.AGUARDANDO_ESCOLHA_PIZZA:
            return {"tipo": "botoes", "texto": "Qual pizza você quer?",
                    "botoes": [("1", "Pré-assada R$30"), ("2", "Assada R$49,90")]}
        if estado == EstadoConversa.AGUARDANDO_ESCOLHA_AGUA:
            return {"tipo": "botoes", "texto": "Qual água você prefere?",
                    "botoes": [("1", "Sem gás R$3"), ("2", "Com gás R$4")]}
        if estado == EstadoConversa.AGUARDANDO_ACAO_POS_CADASTRO:
            return {"tipo": "botoes", "texto": "O que deseja fazer?",
                    "botoes": [("1", "Novo pedido"), ("2", "Adicionar"),
                               ("3", "Pedir de novo")]}
        if estado == EstadoConversa.AGUARDANDO_CONFIRMACAO_REMOCAO_CADASTRO:
            return {"tipo": "botoes", "texto": "Confirma a remoção do cadastro?",
                    "botoes": [("sim", "Sim, remover"), ("nao", "Não")]}
        if estado == EstadoConversa.AGUARDANDO_FORMA_PAGAMENTO:
            return {"tipo": "lista", "texto": "Escolha a forma de pagamento:",
                    "rotulo": "Formas de pagamento",
                    "linhas": [
                        ("1", "Pix", "À vista, QR Code na hora"),
                        ("2", "Cartão de Débito", "À vista"),
                        ("3", "Cartão de Crédito", "Até 3x sem juros"),
                        ("4", "Ticket Alimentação", "À vista"),
                        ("5", "VR Alimentação", "À vista"),
                        ("6", "Alelo", "À vista"),
                    ]}
        if estado == EstadoConversa.MENU and normalizar_texto(texto_recebido) in (
            "menu", "oi", "ola", "inicio", "cardapio", "voltar",
        ):
            return {"tipo": "botoes", "texto": "Como posso ajudar?",
                    "botoes": [("1", "🍔 Comidas"), ("2", "🥤 Bebidas"),
                               ("3", "🎧 Atendente")]}
        return None

    # --- Roteador Principal ---
    def processar_mensagem(
        self,
        usuario_id: str,
        mensagem_original: str,
        telefone_whatsapp: Optional[str] = None,
    ) -> str:
        """Ponto de entrada único; persiste a sessao ao final de cada mensagem."""
        try:
            return self._processar_mensagem_interno(
                usuario_id, mensagem_original, telefone_whatsapp
            )
        finally:
            self._salvar_sessao(usuario_id)

    def _processar_mensagem_interno(
        self,
        usuario_id: str,
        mensagem_original: str,
        telefone_whatsapp: Optional[str] = None,
    ) -> str:
        sessao = self._obter_sessao(usuario_id)
        if telefone_whatsapp:
            sessao.telefone_whatsapp = telefone_whatsapp
        msg_raw = mensagem_original.strip()
        msg = normalizar_texto(msg_raw)

        # Comandos da equipe (admin/atendentes) pelo WhatsApp
        if telefone_whatsapp and re.sub(r"\D", "", telefone_whatsapp) in numeros_equipe():
            resposta_equipe = self._comando_equipe(msg_raw, msg)
            if resposta_equipe is not None:
                return resposta_equipe

        # Atendimento humano ativo: encaminha as mensagens do cliente
        if sessao.atendimento_humano_ativo and sessao.atendente_numero:
            if msg in ("voltar ao bot", "voltar", "menu", "cancelar"):
                sessao.atendimento_humano_ativo = False
                numero_atendente = sessao.atendente_numero
                sessao.atendente_numero = None
                self.whatsapp.enviar_mensagem_texto(
                    numero_atendente,
                    f"🎧 Cliente {sessao.telefone_whatsapp} voltou para o robô "
                    f"({sessao.protocolo_atendimento}).",
                )
                sessao.estado = EstadoConversa.MENU
                return self.texto_menu_completo(sessao)
            nome = sessao.nome_cliente_atendimento or "Cliente"
            self.whatsapp.enviar_mensagem_texto(
                sessao.atendente_numero,
                f"💬 *{nome}* ({sessao.telefone_whatsapp}): {msg_raw}",
            )
            return ""

        # 1. Interceptadores Globais
        if msg in ("sair", "tchau", "exit"):
            saudacao, _, _ = pegar_saudacao()
            nome_despedida = f", *{sessao.cadastro.apelido}*" if sessao.cadastro else ""
            return f"{saudacao} Até logo{nome_despedida}! 🙏🍔"

        if msg in ("cancelar", "voltar", "menu"):
            sessao.estado = EstadoConversa.MENU
            sessao.fila_pendencias.clear()
            sessao.itens_pendentes_18.clear()
            return self.texto_menu_completo(sessao)

        # 2. Despacho por Estado Ativo (State Machine)
        estado = sessao.estado
        if estado == EstadoConversa.AGUARDANDO_DADOS_CADASTRO:
            return self._tratar_estado_dados_cadastro(sessao, msg_raw, telefone_whatsapp)
        if estado == EstadoConversa.AGUARDANDO_NUMERO_ANOTACAO_ENDERECO:
            return self._tratar_estado_numero_anotacao_endereco(sessao, msg_raw)
        if estado == EstadoConversa.AGUARDANDO_ACAO_POS_CADASTRO:
            return self._tratar_estado_acao_pos_cadastro(sessao, msg_raw, msg)
        if estado == EstadoConversa.AGUARDANDO_EDICAO_CADASTRO:
            return self._tratar_estado_edicao_cadastro(sessao, msg_raw)
        if estado == EstadoConversa.AGUARDANDO_CONFIRMACAO_REMOCAO_CADASTRO:
            return self._tratar_estado_confirmacao_remocao_cadastro(sessao, msg)
        if estado == EstadoConversa.AGUARDANDO_ESCOLHA_PIZZA:
            return self._tratar_estado_escolha_pizza(sessao, msg)
        if estado == EstadoConversa.AGUARDANDO_ESCOLHA_AGUA:
            return self._tratar_estado_escolha_agua(sessao, msg)
        if estado == EstadoConversa.AGUARDANDO_CPF_18:
            return self._tratar_estado_cpf_18(sessao, msg_raw, telefone_whatsapp)
        if estado == EstadoConversa.AGUARDANDO_ANO_NASCIMENTO:
            return self._tratar_estado_ano_nascimento(sessao, msg)
        if estado == EstadoConversa.AGUARDANDO_BAIRRO_CONSULTA:
            return self._tratar_estado_bairro_consulta(sessao, msg_raw)
        if estado == EstadoConversa.AGUARDANDO_BAIRRO_FECHAMENTO:
            return self._tratar_estado_bairro_fechamento(sessao, msg_raw)
        if estado == EstadoConversa.AGUARDANDO_CPF_FECHAMENTO:
            return self._tratar_estado_cpf_fechamento(sessao, msg_raw, telefone_whatsapp)
        if estado == EstadoConversa.AGUARDANDO_FORMA_PAGAMENTO:
            return self._tratar_estado_forma_pagamento(usuario_id, sessao, msg)
        if estado == EstadoConversa.AGUARDANDO_PARCELAS_CREDITO:
            return self._tratar_estado_parcelas_credito(usuario_id, sessao, msg)
        if estado == EstadoConversa.AGUARDANDO_ATENDENTE:
            return self._tratar_estado_atendente(sessao, msg)
        if estado == EstadoConversa.AGUARDANDO_NOME_CLIENTE:
            return self._tratar_estado_nome_cliente(sessao, msg_raw)

        # 3. Roteamento de Comandos no Estado MENU
        return self._processar_comando_menu(sessao, msg_raw, msg)

    def _processar_comando_menu(
        self,
        sessao: SessaoCliente,
        msg_raw: str,
        msg: str,
    ) -> str:
        msg_sem_colchetes = re.sub(r"[\[\]]", "", msg).strip()

        # Atalhos do Cadastro Simples e Compra Anterior
        if msg_sem_colchetes in ("0", "cadastro", "cadastrar", "criar cadastro", "meu cadastro", "entrar", "login"):
            return self._iniciar_fluxo_cadastro(sessao)

        if msg in ("editar cadastro", "alterar cadastro"):
            return self._iniciar_edicao_cadastro(sessao)

        if msg in ("remover cadastro", "excluir cadastro", "apagar cadastro"):
            return self._iniciar_remocao_cadastro(sessao)

        if msg in ("pedir de novo", "repetir pedido", "compra anterior", "ultimo pedido"):
            if not sessao.cadastro:
                return "🪪 Informe seu CPF primeiro! Digite *0* ou *cadastro* para entrar."
            ultimo = self.db.buscar_ultimo_pedido_por_cpf(sessao.cadastro.cpf)
            if not ultimo or not ultimo.itens:
                return "📦 Você ainda não possui compras anteriores salvas neste CPF."
            sessao.ultimo_pedido_finalizado = ultimo
            return self._montar_tela_pos_cadastro(
                sessao,
                f"📦 Histórico carregado para *{sessao.cadastro.apelido}*:",
                ultimo,
            )

        if msg in ("oi", "ola", "bom dia", "boa tarde", "boa noite", "cardapio", "inicio"):
            return self.texto_boas_vindas_inicial(sessao)

        if msg_sem_colchetes == "1":
            comidas_txt = self._formatar_lista_categoria("comida")
            return (
                f"🍕 *COMIDAS DISPONÍVEIS:*\n{comidas_txt}\n\n"
                "👉 Digite seu pedido (ex: _1 pizza assada - sem cebola e 1 acai_):"
            )

        if msg_sem_colchetes == "2":
            bebidas_txt = self._formatar_lista_categoria("bebida")
            return (
                f"🥤 *BEBIDAS DISPONÍVEIS:*\n{bebidas_txt}\n\n"
                "👉 Digite seu pedido (ex: _2 refrigerantes e 1 agua com gas_):"
            )

        if msg_sem_colchetes in ("3", "atendente", "humano"):
            sessao.estado = EstadoConversa.AGUARDANDO_ATENDENTE
            return "👤 Temos *Marcos*, *Priscila* ou *Camila* disponíveis. Com quem você prefere falar?"

        if msg in (
            "pagamento",
            "pagamentos",
            "formas de pagamento",
            "forma de pagamento",
            "pix",
            "cartao",
            "debito",
            "credito",
            "ticket",
            "vr",
            "alelo",
        ):
            if sessao.carrinho and sessao.bairro and sessao.cpf:
                return self._iniciar_escolha_pagamento(sessao)
            return (
                f"{self._texto_formas_pagamento_caixinhas()}\n\n"
                "💡 Quando quiser concluir seu pedido, digite *fechar*!"
            )

        if msg in ("frete", "valor do frete", "quanto e o frete", "entrega"):
            sessao.estado = EstadoConversa.AGUARDANDO_BAIRRO_CONSULTA
            return "🛵 Qual é o seu bairro em Itabuna-BA? _(Jorge Amado: GRÁTIS | Demais bairros: R$ 12,00)_"

        if msg in ("carrinho", "pedido", "meu pedido", "resumo", "numero do pedido"):
            return self._resumo_carrinho(sessao)

        if msg in (
            "status",
            "estatus",
            "status pedido",
            "status entrega",
            "status atendimento",
            "acompanhar",
            "rastrear",
        ):
            return self._consultar_status_geral(sessao)

        if msg in ("adicionar", "mais", "mais produtos", "adicionar produtos"):
            return "🛒 Pode mandar o nome e a quantidade dos produtos que deseja adicionar!"

        if msg in ("limpar", "zerar", "esvaziar"):
            sessao.limpar_carrinho()
            if not sessao.cadastro:
                sessao.bairro = None
                sessao.frete_base = 0.0
            return "🗑️ Carrinho zerado! Digite *menu* para começar um novo pedido."

        if re.match(r"^(diminuir|remover|retirar|tirar|excluir)\b", msg):
            return self._processar_remocao_ou_diminuicao(sessao, msg_raw)

        if re.match(r"^obs(?:ervacao|ervação)?\b", msg):
            return self._processar_observacao_posterior(sessao, msg_raw)

        if msg in ("sim", "fechar", "finalizar", "concluir", "confirmar"):
            if not sessao.carrinho:
                return "Seu carrinho ainda está vazio! Escolha um item do *menu* antes de confirmar."
            if not sessao.bairro:
                sessao.estado = EstadoConversa.AGUARDANDO_BAIRRO_FECHAMENTO
                return "📍 Para calcular o total final e despachar a entrega, qual é o seu *bairro* em Itabuna-BA?"
            if not sessao.cpf:
                sessao.estado = EstadoConversa.AGUARDANDO_CPF_FECHAMENTO
                return "📄 Para prosseguir com o fechamento, informe seu *CPF (11 números)*:"
            return self._iniciar_escolha_pagamento(sessao)

        itens_detectados = extrair_itens_com_obs(msg_raw)
        if itens_detectados:
            avisos_limite: list[str] = []
            algum_item_aceito = False

            for item in itens_detectados:
                if item.chave in ("pizza_indefinida", "agua_indefinida"):
                    sessao.fila_pendencias.append(item)
                    algum_item_aceito = True
                elif CARDAPIO[item.chave].alcoolico:
                    saldo_disponivel = self._consultar_saldo_alcool_disponivel(sessao)
                    if item.qtd > saldo_disponivel:
                        produto_nome = CARDAPIO[item.chave].nome
                        avisos_limite.append(
                            f"🚫 *Limite de bebida alcoólica ({item.qtd}x {produto_nome}):* "
                            f"máx. *{LIMITE_BEBIDA_ALCOOLICA_POR_CPF} un.* por compra/CPF "
                            f"(saldo: *{saldo_disponivel} un.*)."
                        )
                        continue

                    algum_item_aceito = True
                    if not sessao.maior_18_validado:
                        sessao.itens_pendentes_18.append(item)
                    else:
                        self._adicionar_item_carrinho(sessao, item.chave, item.qtd, item.obs)
                else:
                    self._adicionar_item_carrinho(sessao, item.chave, item.qtd, item.obs)
                    algum_item_aceito = True

            texto_aviso = "\n".join(avisos_limite)
            if not algum_item_aceito:
                if sessao.carrinho:
                    return f"{texto_aviso}\n\n{self._resumo_carrinho(sessao)}"
                return texto_aviso

            return self._proximo_passo_pos_adicao(sessao, prefixo_aviso=texto_aviso)

        for chave, nome in ATENDENTES.items():
            if re.search(rf"\b{chave}\b", msg):
                sessao.atendente_escolhido = nome
                if sessao.cadastro:
                    return self._encaminhar_atendente(sessao, sessao.cadastro.apelido)
                sessao.estado = EstadoConversa.AGUARDANDO_NOME_CLIENTE
                return f"🙏 Perfeito! Vou te encaminhar para *{nome}*. Qual é o seu nome?"

        return (
            "🤔 Não entendi. Digite *0* (Cadastro), *1* (Comidas), *2* (Bebidas), "
            "*3* (Atendente), *carrinho*, *fechar*, *status*, *menu* ou *sair*."
        )


# ==============================================================================
# CAMADA 6: INTERFACES DE EXECUÇÃO (TERMINAL CLI E SERVIDOR WEBHOOK WHATSAPP)
# ==============================================================================
def iniciar_servidor_whatsapp(porta: int = 8000) -> None:
    """Inicia servidor HTTP nativo para receber eventos da WhatsApp Cloud API (/webhook)."""
    bot = MadBot()
    faltantes = [
        nome
        for nome, valor in (
            ("WHATSAPP_TOKEN", bot.whatsapp.token),
            ("WHATSAPP_PHONE_NUMBER_ID", bot.whatsapp.phone_number_id),
            ("WHATSAPP_VERIFY_TOKEN", bot.whatsapp.verify_token),
            ("WHATSAPP_APP_SECRET", bot.whatsapp.app_secret),
        )
        if not valor
    ]
    if faltantes:
        raise RuntimeError(
            "Configuração do WhatsApp incompleta. Defina as variáveis de ambiente: "
            + ", ".join(faltantes)
        )

    # Fila de processamento: o webhook responde 200 na hora e o bot
    # processa em segundo plano (a Meta reenvia eventos se demorar).
    fila_eventos: queue.Queue = queue.Queue(maxsize=1000)

    def _trabalhador() -> None:
        while True:
            payload = fila_eventos.get()
            try:
                bot.whatsapp.processar_webhook_payload(payload, bot)
            except Exception:
                logger.exception("Erro ao processar evento do webhook WhatsApp")
            finally:
                fila_eventos.task_done()

    threading.Thread(target=_trabalhador, daemon=True, name="webhook-worker").start()

    class WebhookHandler(BaseHTTPRequestHandler):
        LIMITE_CORPO_BYTES = 1_000_000

        def _responder(self, codigo: int, corpo: bytes = b"",
                       tipo: str = "application/json; charset=utf-8") -> None:
            self.send_response(codigo)
            self.send_header("Content-Type", tipo)
            self.end_headers()
            if corpo:
                self.wfile.write(corpo)

        def _admin_autorizado(self) -> bool:
            token_admin = os.getenv("ADMIN_PANEL_TOKEN", "").strip()
            if not token_admin:
                return False
            enviado = self.headers.get("Authorization", "")
            return hmac.compare_digest(enviado, f"Bearer {token_admin}")

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/admin":
                pagina = (
                    "<!doctype html><meta charset='utf-8'>"
                    "<title>MadeBot — Painel</title>"
                    "<h1>MadeBot — Pedidos recentes</h1>"
                    "<p>Informe o token do painel para carregar os pedidos.</p>"
                    "<input id='t' type='password' placeholder='ADMIN_PANEL_TOKEN'>"
                    "<button onclick='carregar()'>Carregar</button>"
                    "<pre id='r'></pre>"
                    "<script>async function carregar(){"
                    "const resp=await fetch('/admin/pedidos',{headers:"
                    "{Authorization:'Bearer '+document.getElementById('t').value}});"
                    "document.getElementById('r').textContent="
                    "JSON.stringify(await resp.json(),null,2);}</script>"
                )
                self._responder(200, pagina.encode("utf-8"),
                                "text/html; charset=utf-8")
                return
            if parsed.path == "/admin/pedidos":
                if not self._admin_autorizado():
                    self._responder(401, json.dumps(
                        {"erro": "nao autorizado"}).encode("utf-8"))
                    return
                pedidos = bot.db.listar_pedidos_recentes(50)
                self._responder(200, json.dumps(
                    {"pedidos": pedidos}, ensure_ascii=False).encode("utf-8"))
                return
            if parsed.path == "/health":
                self._responder(200, json.dumps({"status": "ok"}).encode("utf-8"))
                return
            if parsed.path != "/webhook":
                self._responder(404)
                return

            params = urllib.parse.parse_qs(parsed.query)
            mode = params.get("hub.mode", [""])[0]
            token = params.get("hub.verify_token", [""])[0]
            challenge = params.get("hub.challenge", [""])[0]

            if mode == "subscribe" and hmac.compare_digest(token, bot.whatsapp.verify_token):
                self._responder(200, challenge.encode("utf-8"),
                                "text/plain; charset=utf-8")
            else:
                self._responder(403)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/admin/pedidos/status":
                if not self._admin_autorizado():
                    self._responder(401, json.dumps(
                        {"erro": "nao autorizado"}).encode("utf-8"))
                    return
                try:
                    tamanho = int(self.headers.get("Content-Length", ""))
                    dados = json.loads(self.rfile.read(tamanho).decode("utf-8"))
                    id_pedido = str(dados["id_pedido"])
                    novo_status = _ALIASES_STATUS.get(
                        normalizar_texto(str(dados["status"])),
                        str(dados["status"]),
                    )
                except Exception:
                    self._responder(400, json.dumps(
                        {"erro": "json invalido"}).encode("utf-8"))
                    return
                ok = bot.atualizar_status_pedido(id_pedido, novo_status)
                self._responder(200 if ok else 404, json.dumps(
                    {"ok": ok, "id_pedido": id_pedido, "status": novo_status}
                ).encode("utf-8"))
                return
            if parsed.path != "/webhook":
                self._responder(404)
                return

            try:
                content_len = int(self.headers.get("Content-Length", ""))
            except ValueError:
                self._responder(400)
                return
            if content_len < 0 or content_len > self.LIMITE_CORPO_BYTES:
                self._responder(413)
                return

            body_bytes = self.rfile.read(content_len)
            assinatura = self.headers.get("X-Hub-Signature-256", "")
            if not bot.whatsapp.validar_assinatura(body_bytes, assinatura):
                logger.warning("Webhook rejeitado: assinatura inválida")
                self._responder(403)
                return

            try:
                payload = json.loads(body_bytes.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._responder(400)
                return

            try:
                fila_eventos.put_nowait(payload)
            except queue.Full:
                logger.error("Fila do webhook cheia; evento descartado")
                self._responder(503)
                return
            self._responder(200, json.dumps({"status": "ok"}).encode("utf-8"))

        def log_message(self, format: str, *args: Any) -> None:
            return

    servidor = ThreadingHTTPServer(("0.0.0.0", porta), WebhookHandler)
    status_db = "PostgreSQL Nuvem conectado" if bot.db.conectado_nuvem else "Fallback local (defina DATABASE_URL)"
    status_wa = "Configurada (assinatura do webhook ativa)"
    print(f"🚀 MadBot Webhook WhatsApp ativo na porta {porta} (/webhook)")
    print(f"☁️ Banco de Dados: {status_db}")
    print(f"📲 WhatsApp Cloud API: {status_wa}")
    servidor.serve_forever()


def iniciar_terminal() -> None:
    """Inicializa o cliente interativo via linha de comando com tela inicial enxuta."""
    bot = MadBot()
    sessao_inicial = bot._obter_sessao("cliente_terminal")
    print(f"🤖 MadBot:\n{bot.texto_boas_vindas_inicial(sessao_inicial)}\n")

    try:
        while True:
            entrada = input("Você: ").strip()
            if not entrada:
                continue

            resposta = bot.processar_mensagem("cliente_terminal", entrada)
            print(f"\n🤖 MadBot:\n{resposta}\n")

            if normalizar_texto(entrada) in ("sair", "tchau", "exit"):
                break
    except (KeyboardInterrupt, EOFError):
        print("\n\n🤖 MadBot: Atendimento encerrado. Até a próxima! 👋")


if __name__ == "__main__":
    if "--whatsapp" in sys.argv:
        porta_env = int(os.getenv("PORT", "8000"))
        iniciar_servidor_whatsapp(porta_env)
    else:
        iniciar_terminal()