"""
Pipeline de avaliação fiscal por item — orquestra, na ordem exigida:
  1. bloqueios e elegibilidade do documento (empresa ativa = destinatário);
  2. classificação de natureza fiscal do item, antes de qualquer acumulador;
  3. transferências: apenas por rota explícita cadastrada (origem->destino);
  4. motor de regras (fornecedor/CFOP/NCM/descrição), com detecção de
     conflito entre regras de mesma prioridade;
  5. validação central do acumulador contra o catálogo oficial;
  6. validação de compatibilidade CFOP x acumulador.

Nunca substitui um item pendente por um código genérico: cada resultado
carrega um `status` ("ok" | "pendente" | "conflito") e, quando aplicável, um
`codigo_erro` padronizado de `fiscal_errors`.
"""

import re
from dataclasses import dataclass, field
from typing import Optional

from . import acumuladores_catalog, transferencias
from .cfop_acumulador_validator import validar_compatibilidade
from .fiscal_errors import (
    CONFLITO_DE_REGRAS,
    DOCUMENTO_FORA_DO_ESCOPO,
    FINALIDADE_OBRIGATORIA,
    FiscalValidationError,
)
from .natureza_fiscal import TRANSFERENCIA, classificar_natureza
from .nfe_parser import ItemNFe, NotaFiscal, cfop_para_entrada
from .rules_engine import RulesEngine


def _only_digits(value: str) -> str:
    return re.sub(r"\D", "", str(value or ""))


@dataclass
class ResultadoAvaliacaoItem:
    acumulador: int
    motivo: str
    natureza: str
    cfop_entrada: str
    status: str  # "ok" | "pendente" | "conflito"
    codigo_erro: Optional[str] = None
    mensagem: str = ""
    candidatos_conflito: list = field(default_factory=list)


def documento_elegivel(nf: NotaFiscal, empresa_cnpj: str) -> tuple[bool, str]:
    """Confirma que o CNPJ da empresa ativa é exatamente o destinatário da NF-e.

    Documento em que a empresa seja emitente (ou não seja o destinatário)
    nunca pode entrar na prévia, no aprendizado ou no TXT.
    """
    empresa = _only_digits(empresa_cnpj)
    emitente = _only_digits(getattr(nf, "cnpj_emit", ""))
    destinatario = _only_digits(getattr(nf, "cnpj_dest", ""))
    if not empresa or destinatario != empresa or emitente == empresa:
        return False, (
            "Documento fora do escopo: a empresa ativa deve ser exatamente o destinatário "
            "da NF-e modelo 55 de entrada (o emitente não pode ser a própria empresa)."
        )
    return True, ""


def avaliar_item(
    nf: NotaFiscal,
    item: ItemNFe,
    engine: RulesEngine,
    empresa_cnpj: str,
    *,
    finalidade: str = "",
    acumulador_sugerido: int | None = None,
    motivo_sugerido: str = "",
) -> ResultadoAvaliacaoItem:
    """Avalia um item de NF-e de entrada e retorna o resultado fiscal completo."""
    elegivel, motivo_inelegivel = documento_elegivel(nf, empresa_cnpj)
    if not elegivel:
        return ResultadoAvaliacaoItem(
            acumulador=0,
            motivo=motivo_inelegivel,
            natureza="",
            cfop_entrada=str(item.cfop),
            status="pendente",
            codigo_erro=DOCUMENTO_FORA_DO_ESCOPO,
            mensagem=motivo_inelegivel,
        )

    cfop_entrada_bruto = cfop_para_entrada(item.cfop, None)
    natureza = classificar_natureza(cfop_entrada_bruto)

    if natureza == TRANSFERENCIA:
        try:
            acumulador, motivo = transferencias.resolver_transferencia(
                empresa_cnpj=empresa_cnpj,
                cnpj_origem=nf.cnpj_emit,
                cnpj_destino=nf.cnpj_dest,
                cfop_entrada=cfop_entrada_bruto,
            )
        except FiscalValidationError as exc:
            return ResultadoAvaliacaoItem(
                acumulador=0,
                motivo=exc.mensagem,
                natureza=natureza,
                cfop_entrada=cfop_entrada_bruto,
                status="pendente",
                codigo_erro=exc.codigo,
                mensagem=exc.mensagem,
            )
        cfop_final = cfop_entrada_bruto
    else:
        acumulador, motivo, conflito, candidatos = engine.explain_accumulator_com_conflito(nf, item)
        if conflito:
            return ResultadoAvaliacaoItem(
                acumulador=0,
                motivo=motivo,
                natureza=natureza,
                cfop_entrada=cfop_entrada_bruto,
                status="conflito",
                codigo_erro=CONFLITO_DE_REGRAS,
                mensagem=motivo,
                candidatos_conflito=candidatos,
            )
        if acumulador_sugerido is not None:
            # Sugestões complementam lacunas, não sobrescrevem regra cadastrada.
            if not str(motivo).startswith("[Padrão]"):
                acumulador_sugerido = None
            else:
                acumulador = int(acumulador_sugerido)
                motivo = str(motivo_sugerido or "[Classificação automática validada]")
        if str(motivo).startswith("[Padrão]"):
            return ResultadoAvaliacaoItem(
                acumulador=0,
                motivo=(
                    "Sem regra contextual aplicável; o acumulador padrão não "
                    "pode ser usado automaticamente. Informe a finalidade "
                    "ou cadastre uma regra aprovada."
                ),
                natureza=natureza,
                cfop_entrada=cfop_entrada_bruto,
                status="pendente",
                codigo_erro=FINALIDADE_OBRIGATORIA,
                mensagem="Classificação pendente por ausência de evidência contextual.",
            )
        cfop_final = cfop_para_entrada(item.cfop, acumulador)

    ok_cat, codigo_cat, msg_cat = acumuladores_catalog.validar_acumulador(acumulador)
    if not ok_cat:
        return ResultadoAvaliacaoItem(
            acumulador=int(acumulador) if str(acumulador).lstrip("-").isdigit() else 0,
            motivo=motivo,
            natureza=natureza,
            cfop_entrada=cfop_final,
            status="pendente",
            codigo_erro=codigo_cat,
            mensagem=msg_cat,
        )

    compat = validar_compatibilidade(cfop_final, acumulador, natureza=natureza, finalidade=finalidade)
    if not compat.ok:
        return ResultadoAvaliacaoItem(
            acumulador=int(acumulador),
            motivo=motivo,
            natureza=natureza,
            cfop_entrada=cfop_final,
            status="pendente",
            codigo_erro=compat.codigo_erro,
            mensagem=compat.mensagem,
        )

    return ResultadoAvaliacaoItem(
        acumulador=int(acumulador),
        motivo=motivo,
        natureza=natureza,
        cfop_entrada=cfop_final,
        status="ok",
        mensagem="Item validado.",
    )
