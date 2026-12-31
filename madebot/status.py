"""Status reais do pedido e aliases aceitos nos comandos da equipe."""

STATUS_PEDIDO: dict[str, str] = {
    "aguardando_pagamento": "Aguardando pagamento ⏳",
    "recebido": "Recebido ✅",
    "em_preparo": "Em preparo 👨‍🍳",
    "saiu_para_entrega": "Saiu para entrega 🛵",
    "entregue": "Entregue 🎉",
    "cancelado": "Cancelado ❌",
}

ALIASES_STATUS: dict[str, str] = {
    "aguardando": "aguardando_pagamento",
    "pagamento": "aguardando_pagamento",
    "recebido": "recebido",
    "confirmado": "recebido",
    "preparo": "em_preparo",
    "em_preparo": "em_preparo",
    "preparando": "em_preparo",
    "saiu": "saiu_para_entrega",
    "entrega": "saiu_para_entrega",
    "saiu_para_entrega": "saiu_para_entrega",
    "entregue": "entregue",
    "cancelado": "cancelado",
    "cancelar": "cancelado",
}
