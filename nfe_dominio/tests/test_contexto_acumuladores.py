"""
Regressão do contexto de acumuladores usado pela IA.

`acumuladores.json` deixou de ser ``{"grupos": {...}}`` e passou a ser a matriz
exportada da planilha (lista de registros CFOP x acumulador). A quebra era
silenciosa: `_acum_context` lançava AttributeError, o try/except da sugestão
engolia o erro e **toda** sugestão (IA e heurística) caía no motor de regras.
"""

import json

import app as app_module


def test_load_acumuladores_normaliza_lista_para_dict(tmp_path, monkeypatch):
    matriz = [{"CFOP": "1152", "TIPO_OPERACAO": "entrada", "ACUMULADOR": 1152}]
    caminho = tmp_path / "acumuladores.json"
    caminho.write_text(json.dumps(matriz), encoding="utf-8")
    monkeypatch.setattr(app_module, "ACUM_PATH", caminho)

    carregado = app_module._load_acumuladores()
    assert isinstance(carregado, dict)
    assert carregado["matriz"] == matriz


def test_load_acumuladores_aceita_formato_legado(tmp_path, monkeypatch):
    legado = {"grupos": {"x": {"titulo": "T", "acumuladores": [{"codigo": 1151, "descricao": "D"}]}}}
    caminho = tmp_path / "acumuladores.json"
    caminho.write_text(json.dumps(legado), encoding="utf-8")
    monkeypatch.setattr(app_module, "ACUM_PATH", caminho)

    assert app_module._load_acumuladores() == legado


def test_load_acumuladores_arquivo_invalido_retorna_dict_vazio(tmp_path, monkeypatch):
    caminho = tmp_path / "acumuladores.json"
    caminho.write_text("{nao é json", encoding="utf-8")
    monkeypatch.setattr(app_module, "ACUM_PATH", caminho)

    assert app_module._load_acumuladores() == {}


def test_acum_context_nao_levanta_com_tabela_em_lista(tmp_path, monkeypatch):
    """Cenário da produção atual: acumuladores.json é uma lista."""
    matriz = [{"CFOP": "1152", "TIPO_OPERACAO": "entrada", "ACUMULADOR": 1152}]
    caminho = tmp_path / "acumuladores.json"
    caminho.write_text(json.dumps(matriz), encoding="utf-8")
    monkeypatch.setattr(app_module, "ACUM_PATH", caminho)

    contexto = app_module._acum_context(app_module._load_rules())

    assert isinstance(contexto, str)
    assert contexto.strip()
    assert "Nenhum acumulador configurado" not in contexto
    # A tabela oficial continua sendo a fonte das descrições.
    assert "1151:" in contexto


def test_acum_context_inclui_acumuladores_da_tabela_oficial():
    contexto = app_module._acum_context(app_module._load_rules())

    codigos = {int(linha.split(":", 1)[0].strip()) for linha in contexto.splitlines() if ":" in linha}
    assert {1151, 1152, 1402, 2115}.issubset(codigos)
    # Só códigos existentes na tabela oficial.
    assert codigos <= set(app_module._valid_accumulators_set())


def test_valid_accumulators_set_cobre_tabela_oficial():
    validos = app_module._valid_accumulators_set(app_module._load_rules())

    assert validos, "conjunto de acumuladores válidos não pode vir vazio"
    assert {1151, 1152, 1402, 2115, 3003}.issubset(validos)
