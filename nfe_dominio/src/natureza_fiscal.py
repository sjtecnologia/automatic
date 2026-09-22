"""
Classificação de natureza fiscal do item, executada ANTES da escolha do
acumulador. Evita que CFOPs especiais (transferência, devolução, remessa,
bonificação, combustível, industrialização etc.) caiam silenciosamente em
"acumulador 0" sem explicação.

A classificação trabalha sobre o CFOP já normalizado para a ótica de entrada
(1xxx/2xxx), nunca sobre o CFOP bruto do emitente — misturar as duas óticas é
causa raiz de vários erros de escrituração.
"""

import re

# Naturezas reconhecidas (mantidas em sincronia com fiscal_errors.NATUREZAS_FISCAIS).
COMPRA_COMERCIALIZACAO = "compra_comercializacao"
COMPRA_ST = "compra_st"
USO_CONSUMO = "uso_consumo"
ATIVO_IMOBILIZADO = "ativo_imobilizado"
TRANSFERENCIA = "transferencia"
DEVOLUCAO = "devolucao"
REMESSA_RETORNO = "remessa_retorno"
INDUSTRIALIZACAO = "industrializacao"
BONIFICACAO = "bonificacao"
COMBUSTIVEL = "combustivel"
SERVICO_TOMADO = "servico_tomado"
SEM_TRATAMENTO_AUTOMATICO = "operacao_sem_tratamento_automatico"

# Mapa CFOP de entrada (normalizado) -> natureza fiscal.
# Baseado na tabela oficial de CFOPs (Ajuste SINIEF 07/01) e no levantamento
# de auditoria fornecido pelo contador responsável.
_MAPA_CFOP_NATUREZA: dict[str, str] = {
    # Compra para comercialização.
    "1101": COMPRA_COMERCIALIZACAO,
    "2101": COMPRA_COMERCIALIZACAO,
    "1102": COMPRA_COMERCIALIZACAO,
    "2102": COMPRA_COMERCIALIZACAO,
    "1113": COMPRA_COMERCIALIZACAO,
    "2113": COMPRA_COMERCIALIZACAO,

    # Compra sem trânsito físico (entrega futura / triangulação) — mesma
    # natureza econômica de industrialização/comercialização.
    "1105": INDUSTRIALIZACAO,
    "2105": INDUSTRIALIZACAO,
    "1106": COMPRA_COMERCIALIZACAO,
    "2106": COMPRA_COMERCIALIZACAO,

    # Compra de mercadoria sujeita à Substituição Tributária.
    "1401": COMPRA_ST,
    "2401": COMPRA_ST,
    "1403": COMPRA_ST,
    "2403": COMPRA_ST,

    # Compra para uso/consumo cuja mercadoria já está sujeita a ST recolhida.
    "1409": USO_CONSUMO,
    "2409": USO_CONSUMO,

    # Uso e consumo / despesa (não geram crédito de ICMS pela regra geral).
    "1556": USO_CONSUMO,
    "2556": USO_CONSUMO,
    "1407": USO_CONSUMO,
    "2407": USO_CONSUMO,

    # Ativo imobilizado.
    "1551": ATIVO_IMOBILIZADO,
    "2551": ATIVO_IMOBILIZADO,
    "1552": ATIVO_IMOBILIZADO,
    "2552": ATIVO_IMOBILIZADO,

    # Combustíveis e lubrificantes.
    "1653": COMBUSTIVEL,
    "2653": COMBUSTIVEL,
    "1660": COMBUSTIVEL,
    "2660": COMBUSTIVEL,

    # Transferências entre estabelecimentos do mesmo titular.
    "1151": TRANSFERENCIA,
    "2151": TRANSFERENCIA,
    "1152": TRANSFERENCIA,
    "2152": TRANSFERENCIA,
    "1153": TRANSFERENCIA,
    "2153": TRANSFERENCIA,

    # Devoluções.
    "1201": DEVOLUCAO,
    "2201": DEVOLUCAO,
    "1202": DEVOLUCAO,
    "2202": DEVOLUCAO,
    "1203": DEVOLUCAO,
    "2203": DEVOLUCAO,
    "1204": DEVOLUCAO,
    "2204": DEVOLUCAO,
    "1208": DEVOLUCAO,
    "2208": DEVOLUCAO,
    "1209": DEVOLUCAO,
    "2209": DEVOLUCAO,
    "1410": DEVOLUCAO,
    "2410": DEVOLUCAO,
    "1411": DEVOLUCAO,
    "2411": DEVOLUCAO,
    "1503": DEVOLUCAO,
    "2503": DEVOLUCAO,
    "1504": DEVOLUCAO,
    "2504": DEVOLUCAO,
    "1553": DEVOLUCAO,
    "2553": DEVOLUCAO,
    "1661": DEVOLUCAO,
    "2661": DEVOLUCAO,
    "1662": DEVOLUCAO,
    "2662": DEVOLUCAO,
    "1918": DEVOLUCAO,
    "2918": DEVOLUCAO,
    "1919": DEVOLUCAO,
    "2919": DEVOLUCAO,

    # Bonificação, doação ou brinde (explicitamente citado na auditoria).
    "1910": BONIFICACAO,
    "2910": BONIFICACAO,

    # Retorno/remessa de industrialização por conta de terceiros.
    "1124": INDUSTRIALIZACAO,
    "2124": INDUSTRIALIZACAO,
    "1125": INDUSTRIALIZACAO,
    "2125": INDUSTRIALIZACAO,

    # Serviço de transporte/comunicação tomado (não é NF-e modelo 55 de
    # mercadoria; mantido apenas para não cair em "sem tratamento").
    "1933": SERVICO_TOMADO,
    "2933": SERVICO_TOMADO,

    # Ajustes técnicos / ECF / diferencial de alíquota / catch-all — não
    # recebem tratamento automático: pendência explícita para o contador.
    "1929": SEM_TRATAMENTO_AUTOMATICO,
    "2929": SEM_TRATAMENTO_AUTOMATICO,
    "1949": SEM_TRATAMENTO_AUTOMATICO,
    "2949": SEM_TRATAMENTO_AUTOMATICO,
}

# Faixa 1901-1917 / 2901-2917: remessas e retornos diversos, exceto os
# códigos já classificados explicitamente acima (bonificação, ajustes etc.).
for _num in range(901, 918):
    for _prefixo in ("1", "2"):
        _cfop = f"{_prefixo}{_num}"
        _MAPA_CFOP_NATUREZA.setdefault(_cfop, REMESSA_RETORNO)


def _normalizar_cfop(valor: str) -> str:
    return re.sub(r"\D", "", str(valor or ""))


def classificar_natureza(cfop_entrada: str) -> str:
    """Classifica a natureza fiscal a partir do CFOP de entrada normalizado.

    Recebe sempre o CFOP na ótica de ENTRADA (1xxx/2xxx). CFOPs não mapeados
    recebem a natureza `operacao_sem_tratamento_automatico`, que exige
    parametrização/revisão do contador em vez de acumulador 0 silencioso.
    """
    cfop = _normalizar_cfop(cfop_entrada)
    return _MAPA_CFOP_NATUREZA.get(cfop, SEM_TRATAMENTO_AUTOMATICO)
