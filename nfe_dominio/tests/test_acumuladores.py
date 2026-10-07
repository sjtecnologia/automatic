import re
from pathlib import Path

import pandas as pd

from src.acumuladores_catalog import validar_acumulador


ROOT = Path(__file__).resolve().parents[2]
PLANILHA_PATH = ROOT / "ACUMULADORES (1).xlsx"


def _cfops_do_cabecalho(header: str) -> list[str]:
    cfops = []
    for number in re.findall(r"\d[\d.]*", header):
        digits = re.sub(r"\D", "", number)
        if len(digits) == 4 and digits not in cfops:
            cfops.append(digits)
    return cfops


def _regras_da_planilha() -> list[tuple[str, str, int]]:
    df = pd.read_excel(PLANILHA_PATH, engine="openpyxl")
    blocks = [
        ("Acumuador", "CFOP 1.407/1.556 - Despesas/1.551 e 2.551 - Ativo"),
        ("Acumuador.1", "CFOP 1.933 E 2.933 Tomados"),
    ]
    regras = []
    for acumulador_col, header in blocks:
        for _, row in df.iterrows():
            if pd.isna(row.get(acumulador_col)):
                continue
            acumulador = int(row[acumulador_col])
            for cfop in _cfops_do_cabecalho(header):
                regras.append((cfop, "entrada", acumulador))
    return regras


def test_planilha_oficial_inteira_resolve_acumuladores():
    for cfop, tipo_operacao, esperado in _regras_da_planilha():
        ok, acumulador, msg = validar_acumulador(cfop, tipo_operacao, esperado)
        assert ok, msg
        assert acumulador == esperado


def test_fallback_entrada():
    ok, acumulador, msg = validar_acumulador("1.151", "entrada")
    assert ok
    assert acumulador == 101
    assert msg == ""


def test_fallback_saida():
    ok, acumulador, msg = validar_acumulador("2.152", "saida")
    assert ok
    assert acumulador == 202
    assert msg == ""


def test_acumulador_nao_encontrado():
    ok, acumulador, msg = validar_acumulador("9999", "entrada")
    assert not ok
    assert acumulador is None
    assert "Acumulador não encontrado" in msg
