"""Garante que a análise automática por IA da prévia não estoure o tempo
de resposta (o worker do gunicorn é morto e o frontend recebe HTTP 500).

Invariantes:
  1. `time_budget_seconds=0` significa "sem tempo" — nada é analisado e as
     pendências continuam para revisão manual;
  2. o orçamento esgotado interrompe a análise sem aplicar sugestões;
  3. itens repetidos (mesma assinatura fiscal) reaproveitam a sugestão em
     vez de chamar a IA de novo.
"""

import json

import app as app_module


def _mapa_natureza(tmp_path, monkeypatch, mapa: dict) -> None:
    caminho = tmp_path / "natureza_acumulador.json"
    caminho.write_text(json.dumps({"mapa": mapa}), encoding="utf-8")
    monkeypatch.setattr(app_module, "NATUREZA_ACUM_PATH", caminho)


def _linhas(total: int, codigo: str = "P1") -> list[dict]:
    return [
        {
            "alerta_pendente": True,
            "natureza_fiscal": "industrializacao",
            "cfop": "5105",
            "cfop_entrada": "",
            "ncm": "39191000",
            "codigo_item": codigo,
            "produto": "FITA ADESIVA 48MM",
            "cliente_cnpj": "00000000000191",
            "razao_social": "FORNECEDOR",
        }
        for _ in range(total)
    ]


def test_auto_fill_sem_orcamento_nao_analisa_e_nao_aplica(tmp_path, monkeypatch):
    _mapa_natureza(tmp_path, monkeypatch, {"industrializacao": 1151})
    linhas = _linhas(5)

    resumo = app_module._auto_fill_review_rows_with_ai(
        linhas,
        {"acumulador_padrao": 0},
        cliente_cnpj="00000000000100",
        cliente=None,
        perfil_atividade="",
        time_budget_seconds=0,
    )

    assert resumo["itens_analisados"] == 0
    assert resumo["sugestoes_aplicadas"] == 0
    assert resumo["itens_ignorados_por_tempo"] == 5
    assert "tempo limite" in resumo["aviso"]
    assert all("acumulador_novo" not in row for row in linhas)


def test_auto_fill_reaproveita_sugestao_de_itens_repetidos(tmp_path, monkeypatch):
    _mapa_natureza(tmp_path, monkeypatch, {"industrializacao": 1151})
    linhas = _linhas(4)

    resumo = app_module._auto_fill_review_rows_with_ai(
        linhas,
        {"acumulador_padrao": 0},
        cliente_cnpj="00000000000100",
        cliente=None,
        perfil_atividade="",
    )

    assert resumo["itens_analisados"] == 4
    assert resumo["sugestoes_aplicadas"] == 4
    assert resumo["sugestoes_reaproveitadas"] == 3
    assert all(row.get("acumulador_novo") == 1151 for row in linhas)
