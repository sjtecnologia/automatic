"""
Códigos de erro/pendência fiscal padronizados usados pelos validadores
(catálogo de acumuladores, matriz CFOP x acumulador, transferências e
elegibilidade de documento).

Estes códigos são retornados às telas de prévia/revisão e nunca devem ser
substituídos por um acumulador genérico: o item permanece pendente até
revisão humana.
"""

ACUMULADOR_INEXISTENTE = "ACUMULADOR_INEXISTENTE"
ACUMULADOR_INATIVO = "ACUMULADOR_INATIVO"
ACUMULADOR_INVALIDO = "ACUMULADOR_INVALIDO"
CFOP_INCOMPATIVEL_COM_ACUMULADOR = "CFOP_INCOMPATIVEL_COM_ACUMULADOR"
TRANSFERENCIA_SEM_REGRA = "TRANSFERENCIA_SEM_REGRA"
FINALIDADE_OBRIGATORIA = "FINALIDADE_OBRIGATORIA"
CONFLITO_DE_REGRAS = "CONFLITO_DE_REGRAS"
DOCUMENTO_FORA_DO_ESCOPO = "DOCUMENTO_FORA_DO_ESCOPO"

# Tipos de acumulador previstos no cadastro oficial.
TIPOS_ACUMULADOR = {
    "mercadoria",
    "ST",
    "despesa",
    "uso_consumo",
    "ativo",
    "transferencia",
    "servico_tomado",
}

# Naturezas fiscais previstas na classificação de item (etapa anterior à
# escolha do acumulador).
NATUREZAS_FISCAIS = {
    "compra_comercializacao",
    "compra_st",
    "uso_consumo",
    "ativo_imobilizado",
    "transferencia",
    "devolucao",
    "remessa_retorno",
    "industrializacao",
    "bonificacao",
    "combustivel",
    "servico_tomado",
    "operacao_sem_tratamento_automatico",
}


class FiscalValidationError(Exception):
    """Erro de validação fiscal com código padronizado e mensagem clara."""

    def __init__(self, codigo: str, mensagem: str):
        if codigo not in {
            ACUMULADOR_INEXISTENTE,
            ACUMULADOR_INATIVO,
            ACUMULADOR_INVALIDO,
            CFOP_INCOMPATIVEL_COM_ACUMULADOR,
            TRANSFERENCIA_SEM_REGRA,
            FINALIDADE_OBRIGATORIA,
            CONFLITO_DE_REGRAS,
            DOCUMENTO_FORA_DO_ESCOPO,
        }:
            raise ValueError(f"Código de erro fiscal desconhecido: {codigo!r}")
        self.codigo = codigo
        self.mensagem = mensagem
        super().__init__(f"[{codigo}] {mensagem}")
