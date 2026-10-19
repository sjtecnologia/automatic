"""
Regressão do mapeamento opcional natureza fiscal -> acumulador.

`config/natureza_acumulador.json` é o opt-in que reduz itens sem acumulador na
prévia do lote (industrialização, bonificação, remessa-retorno...). As três
invariantes aqui são:

  1. comportamento estrito continua sendo o padrão: `mapa` vazio/ausente == nada
     sugerido e o item permanece pendente;
  2. a sugestão só passa se o acumulador existir na tabela oficial E for
     compatível com o CFOP (senão volta None e o item segue pendente);
  3. `transferencia` é ignorada de propósito — transferências se resolvem por
     rotas (`config/rotas_transferencia.json`), nunca por natureza.
"""

import json

import app as app_module
from src.natureza_fiscal import TRANSFERENCIA as _NATUREZA_TRANSFERENCIA


def _gravar_mapa(tmp_path, monkeypatch, mapa: dict) -> None:
    """Grava um `natureza_acumulador.json` temporário e aponta o app para ele."""
    caminho = tmp_path / "natureza_acumulador.json"
    caminho.write_text(json.dumps({"mapa": mapa}), encoding="utf-8")
    monkeypatch.setattr(app_module, "NATUREZA_ACUM_PATH", caminho)


# --------------------------------------------------------------------------
# _load_natureza_acumulador
# --------------------------------------------------------------------------

def test_load_mapa_vazio_retorna_dict_vazio(tmp_path, monkeypatch):
    _gravar_mapa(tmp_path, monkeypatch, {})

    assert app_module._load_natureza_acumulador() == {}


def test_load_converte_valores_para_inteiro(tmp_path, monkeypatch):
    _gravar_mapa(tmp_path, monkeypatch, {"industrializacao": "1151", "bonificacao": 1152})

    assert app_module._load_natureza_acumulador() == {"industrializacao": 1151, "bonificacao": 1152}


def test_load_ignora_valores_invalidos(tmp_path, monkeypatch):
    _gravar_mapa(tmp_path, monkeypatch, {"a": "nao-numero", "b": None, "c": 1151, "d": ""})

    assert app_module._load_natureza_acumulador() == {"c": 1151}


def test_load_mapa_nao_dict_retorna_vazio(tmp_path, monkeypatch):
    caminho = tmp_path / "natureza_acumulador.json"
    caminho.write_text(json.dumps({"mapa": ["industrializacao"]}), encoding="utf-8")
    monkeypatch.setattr(app_module, "NATUREZA_ACUM_PATH", caminho)

    assert app_module._load_natureza_acumulador() == {}


def test_load_arquivo_invalido_retorna_vazio(tmp_path, monkeypatch):
    caminho = tmp_path / "natureza_acumulador.json"
    caminho.write_text("{nao é json", encoding="utf-8")
    monkeypatch.setattr(app_module, "NATUREZA_ACUM_PATH", caminho)

    assert app_module._load_natureza_acumulador() == {}


def test_load_arquivo_ausente_retorna_vazio(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "NATUREZA_ACUM_PATH", tmp_path / "nao_existe.json")

    assert app_module._load_natureza_acumulador() == {}


def test_load_cache_revalida_apos_edicao(tmp_path, monkeypatch):
    """O cache por mtime/tamanho não pode servir dado velho de um arquivo editado."""
    caminho = tmp_path / "natureza_acumulador.json"
    caminho.write_text(json.dumps({"mapa": {"industrializacao": 1151}}), encoding="utf-8")
    monkeypatch.setattr(app_module, "NATUREZA_ACUM_PATH", caminho)

    assert app_module._load_natureza_acumulador() == {"industrializacao": 1151}

    # Conteúdo maior garante chave de cache diferente (mtime pode ter mesma resolução).
    caminho.write_text(json.dumps({"mapa": {"industrializacao": 1151, "bonificacao": 1152}}), encoding="utf-8")

    assert app_module._load_natureza_acumulador() == {"industrializacao": 1151, "bonificacao": 1152}


def test_load_retorna_copia_isolada(tmp_path, monkeypatch):
    """Devolve cópia: mutar o retorno não pode corromper o cache."""
    _gravar_mapa(tmp_path, monkeypatch, {"industrializacao": 1151})

    copia = app_module._load_natureza_acumulador()
    copia["industrializacao"] = 9999

    assert app_module._load_natureza_acumulador() == {"industrializacao": 1151}


# --------------------------------------------------------------------------
# _sugestao_por_natureza
# --------------------------------------------------------------------------

def test_natureza_mapeada_gera_sugestao(tmp_path, monkeypatch):
    _gravar_mapa(tmp_path, monkeypatch, {"industrializacao": 1151})

    sugestao = app_module._sugestao_por_natureza("industrializacao", "5105")

    assert sugestao is not None
    assert sugestao["acumulador_sugerido"] == 1151
    assert sugestao["modo"] == "natureza"
    assert "industrializacao" in sugestao["motivo_sugerido"]


def test_natureza_mapeada_normaliza_espacos(tmp_path, monkeypatch):
    _gravar_mapa(tmp_path, monkeypatch, {"industrializacao": 1151})

    # Chave é case-sensitive por desenho (a prévia informa a natureza em minúsculas).
    assert app_module._sugestao_por_natureza("  INDUSTRIALIZACAO  ", "5105") is None
    # Espaços nas pontas são normalizados.
    assert app_module._sugestao_por_natureza(" industrializacao ", "5105")["acumulador_sugerido"] == 1151


def test_mapa_vazio_nao_sugere_nada(tmp_path, monkeypatch):
    """Comportamento estrito por padrão: sem opt-in, item continua pendente."""
    _gravar_mapa(tmp_path, monkeypatch, {})

    assert app_module._sugestao_por_natureza("industrializacao", "5105") is None


def test_sem_arquivo_nao_sugere_nada(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "NATUREZA_ACUM_PATH", tmp_path / "nao_existe.json")

    assert app_module._sugestao_por_natureza("industrializacao", "5105") is None


def test_natureza_vazia_retorna_none(tmp_path, monkeypatch):
    _gravar_mapa(tmp_path, monkeypatch, {"industrializacao": 1151})

    assert app_module._sugestao_por_natureza("", "5105") is None
    assert app_module._sugestao_por_natureza(None, "5105") is None


def test_nao_mapeada_retorna_none(tmp_path, monkeypatch):
    _gravar_mapa(tmp_path, monkeypatch, {"bonificacao": 1152})

    assert app_module._sugestao_por_natureza("industrializacao", "5105") is None


def test_transferencia_e_ignorada_mesmo_mapeada(tmp_path, monkeypatch):
    """Transferências se resolvem por rotas; o mapeamento por natureza é proibido."""
    _gravar_mapa(tmp_path, monkeypatch, {_NATUREZA_TRANSFERENCIA: 3003})

    assert app_module._sugestao_por_natureza(_NATUREZA_TRANSFERENCIA, "1152") is None


def test_codigo_inexistente_retorna_none(tmp_path, monkeypatch):
    _gravar_mapa(tmp_path, monkeypatch, {"industrializacao": 9999})

    assert app_module._sugestao_por_natureza("industrializacao", "5105") is None


def test_codigo_zero_retorna_none(tmp_path, monkeypatch):
    _gravar_mapa(tmp_path, monkeypatch, {"industrializacao": 0})

    assert app_module._sugestao_por_natureza("industrializacao", "5105") is None


def test_acumulador_incompativel_com_cfop_retorna_none(tmp_path, monkeypatch):
    # 1151 só consta no bloco 'despesas_ativo'; CFOP 1933 é 'servicos_tomados'.
    _gravar_mapa(tmp_path, monkeypatch, {"industrializacao": 1151})

    assert app_module._sugestao_por_natureza("industrializacao", "1933") is None


def test_acumulador_de_transferencia_rejeitado_fora_de_transferencia(tmp_path, monkeypatch):
    """3003 é tipo 'transferencia' e não pode ser usado em industrialização."""
    _gravar_mapa(tmp_path, monkeypatch, {"industrializacao": 3003})

    assert app_module._sugestao_por_natureza("industrializacao", "5105") is None


def test_cfop_entrada_explicito_prevalece(tmp_path, monkeypatch):
    _gravar_mapa(tmp_path, monkeypatch, {"industrializacao": 1151})

    # cfop 5105 com entrada explícita 1933 (serviços) -> incompatível.
    assert app_module._sugestao_por_natureza("industrializacao", "5105", cfop_entrada="1933") is None
    # Sem cfop_entrada, 5105 normaliza para 1105 e é compatível.
    assert app_module._sugestao_por_natureza("industrializacao", "5105")["acumulador_sugerido"] == 1151


def test_cfop_saida_e_normalizado_para_entrada(tmp_path, monkeypatch):
    _gravar_mapa(tmp_path, monkeypatch, {"bonificacao": 1152})

    assert app_module._sugestao_por_natureza("bonificacao", "5901")["acumulador_sugerido"] == 1152


# --------------------------------------------------------------------------
# _sugerir_ajuste_revisao — curto-circuito da natureza
# --------------------------------------------------------------------------

def _registro_ia(monkeypatch, retorno: bool):
    """Substitui `_openrouter_available` por um registrador que falha se chamado."""
    chamado = {"n": 0}

    def _registrar():
        chamado["n"] += 1
        return retorno

    monkeypatch.setattr(app_module, "_openrouter_available", _registrar)
    return chamado


def test_sugerir_ajuste_nao_consulta_ia_quando_natureza_mapeada(tmp_path, monkeypatch):
    _gravar_mapa(tmp_path, monkeypatch, {"industrializacao": 1151})
    chamado = _registro_ia(monkeypatch, True)

    sugestao = app_module._sugerir_ajuste_revisao(
        "00000000000100",
        "00000000000191",
        "FORNECEDOR",
        "5105",
        "39191000",
        "1",
        "FITA ADESIVA",
        natureza="industrializacao",
        regras={"acumulador_padrao": 0},
        clientes=[],
    )

    assert sugestao["modo"] == "natureza"
    assert sugestao["acumulador_sugerido"] == 1151
    assert chamado["n"] == 0, "a natureza mapeada deve curto-circuitar antes da IA"


def test_sugerir_ajuste_sem_mapeamento_seguia_para_ia(tmp_path, monkeypatch):
    """Contrapositivo: sem mapa, a sugestão continua pela rota normal (IA/regras)."""
    _gravar_mapa(tmp_path, monkeypatch, {})
    chamado = _registro_ia(monkeypatch, False)

    app_module._sugerir_ajuste_revisao(
        "00000000000100",
        "00000000000191",
        "FORNECEDOR",
        "5105",
        "39191000",
        "1",
        "FITA ADESIVA",
        natureza="industrializacao",
        regras={"acumulador_padrao": 0},
        clientes=[],
    )

    assert chamado["n"] == 1, "sem opt-in o fluxo deve continuar para IA/heurística"


def test_sugerir_ajuste_transferencia_nao_usa_mapeamento(tmp_path, monkeypatch):
    _gravar_mapa(tmp_path, monkeypatch, {_NATUREZA_TRANSFERENCIA: 3003})

    sugestao = app_module._sugerir_ajuste_revisao(
        "00000000000100",
        "00000000000191",
        "TRANSPORTADORA",
        "1152",
        "12345678",
        "1",
        "MERCADORIA",
        natureza=_NATUREZA_TRANSFERENCIA,
        regras={"acumulador_padrao": 0},
        clientes=[],
    )

    assert sugestao.get("modo") != "natureza"


# --------------------------------------------------------------------------
# _auto_fill_review_rows_with_ai — sem teto de itens na prévia
# --------------------------------------------------------------------------

def _linhas_pendentes(total: int, natureza: str = "industrializacao", cfop: str = "5105") -> list[dict]:
    return [
        {
            "alerta_pendente": True,
            "natureza_fiscal": natureza,
            "cfop": cfop,
            "cfop_entrada": "",
            "ncm": "39191000",
            "codigo_item": str(i),
            "produto": "FITA ADESIVA 48MM",
            "cliente_cnpj": "00000000000191",
            "razao_social": "FORNECEDOR",
        }
        for i in range(total)
    ]


def test_auto_fill_analisa_todas_as_pendencias_sem_teto(tmp_path, monkeypatch):
    """150 pendências (acima do antigo teto de 120) devem ser todas analisadas."""
    _gravar_mapa(tmp_path, monkeypatch, {"industrializacao": 1151})
    linhas = _linhas_pendentes(150)

    resumo = app_module._auto_fill_review_rows_with_ai(
        linhas,
        {"acumulador_padrao": 0},
        cliente_cnpj="00000000000100",
        cliente=None,
        perfil_atividade="",
    )

    assert resumo["executado"] is True
    assert resumo["itens_analisados"] == 150
    assert resumo["sugestoes_aplicadas"] == 150
    assert all(row.get("acumulador_novo") == 1151 for row in linhas)


def test_auto_fill_max_items_explicito_ainda_limita(tmp_path, monkeypatch):
    """`max_items` explícito continua sendo respeitado (o limite saiu do default)."""
    _gravar_mapa(tmp_path, monkeypatch, {"industrializacao": 1151})
    linhas = _linhas_pendentes(30)

    resumo = app_module._auto_fill_review_rows_with_ai(
        linhas,
        {"acumulador_padrao": 0},
        cliente_cnpj="00000000000100",
        cliente=None,
        perfil_atividade="",
        max_items=10,
    )

    assert resumo["itens_analisados"] == 10
    assert resumo["sugestoes_aplicadas"] == 10


def test_auto_fill_sem_sugestao_nao_preenche_e_nao_quebra(tmp_path, monkeypatch):
    _gravar_mapa(tmp_path, monkeypatch, {})
    linhas = _linhas_pendentes(5)

    resumo = app_module._auto_fill_review_rows_with_ai(
        linhas,
        {"acumulador_padrao": 0},
        cliente_cnpj="00000000000100",
        cliente=None,
        perfil_atividade="",
    )

    assert resumo["itens_analisados"] == 5
    assert resumo["sugestoes_aplicadas"] == 0
    assert all("acumulador_novo" not in row for row in linhas)


def test_auto_fill_sem_pendencias_retorna_nao_executado():
    resumo = app_module._auto_fill_review_rows_with_ai(
        [{"alerta_pendente": False}],
        {"acumulador_padrao": 0},
        cliente_cnpj="00000000000100",
        cliente=None,
        perfil_atividade="",
    )

    assert resumo["executado"] is False
    assert resumo["itens_analisados"] == 0


def test_auto_fill_sem_cliente_retorna_nao_executado():
    resumo = app_module._auto_fill_review_rows_with_ai(
        _linhas_pendentes(3),
        {"acumulador_padrao": 0},
        cliente_cnpj="",
        cliente=None,
        perfil_atividade="",
    )

    assert resumo["executado"] is False
