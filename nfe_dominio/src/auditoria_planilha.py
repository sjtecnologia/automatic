"""
Auditoria do catálogo e das regras contra a planilha oficial de acumuladores.

A planilha tem dois blocos lado a lado:
  - colunas A/B: CFOP 1.407/1.556 (despesas), 1.551/2.551 (ativo) e compras;
  - colunas D/E: CFOP 1.933/2.933 (serviços tomados) e transferências.
O mesmo código pode aparecer nos dois blocos com significados diferentes
(ex.: 2137), por isso a chave de verdade é (grupo, código).

Uso:
    python -m src.auditoria_planilha "../ACUMULADORES (1).xlsx"
"""

import json
import sys
from pathlib import Path

from . import acumuladores_catalog
from .cfop_acumulador_validator import validar_compatibilidade
from .nfe_parser import cfop_para_entrada

_DIR = Path(__file__).resolve().parent.parent
REGRAS_PATH = _DIR / "config" / "regras.json"

GRUPO_DESPESAS_ATIVO = "despesas_ativo"
GRUPO_SERVICOS_TOMADOS = "servicos_tomados"

_BUCKETS_REGRAS = (
    "regras_especificas",
    "regras_por_fornecedor_cfop",
    "regras_por_fornecedor_ncm",
    "regras_por_fornecedor",
    "regras_por_cfop_ncm",
    "regras_por_descricao",
    "regras_por_cfop",
)


def ler_planilha(caminho: str | Path) -> dict[str, dict[int, set[str]]]:
    """Retorna {grupo: {codigo: {descricoes}}} lendo a planilha de acumuladores."""
    import openpyxl

    wb = openpyxl.load_workbook(caminho, data_only=True, read_only=True)
    ws = wb.worksheets[0]
    saida: dict[str, dict[int, set[str]]] = {
        GRUPO_DESPESAS_ATIVO: {},
        GRUPO_SERVICOS_TOMADOS: {},
    }
    for linha in ws.iter_rows(min_row=2, values_only=True):
        for col_cod, col_desc, grupo in (
            (0, 1, GRUPO_DESPESAS_ATIVO),
            (3, 4, GRUPO_SERVICOS_TOMADOS),
        ):
            if len(linha) <= col_desc:
                continue
            cod, desc = linha[col_cod], linha[col_desc]
            try:
                cod_int = int(cod)
            except (TypeError, ValueError):
                continue
            if desc:
                saida[grupo].setdefault(cod_int, set()).add(str(desc).strip())
    return saida


def _regras_do_arquivo(regras: dict):
    """Itera (escopo, bucket, regra) em regras globais, por cliente e por atividade."""
    escopos = [("global", regras)]
    for chave in ("regras_por_cliente", "regras_por_atividade"):
        for nome, cfg in (regras.get(chave) or {}).items():
            if isinstance(cfg, dict):
                escopos.append((f"{chave}:{nome}", cfg))
    for escopo, cfg in escopos:
        for bucket in _BUCKETS_REGRAS:
            for regra in cfg.get(bucket) or []:
                if isinstance(regra, dict) and "acumulador" in regra:
                    yield escopo, bucket, regra


def auditar_regras(planilha: dict[str, dict[int, set[str]]], regras: dict) -> list[str]:
    """Lista inconsistências entre regras salvas e a planilha/catálogo."""
    problemas: list[str] = []
    for escopo, bucket, regra in _regras_do_arquivo(regras):
        desc = str(regra.get("descricao", ""))[:70]
        try:
            acum = int(regra["acumulador"])
        except (TypeError, ValueError):
            problemas.append(f"[{escopo}/{bucket}] acumulador inválido {regra['acumulador']!r}: {desc}")
            continue
        ok, _, msg = acumuladores_catalog.validar_acumulador(acum)
        if not ok:
            problemas.append(f"[{escopo}/{bucket}] {msg} ({desc})")
            continue
        for cfop in regra.get("cfop", []) or []:
            cfop_entrada = cfop_para_entrada(cfop, acum)
            permitido, msg = acumuladores_catalog.acumulador_permitido_para_cfop(acum, cfop_entrada)
            if not permitido:
                problemas.append(f"[{escopo}/{bucket}] {msg} ({desc})")
            tipo = acumuladores_catalog.tipo_de(acum) or ""
            compat = validar_compatibilidade(cfop_entrada, acum, finalidade=tipo)
            if not compat.ok and compat.codigo_erro != "FINALIDADE_OBRIGATORIA":
                problemas.append(f"[{escopo}/{bucket}] CFOP {cfop}->{cfop_entrada}: {compat.mensagem} ({desc})")
    return problemas


def auditar_catalogo(planilha: dict[str, dict[int, set[str]]]) -> list[str]:
    """Compara o catálogo oficial com a planilha (códigos e grupos)."""
    problemas: list[str] = []
    catalogo = acumuladores_catalog.carregar_catalogo()
    for grupo, codigos in planilha.items():
        for codigo in codigos:
            entry = catalogo.get(codigo)
            if entry is None:
                problemas.append(f"Planilha ({grupo}) tem {codigo} ausente do catálogo.")
            elif grupo not in acumuladores_catalog.grupos_do_acumulador(codigo):
                problemas.append(f"Catálogo não associa {codigo} ao grupo {grupo} da planilha.")
    na_planilha = {c for codigos in planilha.values() for c in codigos}
    for codigo, entry in catalogo.items():
        if codigo not in na_planilha and entry.get("ativo", True):
            problemas.append(f"Catálogo tem {codigo} ativo ({entry.get('descricao')}) que não consta na planilha.")
    return problemas


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    planilha = ler_planilha(argv[0])
    regras = json.loads(REGRAS_PATH.read_text(encoding="utf-8"))
    problemas = auditar_catalogo(planilha) + auditar_regras(planilha, regras)
    for p in problemas:
        print(p)
    print(f"{len(problemas)} inconsistência(s).")
    return 1 if problemas else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
