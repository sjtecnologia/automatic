"""
Validador de compatibilidade CFOP x acumulador.

Executado na importação, na sugestão (IA/heurística), na revisão manual e
antes de gerar o TXT. Nunca substitui uma divergência por um código
genérico: o item permanece pendente até revisão humana.
"""

import re
from dataclasses import dataclass
from typing import Optional

from . import acumuladores_catalog
from .fiscal_errors import (
    CFOP_INCOMPATIVEL_COM_ACUMULADOR,
    FINALIDADE_OBRIGATORIA,
)
from .natureza_fiscal import ATIVO_IMOBILIZADO, SERVICO_TOMADO, TRANSFERENCIA


def _normalizar_cfop(valor: str) -> str:
    return re.sub(r"\D", "", str(valor or ""))


# Matriz mínima de compatibilidade explicitamente exigida pelo contador.
# `tipos_aceitos`: tipos de acumulador (tabela oficial) compatíveis com o CFOP.
# `proibidos`: acumuladores especificamente proibidos (mesmo que do tipo certo).
_MATRIZ: dict[str, dict] = {
    "1102": {"tipos_aceitos": {"mercadoria"}, "recomendados": {1151}},
    "2102": {"tipos_aceitos": {"mercadoria"}, "recomendados": {1152}},
    "1403": {"tipos_aceitos": {"ST"}, "recomendados": {1402}},
    "2403": {"tipos_aceitos": {"ST"}, "recomendados": {1402}},
    "1653": {"tipos_aceitos": {"uso_consumo", "despesa"}, "recomendados": {1603}, "proibidos": {1602}},
    "2653": {"tipos_aceitos": {"uso_consumo", "despesa"}, "recomendados": {1603}, "proibidos": {1602}},
    "1551": {"tipos_aceitos": {"ativo"}},
    "2551": {"tipos_aceitos": {"ativo"}},
    "1407": {"tipos_aceitos": {"despesa", "uso_consumo", "ativo"}, "exige_finalidade": True},
    "1556": {"tipos_aceitos": {"despesa", "uso_consumo", "ativo"}, "exige_finalidade": True},
    "2407": {"tipos_aceitos": {"despesa", "uso_consumo", "ativo"}, "exige_finalidade": True},
    "2556": {"tipos_aceitos": {"despesa", "uso_consumo", "ativo"}, "exige_finalidade": True},
}

_FINALIDADE_POR_TIPO = {
    "despesa": {"despesa", "consumo"},
    "uso_consumo": {"despesa", "consumo", "uso_consumo"},
    "ativo": {"ativo"},
}


@dataclass
class ResultadoValidacaoCompatibilidade:
    ok: bool
    codigo_erro: Optional[str] = None
    mensagem: str = "Compatível"


def validar_compatibilidade(
    cfop_entrada: str,
    acumulador: int,
    *,
    natureza: str = "",
    finalidade: str = "",
    excecao_aprovada: bool = False,
    motivo_excecao: str = "",
) -> ResultadoValidacaoCompatibilidade:
    """Valida se `acumulador` pode ser usado com `cfop_entrada`.

    `excecao_aprovada` permite registrar exceções explicitamente justificadas
    (aprovadas e auditadas pelo contador) sem bloquear o fluxo.
    """
    ok, codigo_erro, mensagem = acumuladores_catalog.validar_acumulador(acumulador)
    if not ok:
        return ResultadoValidacaoCompatibilidade(False, codigo_erro, mensagem)

    tipo_acumulador = acumuladores_catalog.tipo_de(acumulador) or ""
    cfop = _normalizar_cfop(cfop_entrada)

    # Acumulador de transferência só pode ser usado em operação de transferência.
    if tipo_acumulador == "transferencia" and natureza and natureza != TRANSFERENCIA:
        return ResultadoValidacaoCompatibilidade(
            False,
            CFOP_INCOMPATIVEL_COM_ACUMULADOR,
            f"Acumulador {acumulador} é de transferência e não pode ser usado fora de operação de transferência "
            f"(natureza identificada: {natureza or 'desconhecida'}).",
        )

    # Acumulador de serviço tomado só pode ser usado em operação de serviço.
    if tipo_acumulador == "servico_tomado" and natureza and natureza != SERVICO_TOMADO:
        return ResultadoValidacaoCompatibilidade(
            False,
            CFOP_INCOMPATIVEL_COM_ACUMULADOR,
            f"Acumulador {acumulador} é de serviço tomado e não pode ser usado fora de operação de serviço "
            f"(natureza identificada: {natureza or 'desconhecida'}).",
        )

    # A planilha oficial restringe cada CFOP ao seu bloco de acumuladores.
    if not excecao_aprovada:
        permitido, msg_planilha = acumuladores_catalog.acumulador_permitido_para_cfop(acumulador, cfop)
        if not permitido:
            return ResultadoValidacaoCompatibilidade(
                False, CFOP_INCOMPATIVEL_COM_ACUMULADOR, msg_planilha
            )

    regra = _MATRIZ.get(cfop)
    if not regra:
        return ResultadoValidacaoCompatibilidade(True)

    proibidos = regra.get("proibidos", set())
    if acumulador in proibidos and not excecao_aprovada:
        return ResultadoValidacaoCompatibilidade(
            False,
            CFOP_INCOMPATIVEL_COM_ACUMULADOR,
            f"Acumulador {acumulador} não pode ser usado com CFOP {cfop}: código removido/corrigido pela auditoria fiscal.",
        )

    tipos_aceitos = regra.get("tipos_aceitos", set())
    if tipos_aceitos and tipo_acumulador not in tipos_aceitos and not excecao_aprovada:
        return ResultadoValidacaoCompatibilidade(
            False,
            CFOP_INCOMPATIVEL_COM_ACUMULADOR,
            f"CFOP {cfop} exige acumulador do tipo {sorted(tipos_aceitos)}, "
            f"mas o acumulador {acumulador} é do tipo '{tipo_acumulador}'.",
        )

    recomendados = regra.get("recomendados")
    if recomendados and acumulador not in recomendados and not excecao_aprovada:
        return ResultadoValidacaoCompatibilidade(
            False,
            CFOP_INCOMPATIVEL_COM_ACUMULADOR,
            f"CFOP {cfop} aceita por padrão o(s) acumulador(es) {sorted(recomendados)}. "
            f"O acumulador {acumulador} exige exceção explícita aprovada e justificada.",
        )

    if regra.get("exige_finalidade") and not excecao_aprovada:
        if not finalidade:
            return ResultadoValidacaoCompatibilidade(
                False,
                FINALIDADE_OBRIGATORIA,
                f"CFOP {cfop} exige a finalidade real do item (despesa, uso e consumo ou ativo) "
                "para validar o acumulador aplicado.",
            )
        finalidades_ok = _FINALIDADE_POR_TIPO.get(tipo_acumulador, set())
        if finalidades_ok and finalidade not in finalidades_ok:
            return ResultadoValidacaoCompatibilidade(
                False,
                CFOP_INCOMPATIVEL_COM_ACUMULADOR,
                f"Finalidade '{finalidade}' não é compatível com acumulador do tipo '{tipo_acumulador}' "
                f"para o CFOP {cfop}.",
            )

    return ResultadoValidacaoCompatibilidade(True)
