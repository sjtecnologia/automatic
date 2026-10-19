"""
Motor de regras para determinação do acumulador correto de cada item de NF-e.

Prioridade das regras (da mais específica para a mais geral):
  1. CNPJ + CFOP + NCM
  2. CNPJ + CFOP
  3. CNPJ + NCM
  4. CNPJ
  5. CFOP + NCM
  6. CFOP + Descrição do produto  (palavras-chave em x_prod — regras_por_descricao)
  7. CFOP
  8. acumulador_padrao (fallback)
"""

import copy
import json
import os
import re
from decimal import Decimal, InvalidOperation
import unicodedata
from typing import Tuple

from .nfe_parser import NotaFiscal, ItemNFe, cfop_para_entrada

# Cache do JSON de regras por (mtime, tamanho). Cada RulesEngine recebe uma
# cópia profunda para continuar isolado (chamadores mutam `engine.config`).
_CONFIG_CACHE: dict[str, tuple[float, int, dict]] = {}


def _load_config_shared(path: str) -> dict:
    try:
        stat = os.stat(path)
    except OSError:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    key = str(path)
    hit = _CONFIG_CACHE.get(key)
    if hit and hit[0] == stat.st_mtime and hit[1] == stat.st_size:
        return copy.deepcopy(hit[2])
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    _CONFIG_CACHE[key] = (stat.st_mtime, stat.st_size, data)
    return copy.deepcopy(data)


def _apenas_digitos(valor: str) -> str:
    return re.sub(r"\D", "", str(valor or ""))


def _cnpj_norm(valor: str) -> str:
    s = str(valor or "").strip()
    if not s:
        return ""

    # CSVs frequentemente trazem CNPJ como float/notacao cientifica (ex.: 2.655...E+13).
    # Primeiro tentamos normalizar pelo Decimal para evitar incorporar digitos do expoente.
    try:
        d = Decimal(s.replace(",", "."))
        if d == d.to_integral_value():
            dig = format(d.quantize(Decimal("1")), "f")
        else:
            dig = _apenas_digitos(s)
    except (InvalidOperation, ValueError):
        dig = _apenas_digitos(s)

    dig = _apenas_digitos(dig)
    if not dig:
        return ""
    return dig.lstrip("0") or "0"


def _cnpj_eq(a: str, b: str) -> bool:
    na = _cnpj_norm(a)
    nb = _cnpj_norm(b)
    return bool(na and nb and na == nb)


def _supplier_rule_match(rule: dict, nf: NotaFiscal) -> bool:
    """
    Match de fornecedor priorizando CNPJ e com fallback opcional por razão social.

    O fallback por nome é útil quando a origem fornece CNPJ truncado em notação
    científica (perda de precisão), desde que a regra declare
    `razao_social_contains`.
    """
    if _cnpj_eq(rule.get("cnpj", ""), str(nf.cnpj_emit or "")):
        return True

    aliases = rule.get("razao_social_contains", [])
    if isinstance(aliases, str):
        aliases = [aliases]
    if not isinstance(aliases, list) or not aliases:
        return False

    rz_nf = _normalizar(str(nf.razao_social_emit or ""))
    return any(_normalizar(a) in rz_nf for a in aliases if str(a).strip())


def _codigo_item_match(rule: dict, item: ItemNFe) -> bool:
    """
    Match opcional por código do item.

    Se a regra não declara `codigo_item`, considera wildcard (não restringe).
    """
    codigos = rule.get("codigo_item", [])
    if isinstance(codigos, str):
        codigos = [codigos]
    if not isinstance(codigos, list) or not codigos:
        return True

    c_prod = _normalizar(str(item.c_prod or ""))
    x_prod = _normalizar(str(item.x_prod or ""))
    for c in codigos:
        c_norm = _normalizar(str(c or ""))
        if not c_norm:
            continue
        if c_norm in c_prod or c_norm in x_prod:
            return True
    return False


def _normalizar(text: str) -> str:
    """Converte para maiúsculas e remove acentos para comparação."""
    nfkd = unicodedata.normalize("NFD", str(text or ""))
    return "".join(c for c in nfkd if not unicodedata.combining(c)).upper()


def _descricao_rule_match(rule: dict, texto_normalizado: str) -> bool:
    """Faz match conservador de descrição, especialmente em regras aprendidas."""
    palavras = []
    for palavra in rule.get("palavras_chave", []):
        normalizada = _normalizar(palavra).strip()
        if normalizada and normalizada not in palavras:
            palavras.append(normalizada)
    if not palavras:
        return False

    descricao_regra = _normalizar(rule.get("descricao", ""))
    # Keywords representam palavras/expressões, não fragmentos arbitrários.
    # O match por substring permitia, por exemplo, "COMBUST" casar com
    # "COMBUSTAO" e classificar uma empilhadeira como combustível.
    def _match_expressao(expressao: str) -> bool:
        tokens = [re.escape(t) for t in expressao.split() if t]
        if not tokens:
            return False
        padrao = r"(?<![A-Z0-9])" + r"\s+".join(tokens) + r"(?![A-Z0-9])"
        return re.search(padrao, texto_normalizado) is not None

    if "AJUSTE MANUAL POR SEMELHANCA" not in descricao_regra:
        return any(_match_expressao(palavra) for palavra in palavras)

    genericas = {
        "PARA", "COM", "SEM", "PRODUTO", "MATERIAL", "ITEM", "MARCA",
        "MODELO", "TIPO", "UNIDADE", "UN", "CX", "CAIXA", "PACOTE",
        "PCT", "COR", "CLARO", "ESCURO", "ORIGINAL",
    }
    relevantes = [p for p in palavras if p not in genericas and len(p) >= 3]
    if not relevantes:
        return False
    acertos = sum(1 for palavra in relevantes if _match_expressao(palavra))
    minimo = 2 if len(relevantes) >= 2 else 1
    return acertos >= minimo


def _normalizar_cfop(valor: str) -> str:
    """Normaliza CFOP para 4 dígitos sem pontuação quando possível."""
    dig = _apenas_digitos(valor)
    if len(dig) >= 4:
        return dig[-4:]
    return dig


def _cfop_candidatos(valor: str) -> set[str]:
    """
    Retorna CFOPs equivalentes para comparação.

    Ex.: para NF-e de entrada, muitas notas trazem CFOP do emitente (5xxx/6xxx),
    enquanto as regras fiscais podem estar cadastradas em 1xxx/2xxx.
    """
    cfop = _normalizar_cfop(valor)
    if not cfop:
        return set()

    out = {cfop}

    # Equivalências recorrentes entre CFOP do emitente (saída) e CFOP da
    # escrituração de entrada (destinatário).
    aliases = {
        "5656": "1556",
        "6656": "2556",
        "5102": "1102",
        "6102": "2102",
        "5101": "1101",
        "6101": "2101",
        "5933": "1933",
        "6933": "2933",
    }
    alias = aliases.get(cfop)
    if alias:
        out.add(alias)
    if len(cfop) == 4:
        first, rest = cfop[0], cfop[1:]
        if first in ("5", "6", "7"):
            out.add({"5": "1", "6": "2", "7": "3"}[first] + rest)
        elif first in ("1", "2", "3"):
            out.add({"1": "5", "2": "6", "3": "7"}[first] + rest)
    return out


def _regra_cfop_forca(rule: dict, cfop_item: str, candidatos_item: set[str]) -> int:
    """
    Força do casamento entre a regra e o CFOP do item.

    - 0: não casou;
    - 1: casou por equivalência (CFOP do emitente x ótica de entrada, ex.:
      5656 ~ 1556 ~ 1656);
    - 2: casou com o CFOP escrito literalmente no XML.

    A distinção evita conflitos artificiais: uma regra cadastrada
    explicitamente para o CFOP do XML é mais específica do que uma regra que
    só casou pela tabela de equivalências (ex.: 5656 x "Compra para uso e
    consumo / Despesas" de CFOP 1556).
    """
    rule_cfops = {_normalizar_cfop(c) for c in rule.get("cfop", []) if _normalizar_cfop(c)}
    if not rule_cfops:
        return 0
    if _normalizar_cfop(cfop_item) in rule_cfops:
        return 2
    if rule_cfops & candidatos_item:
        return 1

    classificado = _normalizar_cfop(
        cfop_para_entrada(cfop_item, rule.get("acumulador"))
    )
    return 1 if (classificado and classificado in rule_cfops) else 0


def _regra_cfop_match(rule: dict, cfop_item: str, candidatos_item: set[str]) -> bool:
    """Compara o CFOP bruto e o CFOP resultante da classificação fiscal."""
    return _regra_cfop_forca(rule, cfop_item, candidatos_item) > 0


def _normalizar_ncm(valor: str) -> str:
    return _apenas_digitos(valor)


def _ncm_candidatos(valor: str) -> set[str]:
    ncm = _normalizar_ncm(valor)
    if not ncm:
        return set()

    out = {ncm}
    out.add(ncm.lstrip("0") or "0")
    if len(ncm) < 8:
        out.add(ncm.zfill(8))
    return out


def perfis_efetivos(config: dict, perfil: str) -> list[str]:
    """
    Resolve o perfil de atividade em sua cadeia de perfis base.

    `perfis_compostos` declara perfis que combinam outros perfis, ex.:

        "perfis_compostos": {
          "misto": ["revenda", "uso_consumo"],
          "indefinido": ["revenda", "uso_consumo"]
        }

    Sem isso, clientes classificados como `misto`/`indefinido` não encontravam
    nenhum bloco em `regras_por_atividade` e perdiam o efeito de todas as
    regras por perfil (causa raiz dos acumuladores 0 em clientes mistos).

    O próprio perfil vem primeiro na lista, para que regras gravadas
    diretamente nele sejam lidas antes das dos perfis base. Laços de herança
    são ignorados de forma segura.
    """
    perfil_norm = str(perfil or "").strip().lower()
    if not perfil_norm:
        return []

    compostos = config.get("perfis_compostos", {}) if isinstance(config, dict) else None
    if not isinstance(compostos, dict):
        return [perfil_norm]

    resolvidos: list[str] = []
    pendentes = [perfil_norm]
    vistos: set[str] = set()
    while pendentes:
        nome = pendentes.pop(0)
        if not nome or nome in vistos:
            continue
        vistos.add(nome)
        resolvidos.append(nome)
        bases = compostos.get(nome, []) or []
        if isinstance(bases, str):
            bases = [bases]
        if isinstance(bases, list):
            pendentes.extend(str(base).strip().lower() for base in bases)
    return resolvidos


class RulesEngine:
    """
    Carrega as regras do arquivo JSON de configuração e determina
    qual acumulador deve ser atribuído a cada item de NF-e.
    """

    def __init__(self, rules_path: str):
        self.rules_path = rules_path
        self.config = self._load(rules_path)
        self._context_cliente_cnpj = ""
        self._context_perfil_atividade = ""

    def _load(self, path: str) -> dict:
        return _load_config_shared(path)

    def reload(self):
        """Recarrega as regras do arquivo (útil para reprocessamento sem reiniciar)."""
        self.config = self._load(self.rules_path)

    def set_context(self, cliente_cnpj: str = "", perfil_atividade: str = ""):
        """
        Define o CNPJ do cliente (destinatário do processamento) para aplicar
        regras por cliente/atividade com fallback para regras globais.
        """
        self._context_cliente_cnpj = _apenas_digitos(cliente_cnpj)
        self._context_perfil_atividade = str(perfil_atividade or "").strip().lower()

    def _effective_config(self) -> dict:
        """
        Retorna configuração efetiva combinando regras globais + regras do cliente.
        Regras do cliente têm prioridade por entrarem antes das globais nas listas.

        Perfis compostos (`perfis_compostos`) são expandidos: um cliente `misto`
        ou `indefinido` herda as regras dos perfis declarados como suas bases,
        em vez de cair direto nas regras globais.
        """
        cliente_cnpj = self._context_cliente_cnpj
        perfil = self._context_perfil_atividade

        por_atividade = self.config.get("regras_por_atividade", {})
        cfgs_atividade: list[dict] = []
        if isinstance(por_atividade, dict) and perfil:
            for nome_perfil in perfis_efetivos(self.config, perfil):
                bloco = por_atividade.get(nome_perfil)
                if isinstance(bloco, dict) and bloco:
                    cfgs_atividade.append(bloco)

        por_cliente = self.config.get("regras_por_cliente", {})
        cfg_cliente = por_cliente.get(cliente_cnpj, {}) if isinstance(por_cliente, dict) and cliente_cnpj else {}
        if not isinstance(cfg_cliente, dict):
            cfg_cliente = {}

        if not cfgs_atividade and not cfg_cliente:
            return self.config

        keys_lista = (
            "regras_especificas",
            "regras_por_fornecedor_cfop",
            "regras_por_fornecedor_ncm",
            "regras_por_fornecedor",
            "regras_por_cfop_ncm",
            "regras_por_descricao",
            "regras_por_cfop",
        )

        merged = dict(self.config)
        for key in keys_lista:
            base = self.config.get(key, [])
            base_list = base if isinstance(base, list) else []
            cli = cfg_cliente.get(key, [])
            cli_list = cli if isinstance(cli, list) else []
            act_list: list = []
            for bloco in cfgs_atividade:
                act = bloco.get(key, [])
                if isinstance(act, list):
                    act_list.extend(act)
            merged[key] = cli_list + act_list + base_list

        for bloco in cfgs_atividade:
            if "acumulador_padrao" in bloco:
                merged["acumulador_padrao"] = bloco.get(
                    "acumulador_padrao",
                    self.config.get("acumulador_padrao", 0),
                )
                break

        # Permite sobrescrever acumulador padrão no escopo do cliente
        if "acumulador_padrao" in cfg_cliente:
            merged["acumulador_padrao"] = cfg_cliente.get("acumulador_padrao", self.config.get("acumulador_padrao", 0))

        return merged

    # ------------------------------------------------------------------
    # API pública
    # ------------------------------------------------------------------

    def get_accumulator(self, nf: NotaFiscal, item: ItemNFe) -> int:
        """Retorna o acumulador para o item, sem explicação."""
        acc, _ = self.explain_accumulator(nf, item)
        return acc

    def explain_accumulator(self, nf: NotaFiscal, item: ItemNFe) -> Tuple[int, str]:
        """
        Retorna (acumulador, motivo) para fins de log/debug.

        Dentro de cada prioridade, casamentos literais do CFOP do XML têm
        precedência sobre casamentos feitos por equivalência de CFOP
        (ver `_regra_cfop_forca`), mantendo o mesmo critério de
        `explain_accumulator_com_conflito`.
        """
        cfg = self._effective_config()
        cfop = str(item.cfop).strip()
        ncm  = str(item.ncm).strip()
        cfop_item_cands = _cfop_candidatos(cfop)
        ncm_item_cands = _ncm_candidatos(ncm)
        x_norm = _normalizar(item.x_prod)

        def _selecionar(matches):
            """Entre os matches da prioridade, fica o de maior especificidade."""
            if not matches:
                return None
            melhor_forca = max(m[0] for m in matches)
            return next(m for m in matches if m[0] == melhor_forca)

        # 1. CNPJ + CFOP + NCM
        matches = []
        for rule in cfg.get("regras_especificas", []):
            rule_ncms = {_normalizar_ncm(n) for n in rule.get("ncm", []) if _normalizar_ncm(n)}
            ncm_ok = True if not rule_ncms else bool(rule_ncms & ncm_item_cands)
            forca = _regra_cfop_forca(rule, cfop, cfop_item_cands)
            if (
                _supplier_rule_match(rule, nf)
                and forca
                and ncm_ok
                and _codigo_item_match(rule, item)
            ):
                matches.append((forca, rule["acumulador"], f"[Regra específica CNPJ+CFOP+NCM] {rule.get('descricao', '')}"))
        escolhido = _selecionar(matches)
        if escolhido:
            return escolhido[1], escolhido[2]

        # 2. CNPJ + CFOP
        matches = []
        for rule in cfg.get("regras_por_fornecedor_cfop", []):
            forca = _regra_cfop_forca(rule, cfop, cfop_item_cands)
            if _supplier_rule_match(rule, nf) and forca:
                matches.append((forca, rule["acumulador"], f"[Regra CNPJ+CFOP] {rule.get('descricao', '')}"))
        escolhido = _selecionar(matches)
        if escolhido:
            return escolhido[1], escolhido[2]

        # 3. CNPJ + NCM
        for rule in cfg.get("regras_por_fornecedor_ncm", []):
            rule_ncms = {_normalizar_ncm(n) for n in rule.get("ncm", []) if _normalizar_ncm(n)}
            if (
                _supplier_rule_match(rule, nf)
                and bool(rule_ncms & ncm_item_cands)
            ):
                return rule["acumulador"], f"[Regra CNPJ+NCM] {rule.get('descricao', '')}"

        # 4. CNPJ
        for rule in cfg.get("regras_por_fornecedor", []):
            if _supplier_rule_match(rule, nf):
                return rule["acumulador"], f"[Regra CNPJ] {rule.get('descricao', '')}"

        # 5. CFOP + NCM
        matches = []
        for rule in cfg.get("regras_por_cfop_ncm", []):
            rule_ncms = {_normalizar_ncm(n) for n in rule.get("ncm", []) if _normalizar_ncm(n)}
            forca = _regra_cfop_forca(rule, cfop, cfop_item_cands)
            if forca and bool(rule_ncms & ncm_item_cands):
                matches.append((forca, rule["acumulador"], f"[Regra CFOP+NCM] {rule.get('descricao', '')}"))
        escolhido = _selecionar(matches)
        if escolhido:
            return escolhido[1], escolhido[2]

        # 6. CFOP + Descrição do produto (palavras-chave em x_prod)
        matches = []
        for rule in cfg.get("regras_por_descricao", []):
            if "_instrucao" in rule:
                continue
            rule_cfops = {_normalizar_cfop(c) for c in rule.get("cfop", []) if _normalizar_cfop(c)}
            forca = _regra_cfop_forca(rule, cfop, cfop_item_cands) if rule_cfops else 1
            if forca and _descricao_rule_match(rule, x_norm):
                matches.append((forca, rule["acumulador"], f"[Regra Descrição] {rule.get('descricao', '')}"))
        escolhido = _selecionar(matches)
        if escolhido:
            return escolhido[1], escolhido[2]

        # 7. CFOP
        matches = []
        for rule in cfg.get("regras_por_cfop", []):
            rule_cfops = {_normalizar_cfop(c) for c in rule.get("cfop", []) if _normalizar_cfop(c)}
            if not rule_cfops:
                continue
            forca = 2 if _normalizar_cfop(cfop) in rule_cfops else (1 if rule_cfops & cfop_item_cands else 0)
            if forca:
                matches.append((forca, rule["acumulador"], f"[Regra CFOP] {rule.get('descricao', '')}"))
        escolhido = _selecionar(matches)
        if escolhido:
            return escolhido[1], escolhido[2]

        # 8. Padrão
        padrao = int(cfg.get("acumulador_padrao", 0))
        return padrao, f"[Padrão] acumulador_padrao={padrao}"

    def explain_accumulator_com_conflito(
        self, nf: NotaFiscal, item: ItemNFe
    ) -> Tuple[int | None, str, bool, list]:
        """
        Igual a `explain_accumulator`, mas verifica se, na prioridade vencedora,
        existe mais de uma regra aplicável com acumuladores DIFERENTES.

        Quando duas regras de mesma prioridade divergem, retorna
        (None, motivo_conflito, True, candidatos) — o item deve ser marcado
        como conflito e a exportação deve ser bloqueada, sem escolha silenciosa.
        """
        cfg = self._effective_config()
        cfop = str(item.cfop).strip()
        ncm = str(item.ncm).strip()
        cfop_item_cands = _cfop_candidatos(cfop)
        ncm_item_cands = _ncm_candidatos(ncm)
        x_norm = _normalizar(item.x_prod)

        def _tier_especificas():
            matches = []
            for rule in cfg.get("regras_especificas", []):
                rule_ncms = {_normalizar_ncm(n) for n in rule.get("ncm", []) if _normalizar_ncm(n)}
                ncm_ok = True if not rule_ncms else bool(rule_ncms & ncm_item_cands)
                forca = _regra_cfop_forca(rule, cfop, cfop_item_cands)
                if (
                    _supplier_rule_match(rule, nf)
                    and forca
                    and ncm_ok
                    and _codigo_item_match(rule, item)
                ):
                    matches.append((rule["acumulador"], f"[Regra específica CNPJ+CFOP+NCM] {rule.get('descricao', '')}", forca))
            return matches

        def _tier_fornecedor_cfop():
            matches = []
            for rule in cfg.get("regras_por_fornecedor_cfop", []):
                forca = _regra_cfop_forca(rule, cfop, cfop_item_cands)
                if _supplier_rule_match(rule, nf) and forca:
                    matches.append((rule["acumulador"], f"[Regra CNPJ+CFOP] {rule.get('descricao', '')}", forca))
            return matches

        def _tier_fornecedor_ncm():
            matches = []
            for rule in cfg.get("regras_por_fornecedor_ncm", []):
                rule_ncms = {_normalizar_ncm(n) for n in rule.get("ncm", []) if _normalizar_ncm(n)}
                if _supplier_rule_match(rule, nf) and bool(rule_ncms & ncm_item_cands):
                    matches.append((rule["acumulador"], f"[Regra CNPJ+NCM] {rule.get('descricao', '')}", 1))
            return matches

        def _tier_fornecedor():
            matches = []
            for rule in cfg.get("regras_por_fornecedor", []):
                if _supplier_rule_match(rule, nf):
                    matches.append((rule["acumulador"], f"[Regra CNPJ] {rule.get('descricao', '')}", 1))
            return matches

        def _tier_cfop_ncm():
            matches = []
            for rule in cfg.get("regras_por_cfop_ncm", []):
                rule_ncms = {_normalizar_ncm(n) for n in rule.get("ncm", []) if _normalizar_ncm(n)}
                forca = _regra_cfop_forca(rule, cfop, cfop_item_cands)
                if forca and bool(rule_ncms & ncm_item_cands):
                    matches.append((rule["acumulador"], f"[Regra CFOP+NCM] {rule.get('descricao', '')}", forca))
            return matches

        def _tier_descricao():
            matches = []
            for rule in cfg.get("regras_por_descricao", []):
                if "_instrucao" in rule:
                    continue
                rule_cfops = {_normalizar_cfop(c) for c in rule.get("cfop", []) if _normalizar_cfop(c)}
                forca = _regra_cfop_forca(rule, cfop, cfop_item_cands) if rule_cfops else 1
                if forca and _descricao_rule_match(rule, x_norm):
                    matches.append((rule["acumulador"], f"[Regra Descrição] {rule.get('descricao', '')}", forca))
            return matches

        def _tier_cfop():
            matches = []
            for rule in cfg.get("regras_por_cfop", []):
                rule_cfops = {_normalizar_cfop(c) for c in rule.get("cfop", []) if _normalizar_cfop(c)}
                if not rule_cfops:
                    continue
                # Só a interseção de candidatos (sem fallback de classificação),
                # como sempre fez este tier.
                forca = 2 if _normalizar_cfop(cfop) in rule_cfops else (1 if rule_cfops & cfop_item_cands else 0)
                if forca:
                    matches.append((rule["acumulador"], f"[Regra CFOP] {rule.get('descricao', '')}", forca))
            return matches

        tiers = (
            _tier_especificas,
            _tier_fornecedor_cfop,
            _tier_fornecedor_ncm,
            _tier_fornecedor,
            _tier_cfop_ncm,
            _tier_descricao,
            _tier_cfop,
        )
        for tier_fn in tiers:
            matches = tier_fn()
            if not matches:
                continue
            # Dentro da mesma prioridade, o casamento literal do CFOP do XML
            # vence o casamento feito por equivalência (ex.: 5656 vence a
            # regra 1556 que casou via tabela de equivalências).
            melhor_forca = max(m[2] for m in matches)
            fortes = [m for m in matches if m[2] == melhor_forca]
            candidatos = [(acc, motivo) for acc, motivo, _ in fortes]
            distintos = {acc for acc, _ in candidatos}
            if len(distintos) > 1:
                descricao_conflito = "; ".join(f"{acc} ({motivo})" for acc, motivo in candidatos)
                return (
                    None,
                    f"Conflito de regras de mesma prioridade: {descricao_conflito}",
                    True,
                    candidatos,
                )
            return candidatos[0][0], candidatos[0][1], False, candidatos

        padrao = int(cfg.get("acumulador_padrao", 0))
        return padrao, f"[Padrão] acumulador_padrao={padrao}", False, []
