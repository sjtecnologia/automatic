"""
Gerador do arquivo TXT no formato "Leiaute Domínio (Excel) 2.0"
para importação de Notas Fiscais de Entradas.

Especificações do layout (extraídas do XML do conjunto de dados):
  - Separador de campos : ;
  - Separador decimal   : ,
  - Delimitador de char : "
  - Agrupamento de notas: Sim (uma linha por item; Domínio agrupa pela NF)
  - Campos             : 33 por linha
"""

from typing import List
from .nfe_parser import NotaFiscal, ItemNFe, cfop_para_entrada
from .rules_engine import RulesEngine

# ---------------------------------------------------------------------------
# Cabeçalho (nomes dos campos na ordem do layout)
# ---------------------------------------------------------------------------
CABECALHO = (
    '"CPF/CNPJ";"Razao Social";"UF";"Municipio";"Endereco";'
    "Numero Documento;"
    '"Serie";"Data";Situacao;Acumulador;CFOP;'
    "Valor Servicos;Valor Descontos;Valor Contabil;"
    "Base de Calculo ICMS;Aliquota ICMS;Valor ICMS;Outras ICMS;Isentas ICMS;"
    "Base de Calculo IPI;Aliquota IPI;Valor IPI;Outras IPI;Isentas IPI;"
    '"Codigo do Item";Quantidade;Valor Unitario;'
    "CST PIS/COFINS;Base de Calculo PIS/COFINS;Aliquota PIS;Valor PIS;"
    "Aliquota COFINS;Valor COFINS"
)


# ---------------------------------------------------------------------------
# Formatadores de campo
# ---------------------------------------------------------------------------

def _c(value) -> str:
    """Campo caractere: envolto em aspas duplas; aspas internas escapadas."""
    text = str(value) if value is not None else ""
    text = text.replace('"', '""')
    return f'"{text}"'


def _n(value) -> str:
    """Campo numérico inteiro: sem aspas."""
    try:
        return str(int(value))
    except (ValueError, TypeError):
        return "0"


def _r(value: float, decimais: int = 2) -> str:
    """Campo real: vírgula como separador decimal, sem aspas."""
    try:
        return f"{float(value):.{decimais}f}".replace(".", ",")
    except (ValueError, TypeError):
        return ("0" + "," + "0" * decimais)


def _d(dt) -> str:
    """Campo data: DD/MM/YYYY entre aspas."""
    try:
        return f'"{dt.strftime("%d/%m/%Y")}"'
    except Exception:
        return '""'


# ---------------------------------------------------------------------------
# Geração de linha de dados
# ---------------------------------------------------------------------------

def _linha(nf: NotaFiscal, item: ItemNFe, acumulador: int) -> str:
    """
    Gera uma linha do TXT representando UM item de uma NF-e.

    Valor Contábil = vProd - vDesc  (valor líquido do item)
    Valor Serviços = 0 para NF-e modelo 55 (mercadorias)
    """
    v_contabil  = item.v_prod - item.v_desc
    v_servicos  = 0.0
    v_descontos = item.v_desc

    campos = [
        _c(nf.cnpj_emit),               # 1  CPF/CNPJ
        _c(nf.razao_social_emit),        # 2  Razão Social
        _c(nf.uf_emit),                  # 3  UF
        _c(nf.municipio_emit),           # 4  Município
        _c(nf.endereco_emit),            # 5  Endereço
        _n(nf.n_nf),                     # 6  Número Documento  (sem aspas, tipo G)
        _c(nf.serie),                    # 7  Série
        _d(nf.data_emissao),             # 8  Data
        _n(nf.situacao),                 # 9  Situação
        _n(acumulador),                  # 10 Acumulador  ← campo-chave
        _n(cfop_para_entrada(item.cfop, acumulador)),# 11 CFOP classificado na ótica de entrada
        _r(v_servicos),                  # 12 Valor Serviços
        _r(v_descontos),                 # 13 Valor Descontos
        _r(v_contabil),                  # 14 Valor Contábil
        _r(item.v_bc_icms),              # 15 Base de Cálculo ICMS
        _r(item.p_icms),                 # 16 Alíquota ICMS
        _r(item.v_icms),                 # 17 Valor ICMS
        _r(item.v_outras_icms),          # 18 Outras ICMS
        _r(item.v_isentas_icms),         # 19 Isentas ICMS
        _r(item.v_bc_ipi),               # 20 Base de Cálculo IPI
        _r(item.p_ipi),                  # 21 Alíquota IPI
        _r(item.v_ipi),                  # 22 Valor IPI
        _r(item.v_outras_ipi),           # 23 Outras IPI
        _r(item.v_isentas_ipi),          # 24 Isentas IPI
        _c(item.c_prod),                 # 25 Código do Item
        _r(item.q_com),                  # 26 Quantidade
        _r(item.v_un_com),               # 27 Valor Unitário
        _n(item.cst_pis_cofins),         # 28 CST PIS/COFINS
        _r(item.v_bc_pis_cofins),        # 29 Base de Cálculo PIS/COFINS
        _r(item.p_pis),                  # 30 Alíquota PIS
        _r(item.v_pis),                  # 31 Valor PIS
        _r(item.p_cofins),               # 32 Alíquota COFINS
        _r(item.v_cofins),               # 33 Valor COFINS
    ]

    return ";".join(campos)


# ---------------------------------------------------------------------------
# Função principal
# ---------------------------------------------------------------------------

def gerar_txt(
    notas: List[NotaFiscal],
    rules_engine: RulesEngine,
    output_path: str,
    encoding: str = "cp1252",
    incluir_cabecalho: bool = True,
    verbose: bool = False,
) -> dict:
    """
    Gera o arquivo TXT no formato Domínio a partir de uma lista de NF-e.

    Retorna um dicionário com estatísticas do processamento.
    """
    linhas = []
    if incluir_cabecalho:
        linhas.append(CABECALHO)

    stats = {
        "notas_processadas": 0,
        "itens_gerados": 0,
        "notas_canceladas": 0,
        "alertas": [],          # itens com acumulador padrão (possível não configurado)
    }

    for nf in notas:
        if nf.situacao == 2:
            stats["notas_canceladas"] += 1
            if verbose:
                print(f"  [CANCELADA] NF {nf.n_nf} – {nf.razao_social_emit}")

        for item in nf.itens:
            acumulador, motivo = rules_engine.explain_accumulator(nf, item)

            # Quando existir ajuste manual aprovado para o item, ele prevalece
            # na geracao do TXT desta execucao.
            acumulador_forcado = getattr(item, "acumulador_forcado", None)
            if acumulador_forcado is not None:
                try:
                    acumulador = int(acumulador_forcado)
                    motivo_forcado = str(getattr(item, "motivo_forcado", "")).strip()
                    motivo = f"[Ajuste manual] {motivo_forcado}".strip()
                except Exception:
                    pass
            else:
                acumulador_sugerido = getattr(item, "acumulador_sugerido", None)
                if acumulador_sugerido is not None:
                    try:
                        acumulador = int(acumulador_sugerido)
                        motivo = str(getattr(item, "motivo_sugerido", "Classificação automática validada"))
                    except Exception:
                        pass

            if verbose:
                status_str = "CANCELADA" if nf.situacao == 2 else "OK"
                print(
                    f"  [{status_str}] NF {nf.n_nf:>6} "
                    f"Item {item.n_item:>2} "
                    f"CFOP:{item.cfop} NCM:{item.ncm} "
                    f"→ Acum {acumulador:>3}  {motivo}"
                )

            if "Padrão" in motivo:
                stats["alertas"].append(
                    f"NF {nf.n_nf} Item {item.n_item} "
                    f"(CNPJ:{nf.cnpj_emit} CFOP:{item.cfop} NCM:{item.ncm}) "
                    f"→ acumulador padrão ({acumulador})"
                )

            linhas.append(_linha(nf, item, acumulador))
            stats["itens_gerados"] += 1

        stats["notas_processadas"] += 1

    # Windows CRLF, encoding Domínio
    conteudo = "\r\n".join(linhas) + "\r\n"

    with open(output_path, "w", encoding=encoding, errors="replace") as fh:
        fh.write(conteudo)

    return stats
