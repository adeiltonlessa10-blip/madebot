# ==============================================================================
# PROJETO: MadeBot - Motor Conversacional de Delivery e Atendimento (Itabuna/BA)
# NÍVEL: Pleno (Arquitetura em Camadas, PostgreSQL Cloud, WhatsApp API & Clean Code)
# ==============================================================================

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import logging
import os
import re
import sys
from typing import Any, Optional
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

# Configuração de log estruturado para observabilidade em produção
logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("MadeBot")


# ==============================================================================
# CAMADA 1: MODELOS DE DOMÍNIO, CATÁLOGO E REGRAS DE NEGÓCIO
# ==============================================================================
class EstadoConversa(str, Enum):
    """Define todos os estados possíveis da máquina de estados do MadeBot."""
    MENU = "MENU"
    AGUARDANDO_DADOS_CADASTRO = "AGUARDANDO_DADOS_CADASTRO"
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
    telefone_whatsapp: Optional[str] = None
    criado_em: Optional[str] = None
    atualizado_em: Optional[str] = None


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
    itens: list[ItemCarrinho] = field(default_factory=list)
    criado_em: Optional[str] = None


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
    frete_base: float = 0.0
    cpf: Optional[str] = None
    maior_18_validado: bool = False
    forma_pagamento: Optional[str] = None
    parcelas: int = 1
    atendente_escolhido: Optional[str] = None
    protocolo_atendimento: Optional[str] = None
    posicao_fila: Optional[int] = None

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
FRETE_PADRAO_OUTROS_BAIRROS: float = 12.00

LIMITE_BEBIDA_ALCOOLICA_POR_CPF: int = 2
LIMITE_CREDITO_2X: float = 80.00
LIMITE_CREDITO_3X: float = 140.00
CHAVE_PIX_LANCHONETE: str = "pix@lanchonetemadebot.com.br"

FRETES_ITABUNA: dict[str, tuple[str, float]] = {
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

ATENDENTES: dict[str, str] = {
    "marcos": "Marcos",
    "priscila": "Priscila",
    "camila": "Camila",
}

NOME_ENTREGADOR: str = "Entregador C. Rápida"
PLACAS_FICTICIAS: dict[str, list[str]] = {
    "Moto": ["RPK-4B29", "PLX-8J14", "MDE-9A41"],
    "Carro": ["QTS-7E52", "BRA-3C88", "JTB-5D10"],
}


# ==============================================================================
# CAMADA 2: UTILITÁRIOS DE TEXTO, VALIDAÇÃO, CADASTRO E PARSER DE PEDIDOS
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
) -> tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    """
    Extrai [apelido, cpf_limpo, data_nascimento, mensagem_erro] de uma única linha.
    Exemplo aceito: 'João Silva 123.456.789-01 15/05/1995' ou '15/05/1995 12345678901 Maria'.
    """
    bruto = texto.strip()

    # 1. Extrai data de nascimento (DD/MM/AAAA, DD-MM-AAAA ou DD.MM.AAAA)
    match_data = re.search(r"\b(\d{2}[/\-.]\d{2}[/\-.]\d{4})\b", bruto)
    if not match_data:
        return (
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
            "❌ Data de nascimento inválida! Informe uma data real no formato `DD/MM/AAAA`.",
        )

    sem_data = bruto[: match_data.start()] + " " + bruto[match_data.end() :]

    # 2. Extrai CPF (com ou sem máscara)
    match_cpf = re.search(r"\b(\d{3}\.?\d{3}\.?\d{3}-?\d{2})\b", sem_data)
    if not match_cpf:
        return (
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
            "❌ O CPF informado é inválido! Verifique os 11 dígitos e tente novamente.",
        )

    sem_cpf = sem_data[: match_cpf.start()] + " " + sem_data[match_cpf.end() :]

    # 3. O texto restante é como a pessoa quer ser chamada
    apelido = re.sub(r"[,;|/\-]+", " ", sem_cpf)
    apelido = re.sub(r"\s+", " ", apelido).strip()

    if len(apelido) < 2 or not re.search(r"[A-Za-zÀ-ÖØ-öø-ÿ]", apelido):
        return (
            None,
            None,
            None,
            "❌ Informe também *como deseja ser chamado(a)* na mesma linha (mínimo 2 letras).",
        )

    return apelido.title(), cpf_limpo, data_fmt, None


def calcular_max_parcelas_credito(valor_total: float) -> int:
    """Define o limite máximo de parcelas sem juros no Cartão de Crédito."""
    if valor_total >= LIMITE_CREDITO_3X:
        return 3
    if valor_total > LIMITE_CREDITO_2X:
        return 2
    return 1


def gerar_bloco_qrcode_pix(id_pedido: str, valor_total: float) -> str:
    """Gera representação visual de QR Code Pix e payload Copia e Cola EMVCo."""
    txid = re.sub(r"[^A-Za-z0-9]", "", id_pedido) or "PEDIDO"
    valor_fmt = f"{valor_total:.2f}"
    nome_loja = "LANCHONETE MADEBOT"
    cidade_loja = "ITABUNA"

    campo_gui = "0014BR.GOV.BCB.PIX"
    campo_chave = f"01{len(CHAVE_PIX_LANCHONETE):02d}{CHAVE_PIX_LANCHONETE}"
    merchant_account = f"{campo_gui}{campo_chave}"
    campo_txid = f"05{len(txid):02d}{txid}"

    codigo_copia_cola = (
        f"000201"
        f"26{len(merchant_account):02d}{merchant_account}"
        f"52040000"
        f"5303986"
        f"54{len(valor_fmt):02d}{valor_fmt}"
        f"5802BR"
        f"59{len(nome_loja):02d}{nome_loja}"
        f"60{len(cidade_loja):02d}{cidade_loja}"
        f"62{len(campo_txid):02d}{campo_txid}"
        f"6304A1B2"
    )

    qr_ascii = (
        "  ██████████████  ██  ██████████████\n"
        "  ██          ██      ██          ██\n"
        "  ██  ██████  ██  ██  ██  ██████  ██\n"
        "  ██  ██████  ██      ██  ██████  ██\n"
        "  ██          ██  ██  ██          ██\n"
        "  ██████████████  ██  ██████████████\n"
        "                  ██                \n"
        "  ████  ██████  ████  ██████  ██████\n"
        "  ██  ██    ██████  ██    ██  ██    \n"
        "  ██████████████  ██  ████  ████████\n"
        "  ██          ██      ██  ██      ██\n"
        "  ██  ██████  ██  ██████  ██████  ██\n"
        "  ██          ██  ██      ██  ██  ██\n"
        "  ██████████████  ██████  ██  ██████"
    )
    return (
        "📲 *PAGAMENTO VIA PIX — QR CODE GERADO:*\n"
        f"{qr_ascii}\n"
        f"• *Chave Pix (E-mail):* `{CHAVE_PIX_LANCHONETE}`\n"
        f"• *Valor exato:* R$ {valor_total:.2f}\n"
        f"• *Pix Copia e Cola:*\n`{codigo_copia_cola}`\n"
    )


def pegar_saudacao() -> tuple[str, str, str]:
    """Retorna saudação adaptada ao horário local."""
    hora_atual = datetime.now().hour
    if 5 <= hora_atual < 12:
        return (
            "Bom dia, meu povo! Que seja uma manhã muito produtiva e agradável. ☀️☕",
            "manhã",
            "☀️",
        )
    if 12 <= hora_atual < 18:
        return (
            "Boa tarde, meu povo! Desejo a todos uma excelente e proveitosa tarde. 🌤️",
            "tarde",
            "🌤️",
        )
    return (
        "Boa noite, meu povo! Que seja uma noite tranquila e acolhedora. 🌙✨",
        "noite",
        "🌙",
    )


def pegar_tempo_itabuna() -> str:
    """Consulta a condição climática atual de Itabuna-BA com fallback resiliente."""
    url = "https://wttr.in/Itabuna?format=j1"
    req = urllib.request.Request(url, headers={"User-Agent": "MadeBot/3.0"})
    try:
        with urllib.request.urlopen(req, timeout=4) as resposta:
            dados = json.loads(resposta.read().decode("utf-8"))
            condicao_atual = dados["current_condition"][0]
            temp = condicao_atual["temp_C"]
            desc = condicao_atual["weatherDesc"][0]["value"]
            return f"{temp}°C ({desc})"
    except (urllib.error.URLError, json.JSONDecodeError, KeyError, TimeoutError) as erro:
        logger.warning("Falha ao consultar clima externo: %s", erro)
        return "clima agradável típico de Itabuna"


def calcular_frete(bairro_digitado: str) -> tuple[float, str]:
    """Busca a taxa de entrega para o bairro informado."""
    bairro_norm = normalizar_texto(bairro_digitado)
    for chave, (nome_oficial, valor) in FRETES_ITABUNA.items():
        if chave in bairro_norm:
            return valor, nome_oficial
    return FRETE_PADRAO_OUTROS_BAIRROS, bairro_digitado.strip().title()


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
class RepositorioPostgres:
    """
    Repositório transacional para PostgreSQL em Nuvem (Neon, Supabase, AWS RDS, Cloud SQL).
    Usa 'DATABASE_URL' (ex: postgresql://user:pass@host:5432/dbname?sslmode=require).
    Caso 'DATABASE_URL' não esteja definida ou o driver não esteja instalado no ambiente
    local, opera automaticamente com armazenamento espelho em memória sem interromper o bot.
    """

    def __init__(self, database_url: Optional[str] = None) -> None:
        self.database_url = database_url or os.getenv("DATABASE_URL", "").strip()
        self._driver_nome: Optional[str] = None
        self._driver_mod: Any = None
        self.conectado_nuvem: bool = False

        # Armazenamento espelho em memória (fallback local quando sem DATABASE_URL)
        self._mem_clientes: dict[str, ClienteCadastro] = {}
        self._mem_pedidos: list[dict[str, Any]] = []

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
            raise RuntimeError("Driver PostgreSQL ou DATABASE_URL indisponível.")
        if self._driver_nome == "psycopg":
            return self._driver_mod.connect(self.database_url, sslmode="require")
        return self._driver_mod.connect(self.database_url, sslmode="require")

    def _inicializar_schema(self) -> None:
        """Cria automaticamente as tabelas 'clientes' e 'pedidos' no PostgreSQL Cloud."""
        ddl_clientes = """
        CREATE TABLE IF NOT EXISTS clientes (
            cpf VARCHAR(11) PRIMARY KEY,
            apelido VARCHAR(100) NOT NULL,
            data_nascimento VARCHAR(10) NOT NULL,
            telefone_whatsapp VARCHAR(30),
            criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            atualizado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """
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
            frete NUMERIC(10, 2) NOT NULL,
            total NUMERIC(10, 2) NOT NULL,
            forma_pagamento VARCHAR(50) NOT NULL,
            parcelas INT NOT NULL DEFAULT 1,
            entregador VARCHAR(80) NOT NULL,
            veiculo VARCHAR(30) NOT NULL,
            placa VARCHAR(20) NOT NULL,
            criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """
        ddl_idx = "CREATE INDEX IF NOT EXISTS idx_pedidos_cpf_criado ON pedidos (cpf, id DESC);"

        conn = self._conectar()
        try:
            with conn.cursor() as cur:
                cur.execute(ddl_clientes)
                cur.execute(ddl_pedidos)
                cur.execute(ddl_idx)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # --- Operações CRUD de Clientes (CPF como Chave Primária) ---
    def buscar_cliente_por_cpf(self, cpf: str) -> Optional[ClienteCadastro]:
        cpf_limpo = re.sub(r"\D", "", cpf)
        if not self.conectado_nuvem:
            return self._mem_clientes.get(cpf_limpo)

        sql = """
        SELECT cpf, apelido, data_nascimento, telefone_whatsapp,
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
                    telefone_whatsapp=row[3],
                    criado_em=row[4],
                    atualizado_em=row[5],
                )
        finally:
            conn.close()

    def salvar_ou_atualizar_cliente(
        self,
        cpf: str,
        apelido: str,
        data_nascimento: str,
        telefone_whatsapp: Optional[str] = None,
    ) -> ClienteCadastro:
        cpf_limpo = re.sub(r"\D", "", cpf)
        agora_fmt = datetime.now().strftime("%d/%m/%Y %H:%M")

        if not self.conectado_nuvem:
            existente = self._mem_clientes.get(cpf_limpo)
            cliente = ClienteCadastro(
                cpf=cpf_limpo,
                apelido=apelido,
                data_nascimento=data_nascimento,
                telefone_whatsapp=telefone_whatsapp or (existente.telefone_whatsapp if existente else None),
                criado_em=existente.criado_em if existente else agora_fmt,
                atualizado_em=agora_fmt,
            )
            self._mem_clientes[cpf_limpo] = cliente
            return cliente

        sql = """
        INSERT INTO clientes (cpf, apelido, data_nascimento, telefone_whatsapp, criado_em, atualizado_em)
        VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        ON CONFLICT (cpf) DO UPDATE SET
            apelido = EXCLUDED.apelido,
            data_nascimento = EXCLUDED.data_nascimento,
            telefone_whatsapp = COALESCE(EXCLUDED.telefone_whatsapp, clientes.telefone_whatsapp),
            atualizado_em = CURRENT_TIMESTAMP
        RETURNING cpf, apelido, data_nascimento, telefone_whatsapp,
                  TO_CHAR(criado_em, 'DD/MM/YYYY HH24:MI'),
                  TO_CHAR(atualizado_em, 'DD/MM/YYYY HH24:MI');
        """
        conn = self._conectar()
        try:
            with conn.cursor() as cur:
                cur.execute(sql, (cpf_limpo, apelido, data_nascimento, telefone_whatsapp))
                row = cur.fetchone()
            conn.commit()
            return ClienteCadastro(
                cpf=row[0],
                apelido=row[1],
                data_nascimento=row[2],
                telefone_whatsapp=row[3],
                criado_em=row[4],
                atualizado_em=row[5],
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
            bairro, frete, total, forma_pagamento, parcelas,
            entregador, veiculo, placa, criado_em
        )
        VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP);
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
                        pedido["frete"],
                        pedido["total"],
                        pedido["forma_pagamento"],
                        pedido["parcelas"],
                        pedido["entregador"],
                        pedido["veiculo"],
                        pedido["placa"],
                    ),
                )
            conn.commit()
            return True
        except Exception as erro:
            conn.rollback()
            logger.exception("Erro ao salvar pedido no PostgreSQL Cloud: %s", erro)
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
                        itens=itens_obj,
                        criado_em=reg.get("criado_em"),
                    )
            return None

        sql = """
        SELECT id_pedido, total, bairro, desconto, forma_pagamento, parcelas,
               entregador, veiculo, placa, itens_json,
               TO_CHAR(criado_em, 'DD/MM/YYYY HH24:MI')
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
                itens_raw = row[9] if isinstance(row[9], list) else json.loads(row[9])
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
                    itens=itens_obj,
                    criado_em=row[10],
                )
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
      - WHATSAPP_TOKEN: Token de acesso permanente/temporário da Meta
      - WHATSAPP_PHONE_NUMBER_ID: ID do número remetente no painel Meta Developers
      - WHATSAPP_VERIFY_TOKEN: Token secreto para validação do Webhook
    """

    def __init__(self) -> None:
        self.token = os.getenv("WHATSAPP_TOKEN", "").strip()
        self.phone_number_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
        self.verify_token = os.getenv("WHATSAPP_VERIFY_TOKEN", "madebot_verify_2026").strip()
        self.api_version = os.getenv("WHATSAPP_API_VERSION", "v21.0").strip()

    @property
    def configurado(self) -> bool:
        return bool(self.token and self.phone_number_id)

    def enviar_mensagem_texto(self, telefone_destino: str, texto: str) -> bool:
        """Envia uma mensagem de texto via WhatsApp Cloud API."""
        if not self.configurado:
            logger.warning("WhatsApp API não configurada (WHATSAPP_TOKEN / WHATSAPP_PHONE_NUMBER_ID ausentes).")
            return False

        destino_limpo = re.sub(r"\D", "", telefone_destino)
        url = f"https://graph.facebook.com/{self.api_version}/{self.phone_number_id}/messages"
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": destino_limpo,
            "type": "text",
            "text": {"preview_url": False, "body": texto},
        }
        dados_bytes = json.dumps(payload).encode("utf-8")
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
            detalhe = erro.read().decode("utf-8", errors="ignore")
            logger.error("Erro HTTP WhatsApp API (%s): %s", erro.code, detalhe)
            return False
        except urllib.error.URLError as erro:
            logger.error("Falha de rede WhatsApp API: %s", erro)
            return False

    def processar_webhook_payload(
        self,
        payload: dict[str, Any],
        bot: "MadeBot",
    ) -> list[dict[str, str]]:
        """
        Processa o JSON recebido do Webhook do WhatsApp, aciona o MadeBot
        usando o número WhatsApp (wa_id) como usuario_id e dispara a resposta.
        """
        respostas_enviadas: list[dict[str, str]] = []

        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})
                for msg in value.get("messages", []):
                    if msg.get("type") != "text":
                        continue
                    wa_id = msg.get("from", "")
                    corpo_texto = msg.get("text", {}).get("body", "")
                    if not wa_id or not corpo_texto:
                        continue

                    resposta_bot = bot.processar_mensagem(
                        usuario_id=f"whatsapp:{wa_id}",
                        mensagem_original=corpo_texto,
                        telefone_whatsapp=wa_id,
                    )
                    enviado = self.enviar_mensagem_texto(wa_id, resposta_bot)
                    respostas_enviadas.append({
                        "para": wa_id,
                        "recebido": corpo_texto,
                        "resposta": resposta_bot,
                        "enviado_api": str(enviado),
                    })

        return respostas_enviadas


# ==============================================================================
# CAMADA 5: MOTOR CONVERSACIONAL MADEBOT (MÁQUINA DE ESTADOS)
# ==============================================================================
class MadeBot:
    """
    Orquestrador de atendimento e vendas com cadastro simples por CPF,
    edição/remoção cadastral, histórico de compra anterior no PostgreSQL
    e suporte nativo à API do WhatsApp.
    """

    def __init__(
        self,
        repositorio: Optional[RepositorioPostgres] = None,
        whatsapp_api: Optional[WhatsAppCloudAPI] = None,
    ) -> None:
        self.db = repositorio or RepositorioPostgres()
        self.whatsapp = whatsapp_api or WhatsAppCloudAPI()
        self.sessoes: dict[str, SessaoCliente] = {}
        self.contador_pedidos: int = 1000
        self.contador_atendimentos: int = 0
        self.contador_despachos: int = 0
        self.filas_atendentes: dict[str, list[dict[str, str]]] = {
            "Marcos": [],
            "Priscila": [],
            "Camila": [],
        }

    # --- Gestão de Sessão e Identificadores ---
    def _obter_sessao(self, usuario_id: str) -> SessaoCliente:
        if usuario_id not in self.sessoes:
            self.sessoes[usuario_id] = SessaoCliente()
        return self.sessoes[usuario_id]

    def _gerar_numero_pedido(self) -> str:
        self.contador_pedidos += 1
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

        subtotal = 0.0
        for item in sessao.carrinho:
            produto = CARDAPIO.get(item.chave)
            if produto:
                subtotal += produto.preco * item.qtd
        subtotal = round(subtotal, 2)

        promo_ativa = subtotal >= VALOR_MINIMO_PROMO
        desconto = round(subtotal * PERCENTUAL_DESCONTO_PROMO, 2) if promo_ativa else 0.0
        frete_cobrado = 0.0 if promo_ativa else sessao.frete_base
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
        """
        Carrega os itens da compra anterior no carrinho atual, respeitando as regras
        de maioridade (+18) e limite de bebidas alcoólicas por CPF.
        """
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
                        f"🚫 *{item_ant.qtd}x {produto.nome}* não foi carregado (restrito a maiores de 18 anos)."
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
            + (
                f" _(somente +18 | máx. {LIMITE_BEBIDA_ALCOOLICA_POR_CPF} un. por compra/CPF)_"
                if produto.alcoolico
                else ""
            )
            for produto in CARDAPIO.values()
            if produto.categoria == categoria
        ]
        return "\n".join(linhas)

    def _texto_formas_pagamento_info(self) -> str:
        return (
            "*💳 FORMAS DE PAGAMENTO ACEITAS*\n"
            "• *Pix:* À vista (com QR Code e Copia e Cola)\n"
            "• *Cartão de Débito:* À vista (1x)\n"
            "• *Cartão de Crédito:* Até R$ 80,00 (1x) | Acima de R$ 80,00 (até 2x sem juros) | "
            "A partir de R$ 140,00 (até 3x sem juros)\n"
            "• *Vales / Benefícios:* Ticket Alimentação, VR Alimentação e Alelo (1x)"
        )

    def _bloco_status_cadastro_topo(self, sessao: SessaoCliente) -> str:
        """Exibe o destaque de cadastro/identificação logo no topo do atendimento."""
        if sessao.cadastro:
            cad = sessao.cadastro
            return (
                f"👤 *CLIENTE IDENTIFICADO:* *{cad.apelido}* (CPF: `{formatar_cpf(cad.cpf)}` | "
                f"Nasc.: {cad.data_nascimento})\n"
                "   ↳ Comandos do cadastro: *meu cadastro* | *editar cadastro* | *remover cadastro*\n\n"
            )
        return (
            "🆕 *CADASTRO RÁPIDO / ENTRAR COM CPF (OPCIONAL LOGO NO INÍCIO):*\n"
            "• Digite *0* ou *cadastro* para se cadastrar em 1 linha (*Apelido + CPF + Data de Nascimento*) "
            "ou entrar com seu CPF e recuperar sua compra anterior!\n\n"
        )

    def texto_menu_completo(self, sessao: Optional[SessaoCliente] = None) -> str:
        """Renderiza o cardápio completo com destaque para o cadastro simples logo no início."""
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
            f"{icone} *{titulo_atual} — LANCHONETE MADEBOT (ITABUNA/BA)*\n\n"
            f"{topo_cadastro}"
            f"*🍕 COMIDAS*\n{comidas_txt}\n\n"
            f"*🥤 BEBIDAS*\n{bebidas_txt}\n\n"
            "*🛵 FRETE ITABUNA*\n"
            "• Jorge Amado: *GRÁTIS* 🎉 | Centro: R$ 5,00\n"
            "• São Caetano / Conceição: R$ 6,00 | Lomar / Califórnia: R$ 7,00\n"
            "• Santo Antônio: R$ 8,00 | Pedro Jerônimo / Ferrão: R$ 10,00 | Outros: R$ 12,00\n"
            "🎁 *PROMOÇÃO ESPECIAL:* Compras a partir de *R$ 170,00* ganham *FRETE GRÁTIS + 5% DE DESCONTO*!\n\n"
            f"{self._texto_formas_pagamento_info()}\n\n"
            "💡 *Dicas rápidas (opções funcionais):*\n"
            "• *0* (Cadastro / Entrar com CPF) | *1* (Comidas) | *2* (Bebidas) | *3* (Atendente)\n"
            "• *editar cadastro* | *remover cadastro* | *meu cadastro*\n"
            "• *adicionar [item]* ou digite direto (ex: _2 pizzas assadas - sem cebola_)\n"
            "• *diminuir 1 [item]* ou *remover [item]* (alterar carrinho)\n"
            "• *carrinho* (ver resumo) | *frete* (consultar entrega) | *pagamento* (ver condições)\n"
            "• *fechar* (escolher pagamento e concluir) | *status* (acompanhar pedido/fila) | *sair*"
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
            f"📦 *COMPRA ANTERIOR ENCONTRADA ({ult.id_pedido}{data_txt}):*\n"
            f"{linhas_itens}\n"
            f"   • Bairro: *{ult.bairro}* | Total pago: *R$ {ult.total:.2f}* ({ult.forma_pagamento})"
        )

    def _montar_tela_pos_cadastro(
        self,
        sessao: SessaoCliente,
        titulo_status: str,
        ultimo_pedido: Optional[PedidoFinalizado],
    ) -> str:
        """Exibe os dados cadastrais, opções de editar/remover e ações sobre a compra anterior."""
        cad = sessao.cadastro
        assert cad is not None

        _, _, idade = validar_data_nascimento(cad.data_nascimento)
        faixa_txt = "Maior de 18 anos (+18 liberado automaticamente)" if idade >= 18 else "Menor de 18 anos"
        banco_txt = "PostgreSQL Cloud ☁️" if self.db.conectado_nuvem else "Memória Local (configure DATABASE_URL para PostgreSQL Cloud)"

        linhas = [
            f"{titulo_status}\n",
            "🪪 *DADOS DO SEU CADASTRO:*",
            f"• Como quer ser chamado(a): *{cad.apelido}*",
            f"• CPF (identificador): `{formatar_cpf(cad.cpf)}`",
            f"• Data de nascimento: *{cad.data_nascimento}* ({idade} anos — {faixa_txt})",
            f"• Armazenamento: _{banco_txt}_\n",
            "🛠️ *Gerenciar Cadastro:*",
            "• Digite *editar cadastro* para alterar seu apelido ou data de nascimento",
            "• Digite *remover cadastro* para excluir seus dados do sistema\n",
        ]

        if ultimo_pedido and ultimo_pedido.itens:
            sessao.estado = EstadoConversa.AGUARDANDO_ACAO_POS_CADASTRO
            linhas.extend([
                self._formatar_resumo_compra_anterior(ultimo_pedido),
                "\n🔄 *O que você deseja fazer agora?*",
                "1️⃣ *Novo pedido* (começar um carrinho vazio do zero)",
                "2️⃣ *Adicionar no existente* (carregar a compra anterior no carrinho para acrescentar mais itens)",
                "3️⃣ *Pedir de novo* (repetir exatamente a compra anterior)",
                "\nDigite *1*, *2*, *3* (ou *editar cadastro* / *remover cadastro*):",
            ])
        else:
            sessao.estado = EstadoConversa.MENU
            linhas.append("🛒 Nenhuma compra anterior encontrada para este CPF. Digite *menu* ou já envie seu pedido!")

        return "\n".join(linhas)

    def _resumo_carrinho(self, sessao: SessaoCliente) -> str:
        saudacao_nome = f", *{sessao.cadastro.apelido}*" if sessao.cadastro else ""
        if not sessao.carrinho:
            if sessao.ultimo_pedido_finalizado:
                ult = sessao.ultimo_pedido_finalizado
                return (
                    f"Seu carrinho atual está vazio{saudacao_nome}.\n"
                    f"📦 Último pedido registrado: *{ult.id_pedido}* (Total: R$ {ult.total:.2f}).\n"
                    "Digite *pedir de novo* para repetir, *status* para acompanhar ou *menu* para escolher novos itens!"
                )
            return f"Seu carrinho está vazio no momento{saudacao_nome}. Digite *menu* para escolher algo!"

        num_pedido = self._garantir_numero_pedido(sessao)
        calculo = self._calcular_totais(sessao)
        linhas = [f"🧾 *SEU CARRINHO{saudacao_nome.upper()} — PEDIDO {num_pedido}:*"]

        for item in sessao.carrinho:
            produto = CARDAPIO[item.chave]
            valor_item = produto.preco * item.qtd
            obs_txt = f" _(Obs: {item.obs})_" if item.obs else ""
            linhas.append(f"• {item.qtd}x {produto.nome} = R$ {valor_item:.2f}{obs_txt}")

        linhas.append(f"\nSubtotal dos produtos: *R$ {calculo['subtotal']:.2f}*")

        if calculo["promo_ativa"]:
            linhas.append("🎉 *PROMOÇÃO +R$ 170 ATIVADA!* Frete Grátis + 5% de Desconto!")
            linhas.append(f"🏷️ Desconto (5%): *- R$ {calculo['desconto']:.2f}*")
        else:
            linhas.append(
                f"💡 Faltam *R$ {calculo['falta_promo']:.2f}* para ganhar *Frete Grátis + 5% OFF*!"
            )

        if sessao.bairro:
            frete_txt = "GRÁTIS 🎉" if calculo["frete_cobrado"] == 0 else f"R$ {calculo['frete_cobrado']:.2f}"
            linhas.append(f"🛵 Entrega ({sessao.bairro}): *{frete_txt}*")
            linhas.append(f"💰 *TOTAL FINAL: R$ {calculo['total_com_frete']:.2f}*")
        else:
            linhas.append(f"💰 *TOTAL PARCIAL (sem frete): R$ {calculo['total_com_frete']:.2f}*")
            linhas.append("📍 Bairro ainda não informado (informe no fechamento ou digite *frete*).")

        linhas.append(
            "\nOpções: *fechar* | *adicionar [item]* | *diminuir 1 [item]* | "
            "*remover [item]* | *obs [item]: [nota]* | *status* | *sair*"
        )
        return "\n".join(linhas)

    def _consultar_status_geral(self, sessao: SessaoCliente) -> str:
        linhas = ["📊 *STATUS DO SEU ATENDIMENTO E ENTREGA*\n"]

        if sessao.cadastro:
            linhas.append(
                f"🪪 *Cliente cadastrado:* *{sessao.cadastro.apelido}* "
                f"(CPF: `{formatar_cpf(sessao.cadastro.cpf)}`)\n"
            )

        if sessao.ultimo_pedido_finalizado:
            ult = sessao.ultimo_pedido_finalizado
            promo_info = " (com 5% OFF + Frete Grátis)" if ult.promo_aplicada else ""
            pag_info = (
                f"{ult.forma_pagamento} ({ult.parcelas}x de R$ {ult.total / ult.parcelas:.2f} sem juros)"
                if ult.forma_pagamento == "Cartão de Crédito" and ult.parcelas > 1
                else f"{ult.forma_pagamento} (À vista / 1x)"
            )
            linhas.extend([
                f"📦 *Pedido {ult.id_pedido}:* Saiu para entrega! 🛵💨",
                f"• Bairro de destino: *{ult.bairro}*",
                f"• Valor total: *R$ {ult.total:.2f}*{promo_info}",
                f"• Pagamento: *{pag_info}*",
                f"• Entregador: *{ult.entregador}*",
                f"• Veículo: *{ult.veiculo}* | Placa (fictícia): *{ult.placa}*",
                "• Previsão de chegada: *30 a 40 min*\n",
            ])
        elif sessao.carrinho:
            num_ped = self._garantir_numero_pedido(sessao)
            linhas.append(f"🛒 *Pedido {num_ped}:* Em montagem no carrinho (digite *fechar* para concluir).\n")
        else:
            linhas.append("📦 *Entrega:* Nenhum pedido finalizado ainda.\n")

        if sessao.protocolo_atendimento and sessao.posicao_fila is not None:
            pos = sessao.posicao_fila
            fila_txt = "Você é o próximo!" if pos == 1 else f"{pos - 1} pessoa(s) na frente"
            linhas.extend([
                f"🎧 *Atendimento Humano ({sessao.protocolo_atendimento}):*",
                f"• Atendente responsável: *{sessao.atendente_escolhido}*",
                f"• Posição na fila: *{pos}º lugar* ({fila_txt})\n",
            ])
        else:
            linhas.append("🎧 *Atendimento Humano:* Nenhum chamado aberto (digite *3* para falar com atendente).\n")

        linhas.append("Digite *menu* para voltar ao cardápio ou *sair* para encerrar.")
        return "\n".join(linhas)

    # --- Fluxos Auxiliares de Edição, Pagamento e Fechamento ---
    def _iniciar_escolha_pagamento(self, sessao: SessaoCliente) -> str:
        calculo = self._calcular_totais(sessao)
        total = calculo["total_com_frete"]
        max_parcelas = calcular_max_parcelas_credito(total)

        if max_parcelas == 1:
            regra_credito = f"1x de R$ {total:.2f} (à vista — parcelamento disponível acima de R$ 80,00)"
        elif max_parcelas == 2:
            regra_credito = f"1x ou até 2x de R$ {total / 2:.2f} sem juros"
        else:
            regra_credito = f"1x, 2x ou até 3x de R$ {total / 3:.2f} sem juros"

        sessao.estado = EstadoConversa.AGUARDANDO_FORMA_PAGAMENTO
        return (
            "💳 *ESCOLHA A FORMA DE PAGAMENTO*\n"
            f"💰 Valor total a pagar: *R$ {total:.2f}*\n\n"
            "1️⃣ *Pix* (À vista — libera QR Code na hora)\n"
            "2️⃣ *Cartão de Débito* (À vista - 1x)\n"
            f"3️⃣ *Cartão de Crédito* ({regra_credito})\n"
            "4️⃣ *Ticket Alimentação* (1x)\n"
            "5️⃣ *VR Alimentação* (1x)\n"
            "6️⃣ *Alelo* (1x)\n\n"
            "Digite o *número (1 a 6)* ou o *nome* da forma de pagamento desejada:"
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
                    "1️⃣ *Pizza Pré-assada* — R$ 30,00 cada\n"
                    "2️⃣ *Pizza Assada na hora* — R$ 49,90 cada\n\n"
                    "Digite *1* (Pré-assada) ou *2* (Assada):"
                )

            if prox.chave == "agua_indefinida":
                sessao.estado = EstadoConversa.AGUARDANDO_ESCOLHA_AGUA
                return (
                    f"{bloco_prefixo}"
                    f"💧 Você selecionou *{prox.qtd}x Água*{obs_aviso}. Qual você prefere?\n"
                    "1️⃣ *Água sem gás* — R$ 3,00 cada\n"
                    "2️⃣ *Água com gás* — R$ 4,00 cada\n\n"
                    "Digite *1* (Sem gás) ou *2* (Com gás):"
                )

        if sessao.itens_pendentes_18:
            if sessao.cpf:
                sessao.estado = EstadoConversa.AGUARDANDO_ANO_NASCIMENTO
                return (
                    f"{bloco_prefixo}"
                    "🔞 Seu pedido inclui bebida alcoólica (+18). Digite seu *ano de nascimento* (ex: 1998) para liberar:"
                )
            sessao.estado = EstadoConversa.AGUARDANDO_CPF_18
            return (
                f"{bloco_prefixo}"
                f"🔞 Seu pedido inclui bebida alcoólica (+18, limite de {LIMITE_BEBIDA_ALCOOLICA_POR_CPF} un. por compra/CPF). "
                "Para liberar, digite seu *CPF (11 números)* (ou digite *0* para fazer seu cadastro completo):"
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

        return f"🗑️ Removido(s) *{removido_total}x {nome_oficial}* do carrinho!\n\n{self._resumo_carrinho(sessao)}"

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
            return "Informe o texto da observação após os dois-pontos (ex: _obs pizza: sem cebola_)."

        chaves_compativeis = self._resolver_chaves_carrinho(sessao, termo_item)
        if not chaves_compativeis:
            return f"Não encontrei *{termo_bruto}* no carrinho para adicionar observação."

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

        return f"Não encontrei *{termo_bruto}* no carrinho para adicionar observação."

    def _finalizar_pedido(self, usuario_id: str, sessao: SessaoCliente) -> str:
        num_pedido = self._garantir_numero_pedido(sessao)
        calculo = self._calcular_totais(sessao)
        entrega = self._alocar_entrega(sessao, calculo["total_com_frete"])
        bairro_destino = sessao.bairro or "Itabuna"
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

        cpf_formatado = formatar_cpf(cpf_cliente)

        payload_pedido = {
            "id_pedido": num_pedido,
            "usuario_id": usuario_id,
            "itens": itens_estruturados,
            "subtotal": calculo["subtotal"],
            "desconto": calculo["desconto"],
            "bairro": bairro_destino,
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
            itens=itens_snapshot,
            criado_em=datetime.now().strftime("%d/%m/%Y %H:%M"),
        )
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

        return (
            f"✅ *PEDIDO CONFIRMADO{saudacao_cliente.upper()} — NÚMERO {num_pedido}*\n\n"
            f"*Itens:*\n{resumo_itens}\n\n"
            f"• Subtotal: R$ {calculo['subtotal']:.2f}\n"
            f"{bloco_promo}"
            f"• CPF na nota: {cpf_formatado}\n"
            f"• Entrega: {bairro_destino} (Frete: {frete_txt})\n"
            f"• Total final: *R$ {calculo['total_com_frete']:.2f}*\n"
            f"• Forma de pagamento: {detalhe_pagamento}\n"
            f"{bloco_pix}\n"
            f"🛵 *DADOS DA ENTREGA:*\n"
            f"• Entregador: *{entrega['entregador']}*\n"
            f"• Veículo: *{entrega['veiculo']}* | Placa (fictícia): *{entrega['placa']}*\n"
            f"• Previsão de entrega: *30 a 40 min*\n\n"
            "Seu pedido ficou salvo no seu cadastro! Na próxima visita, basta entrar com seu CPF "
            "para *pedir de novo*, *adicionar ao existente* ou iniciar um *novo pedido*.\n"
            "Digite *status* para acompanhar ou *sair* para encerrar!"
        )

    def _encaminhar_atendente(self, sessao: SessaoCliente, nome_cliente: str) -> str:
        atendente = sessao.atendente_escolhido or "Marcos"
        self.contador_atendimentos += 1
        protocolo = f"ATD-{self.contador_atendimentos:03d}"

        self.filas_atendentes[atendente].append({
            "protocolo": protocolo,
            "cliente": nome_cliente,
        })
        posicao = len(self.filas_atendentes[atendente])
        sessao.protocolo_atendimento = protocolo
        sessao.posicao_fila = posicao
        sessao.estado = EstadoConversa.MENU

        aviso_fila = (
            "Você é o próximo(a) e será atendido(a) em instantes!"
            if posicao == 1
            else f"Há *{posicao - 1} pessoa(s)* na sua frente."
        )

        return (
            "🎧 *ATENDIMENTO ENCAMINHADO COM SUCESSO!*\n"
            f"• Cliente: *{nome_cliente}*\n"
            f"• Atendente: *{atendente}*\n"
            f"• Número do atendimento: *{protocolo}*\n"
            f"• Lugar na fila: *{posicao}º lugar* ({aviso_fila})\n\n"
            "Digite *status* para acompanhar sua fila, *menu* para o cardápio ou *sair* para encerrar."
        )

    # --- Manipuladores de Cadastro, Edição, Remoção e Compra Anterior ---
    def _iniciar_fluxo_cadastro(self, sessao: SessaoCliente) -> str:
        if sessao.cadastro:
            ultimo = self.db.buscar_ultimo_pedido_por_cpf(sessao.cadastro.cpf)
            return self._montar_tela_pos_cadastro(
                sessao,
                f"👋 Olá novamente, *{sessao.cadastro.apelido}*! Seu cadastro já está ativo.",
                ultimo,
            )

        sessao.estado = EstadoConversa.AGUARDANDO_DADOS_CADASTRO
        return (
            "🪪 *CADASTRO SIMPLES / IDENTIFICAÇÃO POR CPF*\n\n"
            "Digite **na mesma linha**:\n"
            "👉 *Como quer ser chamado(a)* + *CPF (11 números)* + *Data de Nascimento (DD/MM/AAAA)*\n"
            "📌 Exemplo: `João Silva 12345678901 15/05/1995`\n\n"
            "💡 _Se você já tem cadastro conosco, pode digitar apenas o seu **CPF** para carregar seus dados e sua compra anterior!_"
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
                return "❌ CPF inválido! Digite um CPF válido ou envie na mesma linha: *Apelido + CPF + Data de Nascimento*."

            cliente_existente = self.db.buscar_cliente_por_cpf(apenas_digitos)
            if not cliente_existente:
                return (
                    f"🔍 Não encontrei cadastro para o CPF `{formatar_cpf(apenas_digitos)}`.\n"
                    "Para criar agora, digite **na mesma linha**: *Como quer ser chamado(a) + CPF + Data de Nascimento*\n"
                    "📌 Exemplo: `Maria Souza 12345678901 20/08/1992`"
                )

            if telefone_whatsapp and not cliente_existente.telefone_whatsapp:
                cliente_existente = self.db.salvar_ou_atualizar_cliente(
                    cliente_existente.cpf,
                    cliente_existente.apelido,
                    cliente_existente.data_nascimento,
                    telefone_whatsapp=telefone_whatsapp,
                )

            ultimo_pedido = self._vincular_cliente_na_sessao(sessao, cliente_existente)
            return self._montar_tela_pos_cadastro(
                sessao,
                f"✅ Bem-vindo(a) de volta, *{cliente_existente.apelido}*! Cadastro reconhecido pelo CPF.",
                ultimo_pedido,
            )

        # Caso 2: Linha única com Apelido + CPF + Data de Nascimento
        apelido, cpf_limpo, data_nasc, erro = parse_cadastro_linha_unica(texto)
        if erro or not apelido or not cpf_limpo or not data_nasc:
            return (
                f"{erro}\n\n"
                "Formato esperado na mesma linha:\n"
                "📌 `Como quer ser chamado + CPF + Data de Nascimento`\n"
                "Exemplo: `Carlos Lima 12345678901 10/04/1990`"
            )

        ja_existia = self.db.buscar_cliente_por_cpf(cpf_limpo) is not None
        cliente_salvo = self.db.salvar_ou_atualizar_cliente(
            cpf=cpf_limpo,
            apelido=apelido,
            data_nascimento=data_nasc,
            telefone_whatsapp=telefone_whatsapp,
        )
        ultimo_pedido = self._vincular_cliente_na_sessao(sessao, cliente_salvo)

        titulo = (
            f"✅ Cadastro atualizado com sucesso para *{cliente_salvo.apelido}*!"
            if ja_existia
            else f"🎉 Cadastro criado com sucesso, *{cliente_salvo.apelido}*!"
        )
        return self._montar_tela_pos_cadastro(sessao, titulo, ultimo_pedido)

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
                return "Você não possui itens na compra anterior. Digite o que deseja pedir agora!"

            avisos = self._carregar_itens_compra_anterior(sessao, ultimo, limpar_antes=False)
            sessao.estado = EstadoConversa.MENU
            bloco_aviso = ("\n".join(avisos) + "\n\n") if avisos else ""
            return (
                f"{bloco_aviso}➕ Itens da sua compra anterior (*{ultimo.id_pedido}*) foram adicionados ao seu pedido atual!\n"
                "Pode digitar novos itens para acrescentar ou *fechar* quando estiver pronto:\n\n"
                f"{self._resumo_carrinho(sessao)}"
            )

        if msg in ("3", "pedir de novo", "repetir", "repetir pedido"):
            if not ultimo or not ultimo.itens:
                sessao.estado = EstadoConversa.MENU
                return "Você não possui uma compra anterior para repetir. Digite o que deseja pedir!"

            avisos = self._carregar_itens_compra_anterior(sessao, ultimo, limpar_antes=True)
            sessao.estado = EstadoConversa.MENU
            bloco_aviso = ("\n".join(avisos) + "\n\n") if avisos else ""
            return (
                f"{bloco_aviso}🔁 Pedido anterior (*{ultimo.id_pedido}*) carregado no seu carrinho!\n"
                "Digite *fechar* para concluir agora ou altere qualquer item se desejar:\n\n"
                f"{self._resumo_carrinho(sessao)}"
            )

        return (
            "Escolha uma das opções abaixo:\n"
            "• *1* — Criar *novo pedido*\n"
            "• *2* — *Adicionar no existente* (mesclar com compra anterior)\n"
            "• *3* — *Pedir de novo* (repetir compra anterior)\n"
            "• Ou digite *editar cadastro* / *remover cadastro* / *menu*"
        )

    def _iniciar_edicao_cadastro(self, sessao: SessaoCliente) -> str:
        if not sessao.cadastro:
            return "Você ainda não possui cadastro ativo. Digite *0* ou *cadastro* para criar!"

        sessao.estado = EstadoConversa.AGUARDANDO_EDICAO_CADASTRO
        cad = sessao.cadastro
        return (
            f"✏️ *EDITAR CADASTRO (CPF: `{formatar_cpf(cad.cpf)}`)*\n"
            f"Dados atuais: *{cad.apelido}* | Nascimento: *{cad.data_nascimento}*\n\n"
            "Digite o **novo apelido** e/ou a **nova data de nascimento** na mesma linha:\n"
            "• Exemplo completo: `Carlinhos 15/05/1995`\n"
            "• Só o apelido: `Carlinhos`\n"
            "• Só a data: `15/05/1995`\n"
            "_(Ou digite *cancelar* para voltar)_"
        )

    def _tratar_estado_edicao_cadastro(self, sessao: SessaoCliente, msg_raw: str) -> str:
        if not sessao.cadastro:
            sessao.estado = EstadoConversa.MENU
            return "Nenhum cadastro ativo para editar."

        texto = msg_raw.strip()
        novo_apelido = sessao.cadastro.apelido
        nova_data = sessao.cadastro.data_nascimento

        match_data = re.search(r"\b(\d{2}[/\-.]\d{2}[/\-.]\d{4})\b", texto)
        if match_data:
            valida, data_fmt, _ = validar_data_nascimento(match_data.group(1))
            if not valida:
                return "❌ Data de nascimento inválida! Use o formato `DD/MM/AAAA` (ex: `15/05/1995`)."
            nova_data = data_fmt
            texto = (texto[: match_data.start()] + " " + texto[match_data.end() :]).strip()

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
            telefone_whatsapp=sessao.cadastro.telefone_whatsapp,
        )
        ultimo = self._vincular_cliente_na_sessao(sessao, atualizado)
        return self._montar_tela_pos_cadastro(
            sessao,
            "✅ Dados do cadastro atualizados com sucesso!",
            ultimo,
        )

    def _iniciar_remocao_cadastro(self, sessao: SessaoCliente) -> str:
        if not sessao.cadastro:
            return "Você não possui cadastro ativo para remover."

        sessao.estado = EstadoConversa.AGUARDANDO_CONFIRMACAO_REMOCAO_CADASTRO
        return (
            f"⚠️ *CONFIRMAÇÃO DE EXCLUSÃO DE CADASTRO*\n"
            f"Tem certeza que deseja remover permanentemente o cadastro de *{sessao.cadastro.apelido}* "
            f"(CPF: `{formatar_cpf(sessao.cadastro.cpf)}`)?\n\n"
            "Digite *sim* para confirmar a remoção ou *nao* para manter:"
        )

    def _tratar_estado_confirmacao_remocao_cadastro(
        self,
        sessao: SessaoCliente,
        msg: str,
    ) -> str:
        if msg in ("sim", "confirmar", "excluir", "remover"):
            if sessao.cadastro:
                cpf_removido = formatar_cpf(sessao.cadastro.cpf)
                self.db.remover_cliente(sessao.cadastro.cpf)
                sessao.desvincular_cadastro()
                sessao.estado = EstadoConversa.MENU
                return (
                    f"🗑️ Cadastro vinculado ao CPF `{cpf_removido}` removido com sucesso!\n"
                    "Você pode criar um novo cadastro a qualquer momento digitando *0* ou *cadastro*."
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
            return "Opção inválida. Digite *1* para *Pizza Pré-assada (R$ 30,00)* ou *2* para *Pizza Assada (R$ 49,90)*:"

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
            return "Opção inválida. Digite *1* para *Água sem gás (R$ 3,00)* ou *2* para *Água com gás (R$ 4,00)*:"

        sessao.fila_pendencias.pop(0)
        self._adicionar_item_carrinho(sessao, chave_agua, pendencia.qtd, pendencia.obs)
        return self._proximo_passo_pos_adicao(sessao)

    def _tratar_estado_cpf_18(self, sessao: SessaoCliente, msg_raw: str) -> str:
        cpf_limpo = re.sub(r"\D", "", msg_raw)
        if not validar_cpf(cpf_limpo):
            return "❌ CPF inválido! Digite um CPF válido com 11 números (ex: 12345678901) ou *cancelar*."

        # Verifica se o CPF já possui cadastro no banco (valida idade automaticamente)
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
                f"e o teto permitido é de *{LIMITE_BEBIDA_ALCOOLICA_POR_CPF} unidades por CPF* "
                f"(saldo restante: *{saldo_cpf} un.*). Os itens +18 pendentes foram descartados."
            )
            return f"{aviso_cota}\n\n{self._resumo_carrinho(sessao)}"

        if cadastro_existente:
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
                f"✅ Cadastro de *{cadastro_existente.apelido}* reconhecido (+18 confirmado) — bebida liberada!\n\n"
                f"{self._resumo_carrinho(sessao)}"
            )

        sessao.cpf = cpf_limpo
        sessao.estado = EstadoConversa.AGUARDANDO_ANO_NASCIMENTO
        return "✅ CPF válido e dentro do limite! Agora informe seu *ano de nascimento* (4 dígitos, ex: 1998) para confirmar maioridade:"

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
                f"🚫 Você tem {idade} anos. Bebidas alcoólicas são proibidas para menores de 18 anos. "
                f"Os itens +18 foram descartados!\n\n{self._resumo_carrinho(sessao)}"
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
            return "Por favor, informe um nome de bairro válido em Itabuna (ex: Centro, São Caetano):"

        frete, bairro_fmt = calcular_frete(bairro_limpo)
        sessao.bairro = bairro_fmt
        sessao.frete_base = frete
        sessao.estado = EstadoConversa.MENU
        if frete == 0:
            return f"🎉 Você é do bairro *{bairro_fmt}*! *FRETE GRÁTIS!* Faça seu pedido quando quiser."
        return (
            f"🛵 Frete padrão para *{bairro_fmt}*: *R$ {frete:.2f}* "
            "(ou *GRÁTIS + 5% OFF* em compras a partir de R$ 170,00!)."
        )

    def _tratar_estado_bairro_fechamento(self, sessao: SessaoCliente, msg_raw: str) -> str:
        bairro_limpo = msg_raw.strip()
        if len(bairro_limpo) < 2 or bairro_limpo.isdigit():
            return "❌ Bairro inválido! Digite o nome do seu bairro em Itabuna (ex: Centro, Conceição, Lomar):"

        frete, bairro_fmt = calcular_frete(bairro_limpo)
        sessao.bairro = bairro_fmt
        sessao.frete_base = frete
        calculo = self._calcular_totais(sessao)

        if calculo["promo_ativa"]:
            frete_txt = "GRÁTIS 🎉 (Promoção +R$ 170 ativada + 5% OFF!)"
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

    def _tratar_estado_cpf_fechamento(self, sessao: SessaoCliente, msg_raw: str) -> str:
        cpf_limpo = re.sub(r"\D", "", msg_raw)
        if not validar_cpf(cpf_limpo):
            return "❌ CPF inválido! Informe os 11 números de um CPF válido para continuar:"

        cadastro_existente = self.db.buscar_cliente_por_cpf(cpf_limpo)
        if cadastro_existente:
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
        if msg in ("1", "pix"):
            sessao.forma_pagamento = "Pix"
            sessao.parcelas = 1
            return self._finalizar_pedido(usuario_id, sessao)

        if msg in ("2", "debito", "cartao de debito", "cartao debito"):
            sessao.forma_pagamento = "Cartão de Débito"
            sessao.parcelas = 1
            return self._finalizar_pedido(usuario_id, sessao)

        match_credito_direto = re.fullmatch(
            r"(?:3|credito|cartao\s+(?:de\s+)?credito)(?:\s+(\d+)x?)?",
            msg,
        )
        if match_credito_direto:
            sessao.forma_pagamento = "Cartão de Crédito"
            calculo = self._calcular_totais(sessao)
            total = calculo["total_com_frete"]
            max_parcelas = calcular_max_parcelas_credito(total)

            parcela_informada = match_credito_direto.group(1)
            if parcela_informada:
                qtd_parcelas = int(parcela_informada)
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
                f"• *1* — 1x de R$ {total:.2f} (à vista)",
                f"• *2* — 2x de R$ {total / 2:.2f} sem juros",
            ]
            if max_parcelas == 3:
                opcoes_linhas.append(f"• *3* — 3x de R$ {total / 3:.2f} sem juros")
            opcoes_linhas.append(f"\nDigite o número de parcelas desejado (*1* a *{max_parcelas}*):")
            return "\n".join(opcoes_linhas)

        if msg in ("4", "ticket", "ticket alimentacao", "vale alimentacao"):
            sessao.forma_pagamento = "Ticket Alimentação"
            sessao.parcelas = 1
            return self._finalizar_pedido(usuario_id, sessao)

        if msg in ("5", "vr", "vr alimentacao", "vale refeicao"):
            sessao.forma_pagamento = "VR Alimentação"
            sessao.parcelas = 1
            return self._finalizar_pedido(usuario_id, sessao)

        if msg in ("6", "alelo"):
            sessao.forma_pagamento = "Alelo"
            sessao.parcelas = 1
            return self._finalizar_pedido(usuario_id, sessao)

        return (
            "❌ Forma de pagamento inválida. Escolha uma opção de *1 a 6*:\n"
            "*1* (Pix) | *2* (Débito) | *3* (Crédito) | *4* (Ticket Alimentação) | *5* (VR Alimentação) | *6* (Alelo)"
        )

    def _tratar_estado_parcelas_credito(
        self,
        usuario_id: str,
        sessao: SessaoCliente,
        msg: str,
    ) -> str:
        calculo = self._calcular_totais(sessao)
        max_parcelas = calcular_max_parcelas_credito(calculo["total_com_frete"])
        match_parcela = re.fullmatch(r"(\d+)x?", msg)

        if not match_parcela:
            return f"❌ Opção inválida. Digite o número de parcelas de *1* a *{max_parcelas}*:"

        qtd_parcelas = int(match_parcela.group(1))
        if qtd_parcelas < 1 or qtd_parcelas > max_parcelas:
            return f"❌ Para este valor, o parcelamento permitido é de *1x* até *{max_parcelas}x sem juros*. Escolha novamente:"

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
            return "❌ Por favor, informe um nome válido (apenas letras, mínimo 2 caracteres) para registrarmos no atendimento:"
        return self._encaminhar_atendente(sessao, nome_limpo.title())

    # --- Roteador Principal ---
    def processar_mensagem(
        self,
        usuario_id: str,
        mensagem_original: str,
        telefone_whatsapp: Optional[str] = None,
    ) -> str:
        """Ponto de entrada único para processamento de mensagens (Terminal ou WhatsApp API)."""
        sessao = self._obter_sessao(usuario_id)
        msg_raw = mensagem_original.strip()
        msg = normalizar_texto(msg_raw)

        # 1. Interceptadores Globais
        if msg in ("sair", "tchau", "exit"):
            saudacao, _, _ = pegar_saudacao()
            nome_despedida = f", *{sessao.cadastro.apelido}*" if sessao.cadastro else ""
            return f"{saudacao} Agradecemos pela preferência{nome_despedida}! Sempre que desejar, o MadeBot estará à disposição. 🙏🍔"

        if msg in ("cancelar", "voltar", "menu"):
            sessao.estado = EstadoConversa.MENU
            sessao.fila_pendencias.clear()
            sessao.itens_pendentes_18.clear()
            return self.texto_menu_completo(sessao)

        # 2. Despacho por Estado Ativo (State Machine)
        estado = sessao.estado
        if estado == EstadoConversa.AGUARDANDO_DADOS_CADASTRO:
            return self._tratar_estado_dados_cadastro(sessao, msg_raw, telefone_whatsapp)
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
            return self._tratar_estado_cpf_18(sessao, msg_raw)
        if estado == EstadoConversa.AGUARDANDO_ANO_NASCIMENTO:
            return self._tratar_estado_ano_nascimento(sessao, msg)
        if estado == EstadoConversa.AGUARDANDO_BAIRRO_CONSULTA:
            return self._tratar_estado_bairro_consulta(sessao, msg_raw)
        if estado == EstadoConversa.AGUARDANDO_BAIRRO_FECHAMENTO:
            return self._tratar_estado_bairro_fechamento(sessao, msg_raw)
        if estado == EstadoConversa.AGUARDANDO_CPF_FECHAMENTO:
            return self._tratar_estado_cpf_fechamento(sessao, msg_raw)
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
        # Atalhos do Cadastro Simples e Compra Anterior
        if msg in ("0", "cadastro", "cadastrar", "criar cadastro", "meu cadastro", "entrar", "login"):
            return self._iniciar_fluxo_cadastro(sessao)

        if msg in ("editar cadastro", "alterar cadastro"):
            return self._iniciar_edicao_cadastro(sessao)

        if msg in ("remover cadastro", "excluir cadastro", "apagar cadastro"):
            return self._iniciar_remocao_cadastro(sessao)

        if msg in ("pedir de novo", "repetir pedido", "compra anterior", "ultimo pedido"):
            if not sessao.cadastro:
                return "🪪 Informe seu CPF primeiro! Digite *0* ou *cadastro* para entrar e acessar sua compra anterior."
            ultimo = self.db.buscar_ultimo_pedido_por_cpf(sessao.cadastro.cpf)
            if not ultimo or not ultimo.itens:
                return "📦 Você ainda não possui compras anteriores salvas neste CPF."
            sessao.ultimo_pedido_finalizado = ultimo
            return self._montar_tela_pos_cadastro(
                sessao,
                f"📦 Histórico carregado para *{sessao.cadastro.apelido}*:",
                ultimo,
            )

        if msg in ("oi", "ola", "bom dia", "boa tarde", "boa noite", "cardapio"):
            saudacao, _, _ = pegar_saudacao()
            return f"{saudacao}\n\n{self.texto_menu_completo(sessao)}"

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

        if msg in ("3", "atendente", "humano"):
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
            return (
                f"{self._texto_formas_pagamento_info()}\n\n"
                "💡 Quando quiser concluir seu pedido, digite *fechar* para selecionar a opção desejada!"
            )

        if msg in ("frete", "valor do frete", "quanto e o frete", "entrega"):
            sessao.estado = EstadoConversa.AGUARDANDO_BAIRRO_CONSULTA
            return "🛵 Qual é o seu bairro em Itabuna? (Ex: Jorge Amado, Centro, São Caetano, Conceição, Lomar...)"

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
            return "🛒 Pode mandar o nome e a quantidade dos produtos que deseja adicionar (ex: _2 pizzas assadas e 1 refrigerante_)!"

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
                return "📍 Para calcular o total final e despachar a entrega, qual é o seu *bairro* em Itabuna?"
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
                            f"🚫 *Limite de bebida alcoólica ({item.qtd}x {produto_nome} não adicionado):* "
                            f"a venda é limitada a *{LIMITE_BEBIDA_ALCOOLICA_POR_CPF} unidades por compra e por CPF* "
                            f"(você ainda pode adicionar *{saldo_disponivel} un.*)."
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
            "🤔 Não entendi. Digite *0* (Cadastro / Entrar com CPF), *1* (Comidas), *2* (Bebidas), "
            "*3* (Atendente), *frete*, *pagamento*, *carrinho*, *status*, *menu* ou *sair*."
        )


# ==============================================================================
# CAMADA 6: INTERFACES DE EXECUÇÃO (TERMINAL CLI E SERVIDOR WEBHOOK WHATSAPP)
# ==============================================================================
def iniciar_servidor_whatsapp(porta: int = 8000) -> None:
    """Inicia servidor HTTP nativo para receber eventos da WhatsApp Cloud API (/webhook)."""
    bot = MadeBot()

    class WebhookHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/webhook":
                self.send_response(404)
                self.end_headers()
                return

            params = urllib.parse.parse_qs(parsed.query)
            mode = params.get("hub.mode", [""])[0]
            token = params.get("hub.verify_token", [""])[0]
            challenge = params.get("hub.challenge", [""])[0]

            if mode == "subscribe" and token == bot.whatsapp.verify_token:
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(challenge.encode("utf-8"))
            else:
                self.send_response(403)
                self.end_headers()

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/webhook":
                self.send_response(404)
                self.end_headers()
                return

            content_len = int(self.headers.get("Content-Length", 0))
            body_bytes = self.rfile.read(content_len)
            try:
                payload = json.loads(body_bytes.decode("utf-8"))
                resultados = bot.whatsapp.processar_webhook_payload(payload, bot)
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "ok", "processados": len(resultados)}).encode("utf-8"))
            except Exception as erro:
                logger.exception("Erro ao processar Webhook WhatsApp: %s", erro)
                self.send_response(500)
                self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    servidor = HTTPServer(("0.0.0.0", porta), WebhookHandler)
    status_db = "PostgreSQL Cloud conectado" if bot.db.conectado_nuvem else "Fallback local (defina DATABASE_URL)"
    status_wa = "Configurada" if bot.whatsapp.configurado else "Aguardando WHATSAPP_TOKEN e WHATSAPP_PHONE_NUMBER_ID"
    print(f"🚀 MadeBot Webhook WhatsApp ativo na porta {porta} (/webhook)")
    print(f"☁️ Banco de Dados: {status_db}")
    print(f"📲 WhatsApp Cloud API: {status_wa}")
    servidor.serve_forever()


def iniciar_terminal() -> None:
    """Inicializa o cliente interativo via linha de comando com opção de cadastro logo no início."""
    bot = MadeBot()
    agora = datetime.now()
    saudacao, periodo, _ = pegar_saudacao()
    tempo = pegar_tempo_itabuna()
    status_db = "PostgreSQL Cloud ☁️" if bot.db.conectado_nuvem else "Modo Local (defina DATABASE_URL para PostgreSQL Cloud)"

    print(f"🤖 MadeBot: {saudacao}")
    print(
        f"🤖 MadeBot: Seja muito bem-vindo(a) à Lanchonete MadeBot! "
        f"Agora são {agora.strftime('%H:%M')} da {periodo} e temos {tempo} em Itabuna-BA."
    )
    print(f"🤖 MadeBot: [Banco: {status_db}]")
    print(
        "🤖 MadeBot: 👉 Digite '0' ou 'cadastro' logo agora para criar seu cadastro simples "
        "(Apelido + CPF + Data de Nascimento na mesma linha) ou entrar com seu CPF e ver sua compra anterior!"
    )
    print("🤖 MadeBot: Ou digite 'menu' para ver o cardápio, 'status' para acompanhar ou 'sair' para encerrar.\n")

    try:
        while True:
            entrada = input("Você: ").strip()
            if not entrada:
                continue

            resposta = bot.processar_mensagem("cliente_terminal", entrada)
            print(f"\n🤖 MadeBot:\n{resposta}\n")

            if normalizar_texto(entrada) in ("sair", "tchau", "exit"):
                break
    except (KeyboardInterrupt, EOFError):
        print("\n\n🤖 MadeBot: Atendimento encerrado. Até a próxima! 👋")


if __name__ == "__main__":
    if "--whatsapp" in sys.argv:
        porta_env = int(os.getenv("PORT", "8000"))
        iniciar_servidor_whatsapp(porta_env)
    else:
        iniciar_terminal()