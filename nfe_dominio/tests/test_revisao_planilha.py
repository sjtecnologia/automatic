"""
Testes do ajuste de perfis compostos (misto/indefinido), da precedência de
CFOP literal sobre equivalências e do export/import da Revisão ampliada em
Excel.
"""

import io
import json

import pytest
from openpyxl import Workbook, load_workbook

import app as app_module
from src.nfe_parser import ItemNFe, NotaFiscal
from src.rules_engine import RulesEngine, perfis_efetivos

EMPRESA = "11222333000181"
FORNECEDOR = "99888777000166"


# ---------------------------------------------------------------------------
# Perfis compostos
# ---------------------------------------------------------------------------

def _regras_compostas() -> dict:
    return {
        "acumulador_padrao": 0,
        "perfis_compostos": {
            "misto": ["revenda", "uso_consumo"],
            "indefinido": ["revenda", "uso_consumo"],
        },
        "regras_por_atividade": {
            "revenda": {
                "regras_por_cfop": [
                    {"descricao": "revenda 5102", "cfop": ["5102"], "acumulador": 1151},
                ],
                "regras_por_cfop_ncm": [
                    {"descricao": "revenda NCM higiene", "cfop": ["5102"], "ncm": ["34025000"], "acumulador": 1512},
                ],
            },
            "uso_consumo": {
                "regras_por_cfop": [
                    {"descricao": "consumo 5405", "cfop": ["5405"], "acumulador": 2115},
                ],
            },
        },
        "regras_por_cliente": {},
        "regras_por_cfop": [],
        "regras_por_descricao": [],
        "regras_por_cfop_ncm": [],
        "regras_por_fornecedor": [],
        "regras_por_fornecedor_cfop": [],
        "regras_por_fornecedor_ncm": [],
        "regras_especificas": [],
    }


def _item(cfop: str, ncm: str = "12345678") -> ItemNFe:
    return ItemNFe(
        n_item=1, c_prod="P1", x_prod="Produto teste", ncm=ncm, cfop=cfop, u_com="UN",
        q_com=1, v_un_com=10, v_prod=10, v_desc=0,
        cst_icms="00", v_bc_icms=0, p_icms=0, v_icms=0, v_outras_icms=0, v_isentas_icms=0,
        cst_ipi="", v_bc_ipi=0, p_ipi=0, v_ipi=0, v_outras_ipi=0, v_isentas_ipi=0,
        cst_pis_cofins="", v_bc_pis_cofins=0, p_pis=0, v_pis=0, p_cofins=0, v_cofins=0,
    )


def _nf() -> NotaFiscal:
    from datetime import datetime
    return NotaFiscal(
        cnpj_emit=FORNECEDOR, razao_social_emit="Fornecedor Teste", uf_emit="SP",
        municipio_emit="São Paulo", endereco_emit="",
        cnpj_dest=EMPRESA, razao_social_dest="Empresa Teste",
        n_nf="123", serie="1", data_emissao=datetime(2026, 1, 1), situacao=0,
        chave_acesso="1" * 44,
    )


@pytest.fixture()
def engine_composto(tmp_path):
    path = tmp_path / "regras.json"
    path.write_text(json.dumps(_regras_compostas(), ensure_ascii=False), encoding="utf-8")
    return RulesEngine(str(path))


def test_perfis_efetivos_expande_perfis_compostos():
    config = _regras_compostas()

    assert perfis_efetivos(config, "misto") == ["misto", "revenda", "uso_consumo"]
    assert perfis_efetivos(config, "indefinido") == ["indefinido", "revenda", "uso_consumo"]
    assert perfis_efetivos(config, "revenda") == ["revenda"]
    assert perfis_efetivos(config, "") == []


def test_perfis_efetivos_resiste_a_ciclo_de_heranca():
    config = {"perfis_compostos": {"a": ["b"], "b": ["a"]}}

    assert perfis_efetivos(config, "a") == ["a", "b"]


def test_perfil_misto_herda_regras_dos_perfis_base(engine_composto):
    engine_composto.set_context(cliente_cnpj=EMPRESA, perfil_atividade="misto")

    # Regra vinda do perfil revenda (antes: perfil misto caía no padrão 0).
    acumulador, motivo = engine_composto.explain_accumulator(_nf(), _item("5102", "12345678"))
    assert acumulador == 1151
    assert "revenda" in motivo.lower()

    # Regra vinda do perfil uso_consumo (outro bloco base).
    acumulador, motivo = engine_composto.explain_accumulator(_nf(), _item("5405"))
    assert acumulador == 2115
    assert "consumo" in motivo.lower()

    # Regra CFOP+NCM herdada do bloco revenda.
    acumulador, _motivo = engine_composto.explain_accumulator(_nf(), _item("5102", "34025000"))
    assert acumulador == 1512


def test_perfil_indefinido_tambem_herda_perfis_base(engine_composto):
    engine_composto.set_context(cliente_cnpj=EMPRESA, perfil_atividade="indefinido")

    acumulador, _motivo = engine_composto.explain_accumulator(_nf(), _item("5405"))
    assert acumulador == 2115


def test_perfil_desconhecido_continua_caindo_no_padrao(engine_composto):
    engine_composto.set_context(cliente_cnpj=EMPRESA, perfil_atividade="xyz")

    acumulador, _motivo = engine_composto.explain_accumulator(_nf(), _item("5102"))
    assert acumulador == 0


def test_perfil_sem_contexto_nao_usa_perfis_compostos(engine_composto):
    # Sem perfil informado, as regras por atividade não devem ser aplicadas.
    engine_composto.set_context(cliente_cnpj="")

    acumulador, _motivo = engine_composto.explain_accumulator(_nf(), _item("5102"))
    assert acumulador == 0


def test_effective_rules_for_client_also_expande_perfis_compostos():
    regras_ctx = app_module._effective_rules_for_client(
        _regras_compostas(), cliente_cnpj=EMPRESA, perfil_atividade="misto"
    )

    cfops = {tuple(rule.get("cfop", [])): rule.get("acumulador") for rule in regras_ctx["regras_por_cfop"]}
    assert cfops[("5102",)] == 1151   # revenda
    assert cfops[("5405",)] == 2115   # uso_consumo


def test_perfil_misto_com_conflito_entre_bases_exibe_candidatos(tmp_path):
    """Perfis conflitantes viram conflito explícito (candidatos visíveis), não 0 silencioso."""
    payload = _regras_compostas()
    payload["regras_por_atividade"]["uso_consumo"]["regras_por_cfop"].append(
        {"descricao": "consumo 5102", "cfop": ["5102"], "acumulador": 2115}
    )
    path = tmp_path / "regras.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    engine = RulesEngine(str(path))
    engine.set_context(cliente_cnpj=EMPRESA, perfil_atividade="misto")

    acumulador, motivo, conflito, candidatos = engine.explain_accumulator_com_conflito(_nf(), _item("5102"))

    assert conflito is True
    assert acumulador is None
    assert {acc for acc, _ in candidatos} == {1151, 2115}
    assert "Conflito de regras" in motivo


# ---------------------------------------------------------------------------
# Precedência: CFOP literal x equivalência
# ---------------------------------------------------------------------------

def _regras_combustivel() -> dict:
    config = _regras_compostas()
    config.pop("perfis_compostos")
    config.pop("regras_por_atividade")
    config["regras_por_cfop"] = [
        {"descricao": "Compra para uso e consumo / Despesas", "cfop": ["1556", "2556"], "acumulador": 2115},
        {"descricao": "Combustíveis para revenda ou frota (CFOP 5656)", "cfop": ["5656"], "acumulador": 1603},
    ]
    return config


def test_cfop_literal_do_xml_vence_regra_casada_por_equivalencia(tmp_path):
    """5656 casava com 1556 (tabela de equivalências) e gerava conflito eterno."""
    path = tmp_path / "regras.json"
    path.write_text(json.dumps(_regras_combustivel(), ensure_ascii=False), encoding="utf-8")
    engine = RulesEngine(str(path))
    engine.set_context(cliente_cnpj="")

    acumulador, motivo, conflito, candidatos = engine.explain_accumulator_com_conflito(_nf(), _item("5656"))

    assert conflito is False
    assert acumulador == 1603
    assert "Combustíveis" in motivo
    # A versão de log/debug precisa seguir o mesmo critério.
    assert engine.explain_accumulator(_nf(), _item("5656"))[0] == 1603


def test_regra_por_equivalencia_continua_valendo_quando_nao_ha_literal(tmp_path):
    path = tmp_path / "regras.json"
    path.write_text(json.dumps(_regras_combustivel(), ensure_ascii=False), encoding="utf-8")
    engine = RulesEngine(str(path))
    engine.set_context(cliente_cnpj="")

    # 6656 (venda interestadual de combustível) não tem regra literal: só a
    # equivalência 6xxx~2xxx casa com a regra de 2556, como antes.
    acumulador, _motivo, conflito, _candidatos = engine.explain_accumulator_com_conflito(_nf(), _item("6656"))
    assert conflito is False
    assert acumulador == 2115


def test_conflito_entre_regras_no_mesmo_cfop_permanece_bloqueado(tmp_path):
    payload = _regras_combustivel()
    payload["regras_por_cfop"].append(
        {"descricao": "Outra leitura para 5656", "cfop": ["5656"], "acumulador": 2119}
    )
    path = tmp_path / "regras.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    engine = RulesEngine(str(path))
    engine.set_context(cliente_cnpj="")

    acumulador, _motivo, conflito, candidatos = engine.explain_accumulator_com_conflito(_nf(), _item("5656"))

    assert conflito is True
    assert acumulador is None
    assert {acc for acc, _ in candidatos} == {1603, 2119}


def test_regras_reais_5656_nao_geram_mais_conflito():
    """Regressão: 5656 conflitava com a regra global de 1556 em todos os perfis."""
    engine = RulesEngine(str(app_module.RULES_PATH))

    for perfil in ("", "revenda", "uso_consumo", "misto", "indefinido"):
        engine.set_context(cliente_cnpj=EMPRESA, perfil_atividade=perfil)
        _acumulador, _motivo, conflito, _candidatos = engine.explain_accumulator_com_conflito(_nf(), _item("5656"))
        assert conflito is False, perfil


def test_regras_por_atividade_reais_cobrem_perfis_compostos():
    regras = app_module._load_rules()
    perfis_compostos = regras.get("perfis_compostos", {})

    assert perfis_compostos.get("misto") == ["revenda", "uso_consumo"]
    assert perfis_compostos.get("indefinido") == ["revenda", "uso_consumo"]
    # As bases declaradas precisam existir de fato.
    for bases in perfis_compostos.values():
        for base in bases:
            assert base in regras.get("regras_por_atividade", {}), base


# ---------------------------------------------------------------------------
# Exportação da Revisão ampliada
# ---------------------------------------------------------------------------

def _review_rows() -> list[dict]:
    rows = []
    for idx, (atual, novo, motivo) in enumerate(
        [(0, 0, ""), (1151, 2115, "Compra de uso e consumo")], start=1
    ):
        row = {
            "process_cliente_cnpj": EMPRESA,
            "process_cliente_razao": "Empresa Teste",
            "cliente_cnpj": FORNECEDOR,
            "razao_social": "Fornecedor Teste",
            "n_nf": str(100 + idx),
            "serie": "1",
            "item_indice": idx,
            "codigo_item": f"P{idx}",
            "produto": f"Produto {idx}",
            "cfop_xml": "5102",
            "cfop_entrada": "1102",
            "ncm": "34025000",
            "data": "01/01/2026",
            "natureza_fiscal": "compra_comercializacao",
            "status_validacao": "ok" if atual else "pendente",
            "acumulador_atual": atual,
            "acumulador_novo": novo,
            "acumulador_sugerido": 1151,
            "motivo_atual": "Regra CFOP",
            "motivo_ajuste": motivo,
            "motivo_pendencia": "" if atual else "Sem regra contextual aplicável.",
        }
        row["chave_linha"] = app_module._review_row_key(row)
        rows.append(row)
    return rows


def _endpoint(fn):
    while hasattr(fn, "__wrapped__"):
        fn = fn.__wrapped__
    return fn


def _make_response(result):
    """Converte o padrão Flask (body, status) em Response."""
    if isinstance(result, tuple):
        return app_module.app.make_response(result)
    return result


def test_review_row_key_e_estavel():
    row = _review_rows()[0]
    assert row["chave_linha"] == f"{EMPRESA}|{FORNECEDOR}|101|1|1"


def test_exportar_revisao_gera_planilha_com_colunas_editaveis():
    rows = _review_rows()
    with app_module.app.test_request_context(
        "/api/revisao/exportar", method="POST", json={"rows": rows}
    ):
        response = _endpoint(app_module.api_revisao_exportar)()

    assert response.status_code == 200
    assert "revisao_ampliada_" in response.headers.get("Content-Disposition", "")

    response.direct_passthrough = False
    wb = load_workbook(io.BytesIO(response.get_data()))
    ws = wb.worksheets[0]
    cabecalho = [cell.value for cell in ws[1]]

    assert cabecalho[:3] == ["Chave", "Cliente Proc. CNPJ", "Cliente Proc. Razão Social"]
    assert "Acumulador Novo" in cabecalho
    assert "Motivo do Ajuste" in cabecalho
    assert "Acumulador Atual" in cabecalho
    assert ws.max_row == 1 + len(rows)

    col_chave = cabecalho.index("Chave") + 1
    assert ws.cell(row=2, column=col_chave).value == rows[0]["chave_linha"]


def test_exportar_revisao_sem_linhas_e_rejeitado():
    with app_module.app.test_request_context(
        "/api/revisao/exportar", method="POST", json={"rows": []}
    ):
        response = _make_response(_endpoint(app_module.api_revisao_exportar)())

    assert response.status_code == 400
    assert response.get_json()["ok"] is False


# ---------------------------------------------------------------------------
# Importação da Revisão corrigida
# ---------------------------------------------------------------------------

def _planilha_bytes(headers: list[str], linhas: list[list]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for linha in linhas:
        ws.append(linha)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _importar(payload: bytes, filename: str = "revisao.xlsx"):
    with app_module.app.test_request_context(
        "/api/revisao/importar",
        method="POST",
        data={"planilha": (io.BytesIO(payload), filename)},
        content_type="multipart/form-data",
    ):
        return _make_response(_endpoint(app_module.api_revisao_importar)())


def test_importar_aplica_linhas_validas_e_reporta_erros():
    rows = _review_rows()
    payload = _planilha_bytes(
        ["Chave", "Acumulador Atual", "Acumulador Novo", "Motivo do Ajuste"],
        [
            # Válida: alterada com motivo.
            [rows[0]["chave_linha"], 0, 2115, "Uso e consumo conforme NF"],
            # Inválida: acumulador não inteiro positivo.
            [rows[1]["chave_linha"], 1151, 0, "Sem motivo aplicável"],
            # Inválida: alterada sem motivo.
            [f"{EMPRESA}|{FORNECEDOR}|999|1|1", 1151, 2115, ""],
        ],
    )

    response = _importar(payload)
    data = response.get_json()

    assert response.status_code == 200
    assert data["ok"] is True
    assert data["aplicadas"] == 1
    assert data["linhas"] == [
        {
            "chave_linha": rows[0]["chave_linha"],
            "acumulador_atual": 0,
            "acumulador_novo": 2115,
            "motivo_ajuste": "Uso e consumo conforme NF",
            "alterada": True,
        }
    ]
    assert len(data["erros"]) == 2
    assert data["erros"][0]["linha"] == 3
    assert "inteiro maior que zero" in data["erros"][0]["erro"]
    assert data["erros"][1]["linha"] == 4
    assert "motivo" in data["erros"][1]["erro"].lower()


def test_importar_aceita_colunas_fora_de_ordem_e_sem_acentos():
    rows = _review_rows()
    payload = _planilha_bytes(
        ["Motivo do Ajuste", "Acumulador Novo", "Acumulador Atual", "Chave"],
        [["Ajuste aprovado pelo contador", 1512, 1151, rows[1]["chave_linha"]]],
    )

    data = _importar(payload).get_json()

    assert data["ok"] is True
    assert data["linhas"][0]["acumulador_novo"] == 1512
    assert data["linhas"][0]["alterada"] is True  # 1151 -> 1512


def test_importar_remonta_chave_quando_coluna_chave_falta():
    rows = _review_rows()
    payload = _planilha_bytes(
        ["Cliente Proc. CNPJ", "Fornecedor CNPJ", "NF", "Série", "Item", "Acumulador Novo", "Motivo do Ajuste"],
        [[EMPRESA, FORNECEDOR, "101", "1", 1, 1603, "Combustível"]],
    )

    data = _importar(payload).get_json()

    assert data["ok"] is True
    assert data["linhas"][0]["chave_linha"] == rows[0]["chave_linha"]
    assert data["linhas"][0]["acumulador_novo"] == 1603


def test_importar_acumulador_inexistente_no_catalogo_e_rejeitado():
    rows = _review_rows()
    payload = _planilha_bytes(
        ["Chave", "Acumulador Novo", "Motivo do Ajuste"],
        [[rows[0]["chave_linha"], 999999, "Erro de digitação"]],
    )

    response = _importar(payload)
    data = response.get_json()

    assert response.status_code == 400
    assert data["ok"] is False
    assert data["linhas"] == []
    assert len(data["erros"]) == 1
    assert "999999" in data["erros"][0]["erro"]


def test_importar_sem_coluna_acumulador_novo_e_rejeitado():
    payload = _planilha_bytes(["Chave", "Motivo do Ajuste"], [["a|b|1|1|1", "x"]])

    response = _importar(payload)
    data = response.get_json()

    assert response.status_code == 400
    assert "Acumulador Novo" in data["message"]


def test_importar_rejeita_arquivo_que_nao_e_xlsx():
    response = _importar(b"nao e planilha", filename="revisao.txt")

    assert response.status_code == 400
    assert response.get_json()["ok"] is False


def test_importar_linha_nao_alterada_nao_exige_motivo():
    rows = _review_rows()
    payload = _planilha_bytes(
        ["Chave", "Acumulador Atual", "Acumulador Novo", "Motivo do Ajuste"],
        [[rows[1]["chave_linha"], 1151, 1151, ""]],
    )

    data = _importar(payload).get_json()

    assert data["ok"] is True
    assert data["erros"] == []
    assert data["linhas"][0]["alterada"] is False


def test_roundtrip_exportar_editar_importar():
    """O arquivo exportado deve sair editável e voltar aplicando os ajustes."""
    rows = _review_rows()

    with app_module.app.test_request_context(
        "/api/revisao/exportar", method="POST", json={"rows": rows}
    ):
        response = _make_response(_endpoint(app_module.api_revisao_exportar)())
    response.direct_passthrough = False

    wb = load_workbook(io.BytesIO(response.get_data()))
    ws = wb.worksheets[0]
    cabecalho = [cell.value for cell in ws[1]]
    col_novo = cabecalho.index("Acumulador Novo") + 1
    col_motivo = cabecalho.index("Motivo do Ajuste") + 1

    # Edição manual: primeira linha (atual 0) ganha 1603 com motivo.
    ws.cell(row=2, column=col_novo).value = 1603
    ws.cell(row=2, column=col_motivo).value = "Combustível para frota"
    buffer = io.BytesIO()
    wb.save(buffer)

    data = _importar(buffer.getvalue()).get_json()

    assert data["ok"] is True
    assert data["erros"] == []
    # Linha 1 editada na planilha + linha 2 que já saiu alterada na exportação.
    assert data["aplicadas"] == 2
    assert data["linhas"][0] == {
        "chave_linha": rows[0]["chave_linha"],
        "acumulador_atual": 0,
        "acumulador_novo": 1603,
        "motivo_ajuste": "Combustível para frota",
        "alterada": True,
    }
    assert data["linhas"][1] == {
        "chave_linha": rows[1]["chave_linha"],
        "acumulador_atual": 1151,
        "acumulador_novo": 2115,
        "motivo_ajuste": "Compra de uso e consumo",
        "alterada": True,
    }
