"""Pix EMVCo: payload Copia e Cola com CRC16 e QR Code em PNG."""
import io
import logging
import re
from typing import Optional

logger = logging.getLogger("MadBot")


def crc16_ccitt(dados: str) -> str:
    """CRC16-CCITT (0xFFFF) exigido no payload Pix EMVCo."""
    crc = 0xFFFF
    for byte in dados.encode("utf-8"):
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return f"{crc:04X}"


def gerar_payload_pix(chave_pix: str, id_pedido: str, valor_total: float,
                      nome_loja: str = "LANCHONETE MADBOT",
                      cidade_loja: str = "ITABUNA") -> str:
    """Payload Pix Copia e Cola (EMVCo) com CRC16 valido."""
    txid = re.sub(r"[^A-Za-z0-9]", "", id_pedido)[:25] or "PEDIDO"
    valor_fmt = f"{valor_total:.2f}"
    merchant_account = f"0014BR.GOV.BCB.PIX01{len(chave_pix):02d}{chave_pix}"
    campo_txid = f"05{len(txid):02d}{txid}"
    sem_crc = (
        "000201"
        f"26{len(merchant_account):02d}{merchant_account}"
        "52040000"
        "5303986"
        f"54{len(valor_fmt):02d}{valor_fmt}"
        "5802BR"
        f"59{len(nome_loja):02d}{nome_loja}"
        f"60{len(cidade_loja):02d}{cidade_loja}"
        f"62{len(campo_txid):02d}{campo_txid}"
        "6304"
    )
    return sem_crc + crc16_ccitt(sem_crc)


def gerar_qrcode_pix_png(chave_pix: str, id_pedido: str,
                         valor_total: float) -> Optional[bytes]:
    """Imagem PNG real do QR Code Pix (requer o pacote qrcode[pil])."""
    if not chave_pix:
        return None
    try:
        import qrcode  # type: ignore
    except ImportError:
        logger.warning("Pacote qrcode nao instalado; QR Pix em imagem indisponivel")
        return None
    imagem = qrcode.make(gerar_payload_pix(chave_pix, id_pedido, valor_total))
    buffer = io.BytesIO()
    imagem.save(buffer, format="PNG")
    return buffer.getvalue()
