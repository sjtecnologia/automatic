"""
Parser de NF-e XML (Modelo 55) para o sistema de integração com Domínio Sistemas.
"""

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional

NFE_NS = "http://www.portalfiscal.inf.br/nfe"
_NS_PREFIX = f"{{{NFE_NS}}}"


def _tag(name: str) -> str:
    return f"{_NS_PREFIX}{name}"


def _find(elem, tag: str):
    """Busca elemento com ou sem namespace."""
    result = elem.find(_tag(tag))
    if result is None:
        result = elem.find(tag)
    return result


def _findtext(elem, tag: str, default: str = "") -> str:
    """Retorna texto do elemento, com ou sem namespace."""
    node = _find(elem, tag)
    if node is not None and node.text:
        return node.text.strip()
    return default


def _float(text, default: float = 0.0) -> float:
    """Converte texto para float, aceita vírgula como separador decimal."""
    try:
        return float(str(text).replace(",", ".").strip())
    except (ValueError, TypeError):
        return default


_ACUMULADORES_USO_CONSUMO = {
    1512, 2113, 2115, 2116, 2121, 2122, 2137, 2138, 2139,
    2140, 2141, 2142, 2143, 3033, 3034, 3045, 3048, 3050,
}


def _acumuladores_por_finalidade() -> tuple[set[int], set[int]]:
    """(uso/consumo, ativo) a partir do catálogo oficial, somados à lista fixa."""
    from . import acumuladores_catalog

    uso_consumo = set(_ACUMULADORES_USO_CONSUMO)
    ativo: set[int] = set()
    for codigo, entry in acumuladores_catalog.carregar_catalogo().items():
        if not entry.get("ativo", True) or codigo in {1602, 1603}:
            continue
        if "despesas_ativo" not in acumuladores_catalog.grupos_do_acumulador(codigo):
            continue
        if entry.get("tipo") in {"despesa", "uso_consumo"}:
            uso_consumo.add(codigo)
        elif entry.get("tipo") == "ativo":
            ativo.add(codigo)
    return uso_consumo, ativo

_CFOPS_VENDA_NORMAL_INTERNA = {"5101", "5102", "5104", "5106", "1101", "1102"}
_CFOPS_VENDA_NORMAL_INTERESTADUAL = {"6101", "6102", "6104", "6106", "2101", "2102"}
_CFOPS_VENDA_ST_INTERNA = {"5401", "5403", "5405", "1403", "1407"}
_CFOPS_VENDA_ST_INTERESTADUAL = {"6401", "6403", "6404", "6405", "2403", "2407"}


def cfop_para_entrada(cfop: str, acumulador: int | str | None = None) -> str:
    """Converte o CFOP do emitente para a ótica de entrada do destinatário.

    A política adotada pelo projeto é o espelhamento automático solicitado:
    operações internas 5xxx tornam-se 1xxx e interestaduais 6xxx tornam-se
    2xxx. Outros códigos são preservados.

    Quando há um acumulador classificado, ele também orienta a finalidade da
    entrada. Isso evita que uma venda 5.101 do fornecedor seja escriturada como
    matéria-prima quando o destinatário a classificou como uso e consumo.
    """
    valor = re.sub(r"\D", "", str(cfop or ""))
    if len(valor) == 4 and valor[0] in {"5", "6"}:
        entrada = ("1" if valor[0] == "5" else "2") + valor[1:]
    else:
        entrada = valor

    try:
        acumulador_num = int(acumulador) if acumulador is not None else None
    except (TypeError, ValueError):
        acumulador_num = None

    # Compras para comercialização, de acordo com a tabela de acumuladores.
    if acumulador_num == 1151 and valor in _CFOPS_VENDA_NORMAL_INTERNA:
        return "1102"
    if acumulador_num == 1152 and valor in _CFOPS_VENDA_NORMAL_INTERESTADUAL:
        return "2102"
    if acumulador_num == 1402:
        if valor in _CFOPS_VENDA_ST_INTERNA:
            return "1403"
        if valor in _CFOPS_VENDA_ST_INTERESTADUAL:
            return "2403"

    # Despesas e materiais de uso/consumo: normal ou sujeitos a ST.
    uso_consumo, ativo = _acumuladores_por_finalidade()
    if acumulador_num in uso_consumo:
        if valor in _CFOPS_VENDA_NORMAL_INTERNA:
            return "1556"
        if valor in _CFOPS_VENDA_NORMAL_INTERESTADUAL:
            return "2556"
        if valor in _CFOPS_VENDA_ST_INTERNA:
            return "1407"
        if valor in _CFOPS_VENDA_ST_INTERESTADUAL:
            return "2407"

    # Bens do ativo imobilizado (1.551/2.551), com ou sem ST.
    if acumulador_num in ativo:
        if valor in _CFOPS_VENDA_NORMAL_INTERNA | _CFOPS_VENDA_ST_INTERNA:
            return "1551"
        if valor in _CFOPS_VENDA_NORMAL_INTERESTADUAL | _CFOPS_VENDA_ST_INTERESTADUAL:
            return "2551"

    # Combustível adquirido para consumo/frota.
    if acumulador_num in {1602, 1603}:
        if valor in {"5656", "1653"}:
            return "1653"
        if valor in {"6656", "2653"}:
            return "2653"

    return entrada


def read_nfe_event(filepath: str) -> dict | None:
    """Lê metadados de evento de NF-e sem tratá-lo como uma nota fiscal.

    Retorna ``None`` para documentos que não são eventos. O campo ``cancelado``
    somente é verdadeiro quando o evento de cancelamento foi autorizado.
    """
    try:
        root = ET.parse(filepath).getroot()
    except ET.ParseError:
        return None

    root_tag = root.tag.split("}")[-1] if "}" in root.tag else root.tag
    if root_tag not in {"procEventoNFe", "evento", "resEvento"}:
        return None

    inf_evento = root.find(f".//{_tag('infEvento')}")
    if inf_evento is None:
        inf_evento = root.find(".//infEvento")
    if inf_evento is None:
        return {"evento": True, "tipo": "", "chave": "", "cstat": "", "cancelado": False}

    tipo = _findtext(inf_evento, "tpEvento")
    chave = re.sub(r"\D", "", _findtext(inf_evento, "chNFe"))
    cstat = ""
    ret_evento = root.find(f".//{_tag('retEvento')}")
    if ret_evento is None:
        ret_evento = root.find(".//retEvento")
    if ret_evento is not None:
        inf_ret = _find(ret_evento, "infEvento")
        if inf_ret is not None:
            cstat = _findtext(inf_ret, "cStat")
    if not cstat:
        cstat = _findtext(inf_evento, "cStat")

    return {
        "evento": True,
        "tipo": tipo,
        "chave": chave,
        "cstat": cstat,
        "cancelado": tipo == "110111" and cstat in {"135", "136", "151", "155"},
    }


@dataclass
class ItemNFe:
    """Representa um item (det) de uma NF-e."""
    n_item: int
    c_prod: str          # Código do produto (cProd)
    x_prod: str          # Descrição do produto
    ncm: str             # NCM
    cfop: str            # CFOP
    u_com: str           # Unidade comercial
    q_com: float         # Quantidade
    v_un_com: float      # Valor unitário
    v_prod: float        # Valor bruto do produto
    v_desc: float        # Valor de desconto do item

    # ICMS
    cst_icms: str
    v_bc_icms: float
    p_icms: float
    v_icms: float
    v_outras_icms: float
    v_isentas_icms: float

    # IPI
    cst_ipi: str
    v_bc_ipi: float
    p_ipi: float
    v_ipi: float
    v_outras_ipi: float
    v_isentas_ipi: float

    # PIS / COFINS
    cst_pis_cofins: str
    v_bc_pis_cofins: float
    p_pis: float
    v_pis: float
    p_cofins: float
    v_cofins: float


@dataclass
class NotaFiscal:
    """Representa uma NF-e completa."""
    # Emitente (= fornecedor para NF de entrada)
    cnpj_emit: str
    razao_social_emit: str
    uf_emit: str
    municipio_emit: str
    endereco_emit: str

    # Destinatário (= cliente/receptor)
    cnpj_dest: str
    razao_social_dest: str

    # Identificação da nota
    n_nf: str
    serie: str
    data_emissao: datetime
    situacao: int        # 0 = Regular, 2 = Cancelada
    chave_acesso: str

    itens: List[ItemNFe] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Funções auxiliares de parsing dos impostos
# ---------------------------------------------------------------------------

def _parse_icms(imposto_elem, v_prod: float):
    """
    Extrai dados de ICMS do elemento <imposto> de um item.
    Retorna: (cst, v_bc, p_icms, v_icms, v_outras, v_isentas)
    """
    icms_parent = _find(imposto_elem, "ICMS")
    if icms_parent is None:
        return ("", 0.0, 0.0, 0.0, 0.0, 0.0)

    for child in icms_parent:
        tag = child.tag.split("}")[-1] if "}" in child.tag else child.tag
        cst = _findtext(child, "CST") or _findtext(child, "CSOSN")

        v_bc   = _float(_findtext(child, "vBC"))
        p_icms = _float(_findtext(child, "pICMS"))
        v_icms = _float(_findtext(child, "vICMS"))

        if tag in ("ICMS00", "ICMS20", "ICMS51", "ICMSSN900"):
            return (cst, v_bc, p_icms, v_icms, 0.0, 0.0)

        elif tag == "ICMS10":
            # Tributada + ST: ICMS normal + parcela ST em "outras"
            return (cst, v_bc, p_icms, v_icms, 0.0, 0.0)

        elif tag == "ICMS70":
            # Redução de BC + ST
            return (cst, v_bc, p_icms, v_icms, 0.0, 0.0)

        elif tag == "ICMS90":
            return (cst, v_bc, p_icms, v_icms, 0.0, 0.0)

        elif tag == "ICMS40":
            # CST 40 = isenta, 41 = não tributada, 50 = suspensão
            if cst == "40":
                return (cst, 0.0, 0.0, 0.0, 0.0, v_prod)
            else:
                return (cst, 0.0, 0.0, 0.0, v_prod, 0.0)

        elif tag in ("ICMS30", "ICMS60"):
            # ST sem débito próprio → outras
            return (cst, 0.0, 0.0, 0.0, v_prod, 0.0)

        # Simples Nacional
        elif tag in ("ICMSSN101", "ICMSSN201"):
            return (cst, 0.0, 0.0, 0.0, 0.0, v_prod)

        elif tag in ("ICMSSN102", "ICMSSN300", "ICMSSN400"):
            return (cst, 0.0, 0.0, 0.0, 0.0, v_prod)

        elif tag in ("ICMSSN202", "ICMSSN203", "ICMSSN500"):
            return (cst, 0.0, 0.0, 0.0, v_prod, 0.0)

        else:
            return (cst, v_bc, p_icms, v_icms, 0.0, 0.0)

    return ("", 0.0, 0.0, 0.0, 0.0, 0.0)


def _parse_ipi(imposto_elem, v_prod: float):
    """
    Extrai dados de IPI do elemento <imposto> de um item.
    Retorna: (cst, v_bc, p_ipi, v_ipi, v_outras, v_isentas)
    """
    ipi_parent = _find(imposto_elem, "IPI")
    if ipi_parent is None:
        return ("", 0.0, 0.0, 0.0, 0.0, 0.0)

    ipi_trib = _find(ipi_parent, "IPITrib")
    if ipi_trib is not None:
        cst   = _findtext(ipi_trib, "CST")
        v_bc  = _float(_findtext(ipi_trib, "vBC"))
        p_ipi = _float(_findtext(ipi_trib, "pIPI"))
        v_ipi = _float(_findtext(ipi_trib, "vIPI"))
        return (cst, v_bc, p_ipi, v_ipi, 0.0, 0.0)

    ipi_nt = _find(ipi_parent, "IPINT")
    if ipi_nt is not None:
        cst = _findtext(ipi_nt, "CST")
        # CST 01-07 = isentas/imunes; 08-09 = não tributadas → outras
        if cst in ("01", "02", "03", "04", "05", "06", "07"):
            return (cst, 0.0, 0.0, 0.0, 0.0, v_prod)
        return (cst, 0.0, 0.0, 0.0, v_prod, 0.0)

    return ("", 0.0, 0.0, 0.0, 0.0, 0.0)


def _parse_pis_cofins(imposto_elem):
    """
    Extrai dados de PIS e COFINS do elemento <imposto> de um item.
    Retorna: (cst, v_bc, p_pis, v_pis, p_cofins, v_cofins)
    """
    cst = ""
    v_bc = 0.0
    p_pis = 0.0
    v_pis = 0.0
    p_cofins = 0.0
    v_cofins = 0.0

    pis_parent = _find(imposto_elem, "PIS")
    if pis_parent is not None:
        for child in pis_parent:
            cst  = _findtext(child, "CST") or cst
            v_bc = _float(_findtext(child, "vBC")) or v_bc
            p_pis = _float(_findtext(child, "pPIS"))
            v_pis = _float(_findtext(child, "vPIS"))
            break

    cofins_parent = _find(imposto_elem, "COFINS")
    if cofins_parent is not None:
        for child in cofins_parent:
            if not cst:
                cst = _findtext(child, "CST")
            if not v_bc:
                v_bc = _float(_findtext(child, "vBC"))
            p_cofins = _float(_findtext(child, "pCOFINS"))
            v_cofins = _float(_findtext(child, "vCOFINS"))
            break

    return (cst, v_bc, p_pis, v_pis, p_cofins, v_cofins)


# ---------------------------------------------------------------------------
# Função principal de parsing
# ---------------------------------------------------------------------------

def parse_nfe_xml(filepath: str) -> NotaFiscal:
    """
    Lê um arquivo XML de NF-e (modelo 55) e retorna um objeto NotaFiscal.
    Suporta os envelopes: nfeProc, NFe direto e procNFe.
    Lança ValueError para XMLs inválidos ou de modelo diferente de 55.
    """
    try:
        tree = ET.parse(filepath)
        root = tree.getroot()
    except ET.ParseError as exc:
        raise ValueError(f"XML mal formado: {exc}") from exc

    root_tag = root.tag.split("}")[-1] if "}" in root.tag else root.tag

    if root_tag in ("nfeProc", "procNFe"):
        nfe_elem = _find(root, "NFe")
    elif root_tag == "NFe":
        nfe_elem = root
    else:
        # Tenta encontrar NFe em qualquer profundidade
        nfe_elem = root.find(f".//{_tag('NFe')}") or root.find(".//NFe")

    if nfe_elem is None:
        raise ValueError("Elemento <NFe> não encontrado no XML")

    inf_nfe = _find(nfe_elem, "infNFe")
    if inf_nfe is None:
        raise ValueError("Elemento <infNFe> não encontrado")

    ide = _find(inf_nfe, "ide")
    if ide is None:
        raise ValueError("Elemento <ide> não encontrado")

    mod = _findtext(ide, "mod")
    if mod != "55":
        raise ValueError(f"Modelo {mod!r} não suportado (esperado: '55')")

    # -----------------------------------------------------------------------
    # Emitente
    # -----------------------------------------------------------------------
    emit = _find(inf_nfe, "emit")
    if emit is None:
        raise ValueError("Elemento <emit> não encontrado")

    cnpj_emit = re.sub(r"\D", "", _findtext(emit, "CNPJ") or _findtext(emit, "CPF"))
    razao_social = _findtext(emit, "xNome") or _findtext(emit, "xFant")

    ender_emit = _find(emit, "enderEmit")
    uf_emit       = _findtext(ender_emit, "UF")       if ender_emit is not None else ""
    municipio_emit = _findtext(ender_emit, "xMun")   if ender_emit is not None else ""
    logradouro    = _findtext(ender_emit, "xLgr")     if ender_emit is not None else ""
    numero        = _findtext(ender_emit, "nro")      if ender_emit is not None else ""
    complemento   = _findtext(ender_emit, "xCpl")     if ender_emit is not None else ""
    bairro        = _findtext(ender_emit, "xBairro")  if ender_emit is not None else ""

    partes_endereco = [p for p in [logradouro, numero, complemento, bairro] if p]
    endereco_emit = ", ".join(partes_endereco)

    # -----------------------------------------------------------------------
    # Destinatário
    # -----------------------------------------------------------------------
    dest = _find(inf_nfe, "dest")
    cnpj_dest = ""
    razao_social_dest = ""
    if dest is not None:
        cnpj_dest = re.sub(r"\D", "", _findtext(dest, "CNPJ") or _findtext(dest, "CPF"))
        razao_social_dest = _findtext(dest, "xNome") or ""

    # -----------------------------------------------------------------------
    # Identificação da nota
    # -----------------------------------------------------------------------
    n_nf  = _findtext(ide, "nNF")
    serie = _findtext(ide, "serie")

    dh_emi = _findtext(ide, "dhEmi") or _findtext(ide, "dEmi")
    try:
        # Formato ISO: 2026-05-18T10:00:00-03:00  ou  2026-05-18
        data_emissao = datetime.fromisoformat(dh_emi[:10])
    except (ValueError, TypeError, IndexError):
        data_emissao = datetime.now()

    chave_acesso = (inf_nfe.get("Id") or "").replace("NFe", "")

    # Verifica cancelamento via protocolo (dentro do nfeProc)
    situacao = 0
    if root_tag in ("nfeProc", "procNFe"):
        prot = root.find(f".//{_tag('infProt')}")
        if prot is None:
            prot = root.find(".//infProt")
        if prot is not None:
            c_stat = _findtext(prot, "cStat")
            if c_stat in ("101", "102", "135", "151", "155", "217"):
                situacao = 2

    # -----------------------------------------------------------------------
    # Itens (det)
    # -----------------------------------------------------------------------
    itens: List[ItemNFe] = []

    det_list = inf_nfe.findall(_tag("det")) or inf_nfe.findall("det")
    for det in det_list:
        prod    = _find(det, "prod")
        imposto = _find(det, "imposto")

        if prod is None:
            continue

        c_prod   = _findtext(prod, "cProd")
        x_prod   = _findtext(prod, "xProd")
        ncm      = _findtext(prod, "NCM")
        cfop     = _findtext(prod, "CFOP")
        u_com    = _findtext(prod, "uCom")
        q_com    = _float(_findtext(prod, "qCom"))
        v_un_com = _float(_findtext(prod, "vUnCom"))
        v_prod   = _float(_findtext(prod, "vProd"))
        v_desc   = _float(_findtext(prod, "vDesc"))
        n_item   = int(det.get("nItem", "0"))

        if imposto is not None:
            cst_icms, v_bc_icms, p_icms, v_icms, v_outras_icms, v_isentas_icms = _parse_icms(imposto, v_prod)
            cst_ipi,  v_bc_ipi,  p_ipi,  v_ipi,  v_outras_ipi,  v_isentas_ipi  = _parse_ipi(imposto, v_prod)
            cst_pc,   v_bc_pc,   p_pis,  v_pis,  p_cofins,      v_cofins        = _parse_pis_cofins(imposto)
        else:
            cst_icms = cst_ipi = cst_pc = ""
            v_bc_icms = p_icms = v_icms = v_outras_icms = v_isentas_icms = 0.0
            v_bc_ipi  = p_ipi  = v_ipi  = v_outras_ipi  = v_isentas_ipi  = 0.0
            v_bc_pc   = p_pis  = v_pis  = p_cofins       = v_cofins       = 0.0

        itens.append(ItemNFe(
            n_item=n_item,
            c_prod=c_prod,
            x_prod=x_prod,
            ncm=ncm,
            cfop=cfop,
            u_com=u_com,
            q_com=q_com,
            v_un_com=v_un_com,
            v_prod=v_prod,
            v_desc=v_desc,
            cst_icms=cst_icms,
            v_bc_icms=v_bc_icms,
            p_icms=p_icms,
            v_icms=v_icms,
            v_outras_icms=v_outras_icms,
            v_isentas_icms=v_isentas_icms,
            cst_ipi=cst_ipi,
            v_bc_ipi=v_bc_ipi,
            p_ipi=p_ipi,
            v_ipi=v_ipi,
            v_outras_ipi=v_outras_ipi,
            v_isentas_ipi=v_isentas_ipi,
            cst_pis_cofins=cst_pc,
            v_bc_pis_cofins=v_bc_pc,
            p_pis=p_pis,
            v_pis=v_pis,
            p_cofins=p_cofins,
            v_cofins=v_cofins,
        ))

    return NotaFiscal(
        cnpj_emit=cnpj_emit,
        razao_social_emit=razao_social,
        uf_emit=uf_emit,
        municipio_emit=municipio_emit,
        endereco_emit=endereco_emit,
        cnpj_dest=cnpj_dest,
        razao_social_dest=razao_social_dest,
        n_nf=n_nf,
        serie=serie,
        data_emissao=data_emissao,
        situacao=situacao,
        chave_acesso=chave_acesso,
        itens=itens,
    )
