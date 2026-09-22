"""
Módulo para download de NF-e via SEFAZ – NFeDistribuiçãoDFe (Distribuição de DF-e).

Serviço: distDFeInt
Operação: Consulta por NSU sequencial (ultNSU) usando o CNPJ do interessado.

Referências:
  https://www.nfe.fazenda.gov.br/portal/webServices.aspx
  NT 2014.002 – Distribuição de DF-e

Requisitos:
  pip install requests cryptography
"""

import base64
import gzip
import logging
import os
import re
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constantes
# ---------------------------------------------------------------------------

NFE_NS  = "http://www.portalfiscal.inf.br/nfe"
DIST_NS = "http://www.portalfiscal.inf.br/nfe/wsdl/NFeDistribuicaoDFe"


def _validar_nfe_entrada(xml_bytes: bytes, cnpj_cliente: str) -> bool:
    """
    Valida se o XML é uma NF-e de ENTRADA onde o cliente é o DESTINATÁRIO.
    
    Retorna True se:
      - É NF-e modelo 55
      - Cliente é destinatário (cnpj_dest)
      - Cliente NÃO é emitente (cnpj_emit)
    
    Retorna False caso contrário (saída, resume, evento, etc).
    """
    import re as re_module
    cnpj_cliente = re_module.sub(r"\D", "", str(cnpj_cliente or ""))
    
    try:
        root = ET.fromstring(xml_bytes)
        _t = f"{{{NFE_NS}}}"
        
        # Busca elemento infNFe (NF-e)
        inf_nfe = root.find(f".//{_t}infNFe")
        if inf_nfe is None:
            return False  # Não é NF-e (pode ser evento, resumo, etc)
        
        # Verifica se é modelo 55
        ide = root.find(f".//{_t}ide")
        if ide is None:
            return False
        mod_elem = ide.find(f"{_t}mod")
        if mod_elem is None or mod_elem.text != "55":
            return False  # Não é modelo 55
        
        # Extrai CNPJ do emitente
        emit = root.find(f".//{_t}emit")
        if emit is None:
            return False
        cnpj_emit_elem = emit.find(f"{_t}CNPJ")
        if cnpj_emit_elem is None:
            cnpj_emit_elem = emit.find(f"{_t}CPF")
        cnpj_emit = re_module.sub(r"\D", "", cnpj_emit_elem.text) if cnpj_emit_elem is not None else ""
        
        # Extrai CNPJ do destinatário
        dest = root.find(f".//{_t}dest")
        if dest is None:
            return False  # NF-e sem destinatário
        cnpj_dest_elem = dest.find(f"{_t}CNPJ")
        if cnpj_dest_elem is None:
            cnpj_dest_elem = dest.find(f"{_t}CPF")
        cnpj_dest = re_module.sub(r"\D", "", cnpj_dest_elem.text) if cnpj_dest_elem is not None else ""
        
        # Valida se cliente é destinatário e não é emitente
        eh_entrada = (cnpj_dest == cnpj_cliente) and (cnpj_emit != cnpj_cliente)
        return eh_entrada
        
    except ET.ParseError:
        return False
    except Exception:
        return False


def _validar_evento_cancelamento(xml_bytes: bytes) -> bool:
    """Aceita somente evento de cancelamento autorizado pela SEFAZ."""
    try:
        root = ET.fromstring(xml_bytes)
        _t = f"{{{NFE_NS}}}"
        tipo = root.find(f".//{_t}tpEvento")
        cstat = root.find(f".//{_t}retEvento/{_t}infEvento/{_t}cStat")
        return bool(
            tipo is not None
            and (tipo.text or "").strip() == "110111"
            and cstat is not None
            and (cstat.text or "").strip() in {"135", "136", "151", "155"}
        )
    except (ET.ParseError, AttributeError):
        return False

# Endpoints SEFAZ Nacional
SEFAZ_URL = {
    "1": "https://www1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx",
    "2": "https://hom1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx",
}

# cUF por sigla de estado
CUFS = {
    "AC": "12", "AL": "27", "AP": "16", "AM": "13", "BA": "29",
    "CE": "23", "DF": "53", "ES": "32", "GO": "52", "MA": "21",
    "MT": "51", "MS": "50", "MG": "31", "PA": "15", "PB": "25",
    "PR": "41", "PE": "26", "PI": "22", "RJ": "33", "RN": "24",
    "RS": "43", "RO": "11", "RR": "14", "SC": "42", "SP": "35",
    "SE": "28", "TO": "17",
}

# ---------------------------------------------------------------------------
# SOAP helpers
# ---------------------------------------------------------------------------

def _soap_body(cnpj: str, uf: str, ult_nsu: str, tp_amb: str = "1") -> bytes:
    c_uf = CUFS.get(uf.upper(), "35")
    nsu_fmt = str(ult_nsu).zfill(15)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<soap12:Envelope
    xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
    xmlns:xsd="http://www.w3.org/2001/XMLSchema"
    xmlns:soap12="http://www.w3.org/2003/05/soap-envelope">
  <soap12:Header/>
  <soap12:Body>
    <nfeDistDFeInteresse xmlns="http://www.portalfiscal.inf.br/nfe/wsdl/NFeDistribuicaoDFe">
      <nfeDadosMsg>
        <distDFeInt xmlns="http://www.portalfiscal.inf.br/nfe" versao="1.01">
          <tpAmb>{tp_amb}</tpAmb>
          <cUFAutor>{c_uf}</cUFAutor>
          <CNPJ>{cnpj}</CNPJ>
          <distNSU>
            <ultNSU>{nsu_fmt}</ultNSU>
          </distNSU>
        </distDFeInt>
      </nfeDadosMsg>
    </nfeDistDFeInteresse>
  </soap12:Body>
</soap12:Envelope>""".encode("utf-8")


# ---------------------------------------------------------------------------
# Certificado PFX → PEM temporários
# ---------------------------------------------------------------------------

def _pfx_to_pem(pfx_path: str, password: str) -> tuple[str, str]:
    """
    Converte um arquivo PFX em dois arquivos PEM temporários (cert + chave).
    Retorna (cert_pem_path, key_pem_path).
    Os arquivos devem ser deletados pelo chamador após o uso.
    """
    from cryptography.hazmat.primitives.serialization import (
        pkcs12, Encoding, PrivateFormat, NoEncryption,
    )

    with open(pfx_path, "rb") as fh:
        pfx_data = fh.read()

    pwd = password.encode("utf-8") if password else None
    private_key, certificate, _ = pkcs12.load_key_and_certificates(pfx_data, pwd)

    cert_pem = certificate.public_bytes(Encoding.PEM)
    key_pem  = private_key.private_bytes(
        Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()
    )

    cert_file = tempfile.NamedTemporaryFile(suffix="_cert.pem", delete=False)
    cert_file.write(cert_pem)
    cert_file.close()

    key_file = tempfile.NamedTemporaryFile(suffix="_key.pem", delete=False)
    key_file.write(key_pem)
    key_file.close()

    return cert_file.name, key_file.name


def _cleanup(*paths: str) -> None:
    for p in paths:
        try:
            if p and os.path.exists(p):
                os.unlink(p)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Validação de CNPJ
# ---------------------------------------------------------------------------

def _apenas_digitos(v: str) -> str:
    return re.sub(r"\D", "", str(v or ""))


# ---------------------------------------------------------------------------
# Download principal
# ---------------------------------------------------------------------------

def baixar_nfes(
    cnpj: str,
    uf: str,
    pfx_path: str,
    pfx_password: str,
    output_dir: str,
    ult_nsu: str = "0",
    tp_amb: str = "1",
    max_paginas: int = 50,
    callback: Optional[Callable[[str], None]] = None,
    mes_ano: str = "",    # "YYYY-MM" — filtra por mês de emissão (vazio = sem filtro)
    organizar_por_mes_emissao: bool = True,
) -> dict:
    """
    Baixa NF-e do SEFAZ via serviço NFeDistribuiçãoDFe.

    Parâmetros:
        cnpj         : CNPJ da empresa destinatária (apenas dígitos)
        uf           : UF do emitente autorizado (ex: 'SP')
        pfx_path     : Caminho para o certificado A1 (.pfx / .p12)
        pfx_password : Senha do certificado
        output_dir   : Pasta onde os XMLs serão gravados
        ult_nsu      : Último NSU já baixado (iniciar com "0" para baixar tudo)
        tp_amb       : '1' = Produção, '2' = Homologação
        max_paginas  : Limite de consultas (cada retorna até 50 docs)
        callback     : Função chamada com mensagens de progresso
        mes_ano      : Filtro de mês/ano no formato 'YYYY-MM' (ex: '2025-03').
                       Quando informado, percorre do NSU 0 e salva apenas
                       documentos cujo dhEmi/dEmi corresponda ao mês.
                       O ult_nsu do cliente NÃO é atualizado neste modo.
        organizar_por_mes_emissao: Mantido por compatibilidade. A organização
                       em AAAA-MM/nfe (ou eventos) é sempre obrigatória.

    Retorna dict com:
        ok, notas_baixadas, ult_nsu, arquivos, erros, avisos, ignoradas, scan_completo
    """
    import requests  # importação local para não quebrar se não instalado

    cnpj = _apenas_digitos(cnpj)
    Path(output_dir).mkdir(parents=True, exist_ok=True)

    nsu_inicial = str(ult_nsu or "0").zfill(15)

    # No modo mensal, permite retomada via ult_nsu e aumenta o limite.
    if mes_ano:
        nsu_atual = nsu_inicial
        max_paginas = max(max_paginas, 200)
    else:
        nsu_atual = nsu_inicial

    # Primeira consulta (NSU zero) tende a disparar cooldown se rodar agressivo em lote.
    # Faz uma rodada mais conservadora e deixa continuidade para próximas execucoes.
    if (not mes_ano) and nsu_inicial == "000000000000000":
        try:
            max_paginas_inicial = int(os.environ.get("NFE_SEFAZ_INITIAL_MAX_PAGINAS", "8"))
        except Exception:
            max_paginas_inicial = 8
        max_paginas = max(1, min(max_paginas, max_paginas_inicial))

    # Reduz risco de cStat=656 em consultas longas, com pacing entre requisições.
    try:
        base_interval = float(os.environ.get("NFE_SEFAZ_REQUEST_INTERVAL_SECONDS", "0.35"))
    except Exception:
        base_interval = 0.35
    try:
        monthly_interval = float(os.environ.get("NFE_SEFAZ_MONTHLY_REQUEST_INTERVAL_SECONDS", "1.20"))
    except Exception:
        monthly_interval = 1.20
    request_interval = monthly_interval if mes_ano else base_interval
    request_interval = max(0.0, min(request_interval, 10.0))

    if (not mes_ano) and nsu_inicial == "000000000000000":
        try:
            initial_interval = float(os.environ.get("NFE_SEFAZ_INITIAL_REQUEST_INTERVAL_SECONDS", "1.8"))
        except Exception:
            initial_interval = 1.8
        request_interval = max(request_interval, max(0.0, min(initial_interval, 15.0)))

    cert_pem = key_pem = None
    arquivos:   list[str] = []
    erros:      list[str] = []
    avisos:     list[str] = []
    notas_baixadas = 0
    ignoradas  = 0    # docs ignorados por não pertencerem ao mês filtrado
    saidas_filtradas = 0  # NF-e de saída (cliente como emitente) que foram filtradas
    cooldown   = False  # True quando SEFAZ retorna 656 (rate-limit)
    scan_completo = False

    url = SEFAZ_URL.get(tp_amb, SEFAZ_URL["1"])
    headers = {
        "Content-Type": "application/soap+xml; charset=utf-8",
        "SOAPAction":   '""',
    }

    def _log(msg: str) -> None:
        logger.info(msg)
        if callback:
            callback(msg)

    try:
        cert_pem, key_pem = _pfx_to_pem(pfx_path, pfx_password)

        for pagina in range(max_paginas):
            if pagina > 0 and request_interval > 0:
                time.sleep(request_interval)

            body = _soap_body(cnpj, uf, nsu_atual, tp_amb)

            try:
                resp = requests.post(
                    url,
                    data=body,
                    headers=headers,
                    cert=(cert_pem, key_pem),
                    verify=True,
                    timeout=60,
                )
            except requests.exceptions.SSLError as e:
                erros.append(f"Erro de certificado SSL: {e}")
                break
            except requests.exceptions.ConnectionError as e:
                erros.append(f"Erro de conexão com o SEFAZ: {e}")
                break
            except requests.exceptions.Timeout:
                erros.append("Timeout na conexão com o SEFAZ.")
                break

            if resp.status_code != 200:
                body_preview = resp.text[:200].strip()
                # Se a resposta for HTML (bloqueio de firewall/WAF/proxy), não exibe o HTML cru
                if resp.status_code == 403 or body_preview.lstrip().startswith(("<", "<!")):  
                    erros.append(
                        f"HTTP {resp.status_code} – Acesso negado pelo endpoint SEFAZ. "
                        "Verifique o certificado (vigência e cadeia), o ambiente "
                        "(produção/homologação) e se o CNPJ está autorizado no webservice."
                    )
                else:
                    erros.append(f"SEFAZ retornou HTTP {resp.status_code}: {body_preview}")
                break

            # ── Parse da resposta SOAP ──────────────────────────────────
            try:
                root = ET.fromstring(resp.content)
            except ET.ParseError as e:
                erros.append(f"Erro ao parsear resposta XML: {e}")
                break

            _t = f"{{{NFE_NS}}}"
            ret = root.find(f".//{_t}retDistDFeInt")
            if ret is None:
                erros.append("Resposta inesperada do SEFAZ (retDistDFeInt não encontrado).")
                break

            c_stat  = _txt(ret, f"{_t}cStat")
            x_motivo = _txt(ret, f"{_t}xMotivo")
            max_nsu  = _txt(ret, f"{_t}maxNSU")
            ult_nsu_resp = _txt(ret, f"{_t}ultNSU") or nsu_atual

            _log(f"SEFAZ cStat={c_stat} – {x_motivo}  (NSU atual: {nsu_atual})")

            # 137 = Nenhum documento localizado para o intervalo
            if c_stat == "137":
                _log("Todos os documentos já foram baixados.")
                nsu_atual = ult_nsu_resp
                scan_completo = True
                break

            # 656 = Consumo Indevido (rate-limit: serviço chamado sem docs novos)
            # Não é erro — apenas sinaliza que não há mais documentos e há cooldown
            if c_stat == "656":
                cooldown = True
                avisos.append(
                    "SEFAZ: limite de consultas atingido (cStat=656 – Consumo Indevido). "
                    "Aguarde pelo menos 1 hora antes de tentar novamente."
                )
                nsu_atual = ult_nsu_resp or nsu_atual
                break

            # Erros não recuperáveis
            if c_stat not in ("138",):
                msg = f"SEFAZ recusou: cStat={c_stat} – {x_motivo}"
                # cStat 472: CPF do certificado não corresponde ao consultado
                if c_stat == "472":
                    msg += (
                        " | Ação: verifique se o certificado digital cadastrado pertence "
                        "ao CNPJ/CPF correto ou atualize o certificado do cliente."
                    )
                erros.append(msg)
                break

            # ── Processar documentos recebidos ──────────────────────────
            for doc_zip in ret.findall(f".//{_t}docZip"):
                nsu_doc   = doc_zip.attrib.get("NSU", "?")
                schema_id = doc_zip.attrib.get("schema", "")

                try:
                    xml_gz      = base64.b64decode(doc_zip.text)
                    xml_content = gzip.decompress(xml_gz)
                except Exception as e:
                    erros.append(f"Erro ao descomprimir doc NSU={nsu_doc}: {e}")
                    continue

                # ── Filtro por mês de emissão ──────────────────────────
                if mes_ano:
                    doc_mes = _extrair_mes_ano_xml(xml_content)
                    if doc_mes and doc_mes != mes_ano:
                        ignoradas += 1
                        continue  # mês diferente, ignora sem contar como erro

                # Preserva cancelamentos autorizados para atualizar a situação
                # da NF-e de entrada correspondente durante o processamento.
                if "procEventoNFe" in schema_id:
                    if _validar_evento_cancelamento(xml_content):
                        try:
                            _salvar_doc(
                                xml_content, schema_id, nsu_doc, output_dir, arquivos,
                                organizar_por_mes_emissao=organizar_por_mes_emissao,
                            )
                            _log(f"Evento de cancelamento salvo – NSU {nsu_doc}")
                        except Exception as e:
                            erros.append(f"Erro ao salvar evento NSU={nsu_doc}: {e}")
                    else:
                        ignoradas += 1
                    continue

                # Baixa somente XML completo de NF-e; ignora demais resumos/eventos.
                if "procNFe" not in schema_id:
                    ignoradas += 1
                    continue

                # ── Filtro por entrada: cliente deve ser DESTINATÁRIO, não EMITENTE ──
                if not _validar_nfe_entrada(xml_content, cnpj):
                    saidas_filtradas += 1
                    _log(f"NF-e de SAÍDA filtrada – NSU {nsu_doc} (cliente não é destinatário)")
                    continue

                try:
                    _salvar_doc(
                        xml_content, schema_id, nsu_doc, output_dir, arquivos,
                        organizar_por_mes_emissao=organizar_por_mes_emissao,
                    )
                    if "procNFe" in schema_id:
                        notas_baixadas += 1
                        _log(f"NF-e baixada – NSU {nsu_doc} (mês {_extrair_mes_ano_xml(xml_content) or '?'})")
                except Exception as e:
                    erros.append(f"Erro ao salvar doc NSU={nsu_doc}: {e}")

            nsu_atual = ult_nsu_resp

            # Se já chegou ao máximo do SEFAZ, parar
            if max_nsu and nsu_atual >= max_nsu:
                scan_completo = True
                break

    except ImportError:
        return {"ok": False, "erros": ["Pacote 'requests' não instalado. Execute: pip install requests"],
                "notas_baixadas": 0, "ult_nsu": ult_nsu, "arquivos": [], "avisos": []}
    except Exception as e:
        erros.append(f"Erro inesperado: {e}")
    finally:
        _cleanup(cert_pem, key_pem)

    return {
        "ok":             len(erros) == 0 and not cooldown,
        "cooldown":       cooldown,
        "notas_baixadas": notas_baixadas,
        "ult_nsu":        nsu_atual,
        "scan_completo":  scan_completo,
        "arquivos":       arquivos,
        "erros":          erros,
        "avisos":         avisos,
        "ignoradas":      ignoradas,
        "saidas_filtradas": saidas_filtradas,
    }


# ---------------------------------------------------------------------------
# Helpers internos
# ---------------------------------------------------------------------------

def _extrair_mes_ano_xml(xml_bytes: bytes) -> str:
    """
    Extrai o ano-mês de emissão de um XML de NF-e (procNFe, resNFe, resEvento).
    Retorna 'YYYY-MM' ou '' se não encontrar.
    """
    try:
        root = ET.fromstring(xml_bytes)
        # Procura dhEmi (NF-e 4.x, formato ISO: 2023-01-15T10:30:00-03:00)
        # ou dEmi (NF-e 3.x, formato: 2023-01-15)
        for tag in (f"{{{NFE_NS}}}dhEmi", f"{{{NFE_NS}}}dEmi"):
            el = root.find(f".//{tag}")
            if el is not None and el.text:
                return el.text.strip()[:7]  # "YYYY-MM"
    except ET.ParseError:
        pass
    return ""


def _txt(elem: ET.Element, tag: str) -> str:
    child = elem.find(tag)
    return (child.text or "").strip() if child is not None else ""


def _salvar_doc(
    xml_content: bytes,
    schema_id: str,
    nsu_doc: str,
    output_dir: str,
    arquivos: list,
    organizar_por_mes_emissao: bool = True,
) -> None:
    """Salva NF-e processada e evento de cancelamento autorizado."""
    # Extrair chave de acesso para usar como nome do arquivo
    chave = ""
    try:
        doc_root = ET.fromstring(xml_content)
        inf_elem = doc_root.find(f".//{{{NFE_NS}}}infNFe")
        if inf_elem is not None:
            chave = inf_elem.attrib.get("Id", "").replace("NFe", "")
        else:
            ch_nfe = doc_root.find(f".//{{{NFE_NS}}}chNFe")
            if ch_nfe is not None and ch_nfe.text:
                chave = re.sub(r"\D", "", ch_nfe.text)
    except ET.ParseError:
        pass

    if "procNFe" not in schema_id and "procEventoNFe" not in schema_id:
        return

    is_evento = "procEventoNFe" in schema_id
    subdir = "eventos" if is_evento else "nfe"
    sufixo = f"_cancelamento_{nsu_doc}" if is_evento else ""
    filename = f"{chave or nsu_doc}{sufixo}.xml"

    # Todos os fluxos gravam por competência, inclusive chamadas antigas que
    # omitem a opção ou passam False. A chave identifica o mês da nota de eventos.
    mes_ano = _extrair_mes_ano_xml(xml_content) if not is_evento else ""
    if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", mes_ano):
        if re.fullmatch(r"\d{44}", chave):
            mes_ano = f"20{chave[2:4]}-{chave[4:6]}"
    if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", mes_ano):
        raise ValueError("XML sem mês de emissão válido; arquivo não gravado.")

    target_base = Path(output_dir)
    if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", target_base.name):
        target_base = target_base.parent
    target_base = target_base / mes_ano

    target_dir = target_base / subdir
    target_dir.mkdir(parents=True, exist_ok=True)
    filepath = target_dir / filename
    filepath.write_bytes(xml_content)
    arquivos.append(str(filepath))


# ---------------------------------------------------------------------------
# Verificação de certificado (sem fazer chamada ao SEFAZ)
# ---------------------------------------------------------------------------

def verificar_certificado(pfx_path: str, password: str) -> dict:
    """
    Verifica validade de um certificado PFX.
    Retorna dict com: ok, titular, cnpj, valido_ate, erro
    """
    try:
        from cryptography.hazmat.primitives.serialization import pkcs12
        from cryptography import x509

        with open(pfx_path, "rb") as fh:
            pfx_data = fh.read()

        pwd = password.encode("utf-8") if password else None
        _, certificate, _ = pkcs12.load_key_and_certificates(pfx_data, pwd)

        subject = certificate.subject
        cn = ""
        cnpj_cert = ""
        for attr in subject:
            if attr.oid.dotted_string == "2.5.4.3":   # CN
                cn = attr.value
            elif attr.oid.dotted_string == "2.5.4.5":  # serialNumber / CNPJ
                cnpj_cert = re.sub(r"\D", "", attr.value)

        # CNPJ pode estar no CN no formato "RAZAO SOCIAL:12345678000195"
        if not cnpj_cert and ":" in cn:
            cnpj_cert = re.sub(r"\D", "", cn.split(":")[-1])

        valid_to = certificate.not_valid_after_utc
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)

        return {
            "ok":         True,
            "titular":    cn,
            "cnpj":       cnpj_cert,
            "valido_ate": valid_to.strftime("%d/%m/%Y %H:%M"),
            "expirado":   now > valid_to,
            "erro":       None,
        }
    except ImportError:
        return {"ok": False, "erro": "Pacote 'cryptography' não instalado."}
    except Exception as e:
        return {"ok": False, "erro": str(e)}
