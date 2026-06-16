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

import json
import re
import unicodedata
from typing import Tuple

from .nfe_parser import NotaFiscal, ItemNFe


def _apenas_digitos(valor: str) -> str:
    return re.sub(r"\D", "", str(valor or ""))


def _normalizar(text: str) -> str:
    """Converte para maiúsculas e remove acentos para comparação."""
    nfkd = unicodedata.normalize("NFD", str(text or ""))
    return "".join(c for c in nfkd if not unicodedata.combining(c)).upper()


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
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)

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
        """
        cliente_cnpj = self._context_cliente_cnpj
        perfil = self._context_perfil_atividade

        por_atividade = self.config.get("regras_por_atividade", {})
        cfg_atividade = por_atividade.get(perfil, {}) if isinstance(por_atividade, dict) and perfil else {}
        if not isinstance(cfg_atividade, dict):
            cfg_atividade = {}

        por_cliente = self.config.get("regras_por_cliente", {})
        cfg_cliente = por_cliente.get(cliente_cnpj, {}) if isinstance(por_cliente, dict) and cliente_cnpj else {}
        if not isinstance(cfg_cliente, dict):
            cfg_cliente = {}

        if not cfg_atividade and not cfg_cliente:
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
            act = cfg_atividade.get(key, [])
            cli = cfg_cliente.get(key, [])
            base_list = base if isinstance(base, list) else []
            act_list = act if isinstance(act, list) else []
            cli_list = cli if isinstance(cli, list) else []
            merged[key] = cli_list + act_list + base_list

        if "acumulador_padrao" in cfg_atividade:
            merged["acumulador_padrao"] = cfg_atividade.get(
                "acumulador_padrao",
                self.config.get("acumulador_padrao", 0),
            )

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
        """
        cfg = self._effective_config()
        cnpj = _apenas_digitos(nf.cnpj_emit)
        cfop = str(item.cfop).strip()
        ncm  = str(item.ncm).strip()

        # 1. CNPJ + CFOP + NCM
        for rule in cfg.get("regras_especificas", []):
            if (
                _apenas_digitos(rule.get("cnpj", "")) == cnpj
                and cfop in [str(c) for c in rule.get("cfop", [])]
                and ncm  in [str(n) for n in rule.get("ncm",  [])]
            ):
                return rule["acumulador"], f"[Regra específica CNPJ+CFOP+NCM] {rule.get('descricao', '')}"

        # 2. CNPJ + CFOP
        for rule in cfg.get("regras_por_fornecedor_cfop", []):
            if (
                _apenas_digitos(rule.get("cnpj", "")) == cnpj
                and cfop in [str(c) for c in rule.get("cfop", [])]
            ):
                return rule["acumulador"], f"[Regra CNPJ+CFOP] {rule.get('descricao', '')}"

        # 3. CNPJ + NCM
        for rule in cfg.get("regras_por_fornecedor_ncm", []):
            if (
                _apenas_digitos(rule.get("cnpj", "")) == cnpj
                and ncm in [str(n) for n in rule.get("ncm", [])]
            ):
                return rule["acumulador"], f"[Regra CNPJ+NCM] {rule.get('descricao', '')}"

        # 4. CNPJ
        for rule in cfg.get("regras_por_fornecedor", []):
            if _apenas_digitos(rule.get("cnpj", "")) == cnpj:
                return rule["acumulador"], f"[Regra CNPJ] {rule.get('descricao', '')}"

        # 5. CFOP + NCM
        for rule in cfg.get("regras_por_cfop_ncm", []):
            if (
                cfop in [str(c) for c in rule.get("cfop", [])]
                and ncm in [str(n) for n in rule.get("ncm", [])]
            ):
                return rule["acumulador"], f"[Regra CFOP+NCM] {rule.get('descricao', '')}"

        # 6. CFOP + Descrição do produto (palavras-chave em x_prod)
        x_norm = _normalizar(item.x_prod)
        for rule in cfg.get("regras_por_descricao", []):
            if "_instrucao" in rule:
                continue
            cfops_regra = rule.get("cfop", [])
            cfop_ok = not cfops_regra or cfop in [str(c) for c in cfops_regra]
            if cfop_ok and any(_normalizar(kw) in x_norm for kw in rule.get("palavras_chave", [])):
                return rule["acumulador"], f"[Regra Descrição] {rule.get('descricao', '')}"

        # 7. CFOP
        for rule in cfg.get("regras_por_cfop", []):
            if cfop in [str(c) for c in rule.get("cfop", [])]:
                return rule["acumulador"], f"[Regra CFOP] {rule.get('descricao', '')}"

        # 8. Padrão
        padrao = int(cfg.get("acumulador_padrao", 0))
        return padrao, f"[Padrão] acumulador_padrao={padrao}"
