"""
Motor de regras para determinação do acumulador correto de cada item de NF-e.

Prioridade das regras (da mais específica para a mais geral):
  1. CNPJ + CFOP + NCM
  2. CNPJ + CFOP
  3. CNPJ + NCM
  4. CNPJ
  5. CFOP + NCM
  6. CFOP
  7. acumulador_padrao (fallback)
"""

import json
import re
from typing import Tuple

from .nfe_parser import NotaFiscal, ItemNFe


def _apenas_digitos(valor: str) -> str:
    return re.sub(r"\D", "", str(valor or ""))


class RulesEngine:
    """
    Carrega as regras do arquivo JSON de configuração e determina
    qual acumulador deve ser atribuído a cada item de NF-e.
    """

    def __init__(self, rules_path: str):
        self.rules_path = rules_path
        self.config = self._load(rules_path)

    def _load(self, path: str) -> dict:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)

    def reload(self):
        """Recarrega as regras do arquivo (útil para reprocessamento sem reiniciar)."""
        self.config = self._load(self.rules_path)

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
        cnpj = _apenas_digitos(nf.cnpj_emit)
        cfop = str(item.cfop).strip()
        ncm  = str(item.ncm).strip()

        # 1. CNPJ + CFOP + NCM
        for rule in self.config.get("regras_especificas", []):
            if (
                _apenas_digitos(rule.get("cnpj", "")) == cnpj
                and cfop in [str(c) for c in rule.get("cfop", [])]
                and ncm  in [str(n) for n in rule.get("ncm",  [])]
            ):
                return rule["acumulador"], f"[Regra específica CNPJ+CFOP+NCM] {rule.get('descricao', '')}"

        # 2. CNPJ + CFOP
        for rule in self.config.get("regras_por_fornecedor_cfop", []):
            if (
                _apenas_digitos(rule.get("cnpj", "")) == cnpj
                and cfop in [str(c) for c in rule.get("cfop", [])]
            ):
                return rule["acumulador"], f"[Regra CNPJ+CFOP] {rule.get('descricao', '')}"

        # 3. CNPJ + NCM
        for rule in self.config.get("regras_por_fornecedor_ncm", []):
            if (
                _apenas_digitos(rule.get("cnpj", "")) == cnpj
                and ncm in [str(n) for n in rule.get("ncm", [])]
            ):
                return rule["acumulador"], f"[Regra CNPJ+NCM] {rule.get('descricao', '')}"

        # 4. CNPJ
        for rule in self.config.get("regras_por_fornecedor", []):
            if _apenas_digitos(rule.get("cnpj", "")) == cnpj:
                return rule["acumulador"], f"[Regra CNPJ] {rule.get('descricao', '')}"

        # 5. CFOP + NCM
        for rule in self.config.get("regras_por_cfop_ncm", []):
            if (
                cfop in [str(c) for c in rule.get("cfop", [])]
                and ncm in [str(n) for n in rule.get("ncm", [])]
            ):
                return rule["acumulador"], f"[Regra CFOP+NCM] {rule.get('descricao', '')}"

        # 6. CFOP
        for rule in self.config.get("regras_por_cfop", []):
            if cfop in [str(c) for c in rule.get("cfop", [])]:
                return rule["acumulador"], f"[Regra CFOP] {rule.get('descricao', '')}"

        # 7. Padrão
        padrao = int(self.config.get("acumulador_padrao", 0))
        return padrao, f"[Padrão] acumulador_padrao={padrao}"
