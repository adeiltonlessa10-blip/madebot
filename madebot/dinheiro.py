"""Dinheiro com Decimal: sem erro de arredondamento de float.

Valores monetarios sao calculados em Decimal e quantizados em centavos
(ROUND_HALF_UP). A conversao para float so acontece na borda (exibicao/JSON),
ja com o valor exato em centavos.
"""
from decimal import Decimal, ROUND_HALF_UP

CENTAVO = Decimal("0.01")


def para_decimal(valor) -> Decimal:
    """Converte int/float/str/Decimal para Decimal sem ruido binario."""
    if isinstance(valor, Decimal):
        return valor
    return Decimal(str(valor))


def arredondar(valor) -> Decimal:
    """Arredonda para centavos (meio para cima, regra comercial)."""
    return para_decimal(valor).quantize(CENTAVO, rounding=ROUND_HALF_UP)


def como_float(valor) -> float:
    """Float exato em centavos, para JSON/exibicao."""
    return float(arredondar(valor))
