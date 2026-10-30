"""
Testes do cadastro oficial de acumuladores, da matriz CFOP x acumulador,
das rotas de transferência, do pipeline fiscal e do bloqueio de exportação
do TXT, conforme as regras fiscais inegociáveis do projeto.
"""

import json

import pytest

from src import acumuladores_catalog, transferencias
from src.cfop_acumulador_validator import validar_compatibilidade
from src.fiscal_errors import (
    ACUMULADOR_INATIVO,
    ACUMULADOR_INEXISTENTE,
    ACUMULADOR_INVALIDO,
    CFOP_INCOMPATIVEL_COM_ACUMULADOR,
    CONFLITO_DE_REGRAS,
    DOCUMENTO_FORA_DO_ESCOPO,
    TRANSFERENCIA_SEM_REGRA,
)
from src.fiscal_pipeline import avaliar_item, documento_elegivel
from src.nfe_parser import ItemNFe, NotaFiscal
from src.rules_engine import RulesEngine

EMPRESA = "11222333000181"
FORNECEDOR = "99888777000166"
FILIAL_ORIGEM = "22333444000155"


def _item(cfop: str, ncm: str = "12345678", x_prod: str = "Produto teste", c_prod: str = "P1") -> ItemNFe:
    return ItemNFe(
        n_item=1, c_prod=c_prod, x_prod=x_prod, ncm=ncm, cfop=cfop, u_com="UN",
        q_com=1, v_un_com=10, v_prod=10, v_desc=0,
        cst_icms="00", v_bc_icms=0, p_icms=0, v_icms=0, v_outras_icms=0, v_isentas_icms=0,
        cst_ipi="", v_bc_ipi=0, p_ipi=0, v_ipi=0, v_outras_ipi=0, v_isentas_ipi=0,
        cst_pis_cofins="", v_bc_pis_cofins=0, p_pis=0, v_pis=0, p_cofins=0, v_cofins=0,
    )


def _nf(cnpj_emit: str, cnpj_dest: str = EMPRESA, n_nf: str = "1") -> NotaFiscal:
    from datetime import datetime
    return NotaFiscal(
        cnpj_emit=cnpj_emit, razao_social_emit="Fornecedor Teste", uf_emit="SP",
        municipio_emit="São Paulo", endereco_emit="",
        cnpj_dest=cnpj_dest, razao_social_dest="Empresa Teste",
        n_nf=n_nf, serie="1", data_emissao=datetime(2026, 1, 1), situacao=0,
        chave_acesso="1" * 44,
    )


@pytest.fixture()
def rules_path(tmp_path):
    payload = {
        "acumulador_padrao": 0,
        "regras_por_cfop": [
            {"descricao": "Compra normal", "cfop": ["1102"], "acumulador": 1151},
            {"descricao": "Compra interestadual", "cfop": ["2102"], "acumulador": 1152},
            {"descricao": "Compra com ST interna", "cfop": ["1403"], "acumulador": 1402},
            {"descricao": "Compra com ST interestadual", "cfop": ["2403"], "acumulador": 1402},
            {"descricao": "Combustível", "cfop": ["1653"], "acumulador": 1603},
        ],
        "regras_por_fornecedor_cfop": [],
        "regras_por_fornecedor_ncm": [],
        "regras_por_fornecedor": [],
        "regras_por_cfop_ncm": [],
        "regras_especificas": [],
        "regras_por_descricao": [],
    }
    path = tmp_path / "regras.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture()
def engine(rules_path):
    return RulesEngine(str(rules_path))


# ---------------------------------------------------------------------------
# Elegibilidade do documento
# ---------------------------------------------------------------------------

def test_documento_com_empresa_como_emitente_e_rejeitado():
    nf = _nf(cnpj_emit=EMPRESA, cnpj_dest=FORNECEDOR)
    ok, motivo = documento_elegivel(nf, EMPRESA)
    assert not ok
    assert "destinat" in motivo.lower()


def test_documento_com_destinatario_correto_e_elegivel():
    nf = _nf(cnpj_emit=FORNECEDOR, cnpj_dest=EMPRESA)
    ok, _ = documento_elegivel(nf, EMPRESA)
    assert ok


# ---------------------------------------------------------------------------
# Catálogo oficial de acumuladores
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("codigo", [0, -1, "abc", None])
def test_acumulador_invalido_e_rejeitado(codigo):
    ok, erro, _ = acumuladores_catalog.validar_acumulador(codigo)
    assert not ok
    assert erro == ACUMULADOR_INVALIDO


def test_acumulador_inexistente_e_rejeitado():
    ok, erro, _ = acumuladores_catalog.validar_acumulador(999999)
    assert not ok
    assert erro == ACUMULADOR_INEXISTENTE


def test_acumulador_1602_esta_inativo_na_tabela_oficial():
    ok, erro, msg = acumuladores_catalog.validar_acumulador(1602)
    assert not ok
    assert erro == ACUMULADOR_INATIVO
    assert "1603" in msg


def test_acumulador_1603_e_valido_para_combustivel():
    ok, erro, _ = acumuladores_catalog.validar_acumulador(1603)
    assert ok
    assert erro is None


# ---------------------------------------------------------------------------
# Motor de regras: mapeamentos oficiais preservados
# ---------------------------------------------------------------------------

def test_regra_1102_para_1151(engine):
    nf = _nf(FORNECEDOR)
    acumulador = engine.get_accumulator(nf, _item("5102"))
    assert acumulador == 1151


def test_regra_2102_para_1152(engine):
    nf = _nf(FORNECEDOR)
    acumulador = engine.get_accumulator(nf, _item("6102"))
    assert acumulador == 1152


def test_regra_1403_2403_para_1402(engine):
    nf = _nf(FORNECEDOR)
    assert engine.get_accumulator(nf, _item("5403")) == 1402
    assert engine.get_accumulator(nf, _item("6403")) == 1402


def test_regra_1653_para_1603(engine):
    nf = _nf(FORNECEDOR)
    assert engine.get_accumulator(nf, _item("5653")) == 1603


# ---------------------------------------------------------------------------
# Compatibilidade CFOP x acumulador
# ---------------------------------------------------------------------------

def test_1102_incompativel_com_1603_sem_excecao():
    resultado = validar_compatibilidade("1102", 1603)
    assert not resultado.ok
    assert resultado.codigo_erro == CFOP_INCOMPATIVEL_COM_ACUMULADOR


def test_1102_incompativel_com_1603_aceito_com_excecao_aprovada():
    resultado = validar_compatibilidade("1102", 1603, excecao_aprovada=True)
    assert resultado.ok


def test_1653_com_acumulador_1602_e_bloqueado_mesmo_com_1603_valido():
    resultado = validar_compatibilidade("1653", 1602)
    # 1602 é inválido no catálogo oficial (inativo) — bloqueado antes mesmo
    # de qualquer regra específica de CFOP.
    assert not resultado.ok
    assert resultado.codigo_erro == ACUMULADOR_INATIVO


def test_1102_aceita_1151():
    resultado = validar_compatibilidade("1102", 1151)
    assert resultado.ok


def test_sugestao_contextual_valida_complementa_ausencia_de_regra(engine):
    nf = _nf(FORNECEDOR)
    resultado = avaliar_item(
        nf, _item("5102"), engine, EMPRESA,
        acumulador_sugerido=1151,
        motivo_sugerido="Sugestão automática validada",
    )
    assert resultado.status == "ok"
    assert resultado.acumulador == 1151


def test_sugestao_contextual_incompativel_continua_bloqueada(engine):
    nf = _nf(FORNECEDOR)
    resultado = avaliar_item(
        nf, _item("5551"), engine, EMPRESA,
        acumulador_sugerido=1151,
        motivo_sugerido="Sugestão automática inválida",
    )
    assert resultado.status == "pendente"
    assert resultado.codigo_erro == CFOP_INCOMPATIVEL_COM_ACUMULADOR


def test_2102_aceita_1152():
    resultado = validar_compatibilidade("2102", 1152)
    assert resultado.ok


def test_1403_e_2403_aceitam_1402():
    assert validar_compatibilidade("1403", 1402).ok
    assert validar_compatibilidade("2403", 1402).ok


def test_ativo_1551_2551_aceitam_apenas_tipo_ativo():
    # 2114 = BENS DE NATUREZA PERMANENTE (tipo ativo no catálogo seed).
    assert validar_compatibilidade("1551", 2114).ok
    # 1151 é do tipo mercadoria — não pode ser usado em CFOP de ativo.
    resultado = validar_compatibilidade("2551", 1151)
    assert not resultado.ok
    assert resultado.codigo_erro == CFOP_INCOMPATIVEL_COM_ACUMULADOR


def test_acumulador_transferencia_nao_pode_ser_usado_fora_de_transferencia():
    # 3003 é um acumulador de transferência (F.3).
    resultado = validar_compatibilidade("1102", 3003, natureza="compra_comercializacao")
    assert not resultado.ok
    assert resultado.codigo_erro == CFOP_INCOMPATIVEL_COM_ACUMULADOR


# ---------------------------------------------------------------------------
# Transferências
# ---------------------------------------------------------------------------

def test_transferencia_5152_sem_rota_gera_pendencia(tmp_path):
    rotas_path = tmp_path / "rotas_transferencia.json"
    with pytest.raises(Exception) as excinfo:
        transferencias.resolver_transferencia(
            empresa_cnpj=EMPRESA,
            cnpj_origem=FILIAL_ORIGEM,
            cnpj_destino=EMPRESA,
            cfop_entrada="1152",
            path=rotas_path,
        )
    assert "TRANSFERENCIA_SEM_REGRA" in str(excinfo.value)


def test_transferencia_5152_com_rota_cadastrada_resolve_acumulador(tmp_path):
    rotas_path = tmp_path / "rotas_transferencia.json"
    transferencias.registrar_rota(
        empresa_cnpj=EMPRESA,
        cnpj_origem=FILIAL_ORIGEM,
        cnpj_destino=EMPRESA,
        cfop_entrada="1152",
        acumulador=3003,
        usuario="contador.teste",
        motivo="Rota matriz->filial homologada pelo contador.",
        path=rotas_path,
    )
    acumulador, motivo = transferencias.resolver_transferencia(
        empresa_cnpj=EMPRESA,
        cnpj_origem=FILIAL_ORIGEM,
        cnpj_destino=EMPRESA,
        cfop_entrada="1152",
        path=rotas_path,
    )
    assert acumulador == 3003
    assert "transferência" in motivo.lower()


def test_transferencia_rota_coringa_por_raiz_resolve(tmp_path):
    rotas_path = tmp_path / "rotas_transferencia.json"
    # Rota coringa: raiz da empresa (8 dígitos) + CFOP, origem/destino vazios.
    transferencias.registrar_rota(
        empresa_cnpj="11222333",
        cnpj_origem="",
        cnpj_destino="",
        cfop_entrada="1152",
        acumulador=3003,
        usuario="contador.teste",
        motivo="Rota coringa empresa+CFOP (todas as filiais).",
        path=rotas_path,
    )
    acumulador, _ = transferencias.resolver_transferencia(
        empresa_cnpj=EMPRESA,  # 11222333000181 -> casa com a raiz 11222333
        cnpj_origem=FILIAL_ORIGEM,
        cnpj_destino=EMPRESA,
        cfop_entrada="1152",
        path=rotas_path,
    )
    assert acumulador == 3003


def test_rota_exata_tem_precedencia_sobre_rota_coringa(tmp_path):
    rotas_path = tmp_path / "rotas_transferencia.json"
    transferencias.registrar_rota(
        empresa_cnpj="11222333", cnpj_origem="", cnpj_destino="", cfop_entrada="1152",
        acumulador=3003, usuario="contador.teste", motivo="coringa", path=rotas_path,
    )
    transferencias.registrar_rota(
        empresa_cnpj=EMPRESA, cnpj_origem=FILIAL_ORIGEM, cnpj_destino=EMPRESA,
        cfop_entrada="1152", acumulador=3004, usuario="contador.teste",
        motivo="rota exata", path=rotas_path,
    )
    acumulador, _ = transferencias.resolver_transferencia(
        empresa_cnpj=EMPRESA, cnpj_origem=FILIAL_ORIGEM, cnpj_destino=EMPRESA,
        cfop_entrada="1152", path=rotas_path,
    )
    assert acumulador == 3004


def test_rota_inativa_e_ignorada_em_favor_da_coringa_ativa(tmp_path):
    rotas_path = tmp_path / "rotas_transferencia.json"
    transferencias.registrar_rota(
        empresa_cnpj="11222333", cnpj_origem="", cnpj_destino="", cfop_entrada="1152",
        acumulador=3003, usuario="contador.teste", motivo="coringa ativa", path=rotas_path,
    )
    transferencias.registrar_rota(
        empresa_cnpj=EMPRESA, cnpj_origem=FILIAL_ORIGEM, cnpj_destino=EMPRESA,
        cfop_entrada="1152", acumulador=3004, usuario="contador.teste",
        motivo="exata desativada", ativo=False, path=rotas_path,
    )
    acumulador, _ = transferencias.resolver_transferencia(
        empresa_cnpj=EMPRESA, cnpj_origem=FILIAL_ORIGEM, cnpj_destino=EMPRESA,
        cfop_entrada="1152", path=rotas_path,
    )
    assert acumulador == 3003


def test_coringa_de_cfop_diferente_nao_casa(tmp_path):
    rotas_path = tmp_path / "rotas_transferencia.json"
    transferencias.registrar_rota(
        empresa_cnpj="11222333", cnpj_origem="", cnpj_destino="", cfop_entrada="1152",
        acumulador=3003, usuario="contador.teste", motivo="coringa", path=rotas_path,
    )
    with pytest.raises(Exception) as excinfo:
        transferencias.resolver_transferencia(
            empresa_cnpj=EMPRESA, cnpj_origem=FILIAL_ORIGEM, cnpj_destino=EMPRESA,
            cfop_entrada="1153", path=rotas_path,
        )
    assert "TRANSFERENCIA_SEM_REGRA" in str(excinfo.value)


def test_registrar_rota_exige_usuario_e_motivo(tmp_path):
    rotas_path = tmp_path / "rotas_transferencia.json"
    with pytest.raises(ValueError):
        transferencias.registrar_rota(
            empresa_cnpj=EMPRESA, cnpj_origem=FILIAL_ORIGEM, cnpj_destino=EMPRESA,
            cfop_entrada="1152", acumulador=3003, usuario="", motivo="x", path=rotas_path,
        )
    with pytest.raises(ValueError):
        transferencias.registrar_rota(
            empresa_cnpj=EMPRESA, cnpj_origem=FILIAL_ORIGEM, cnpj_destino=EMPRESA,
            cfop_entrada="1152", acumulador=3003, usuario="user", motivo="", path=rotas_path,
        )


# ---------------------------------------------------------------------------
# Pipeline completo (avaliar_item)
# ---------------------------------------------------------------------------

def test_pipeline_rejeita_documento_com_empresa_emitente(engine):
    nf = _nf(cnpj_emit=EMPRESA, cnpj_dest=FORNECEDOR)
    resultado = avaliar_item(nf, _item("5102"), engine, EMPRESA)
    assert resultado.status == "pendente"
    assert resultado.codigo_erro == DOCUMENTO_FORA_DO_ESCOPO


def test_pipeline_item_ativo_em_1551_2551(engine, tmp_path):
    nf = _nf(FORNECEDOR)
    # Regra ad-hoc: CFOP 1551 (mirror de 5551) -> acumulador de ativo.
    engine.config.setdefault("regras_por_cfop", []).insert(
        0, {"descricao": "Ativo imobilizado", "cfop": ["5551"], "acumulador": 2114}
    )
    resultado = avaliar_item(nf, _item("5551"), engine, EMPRESA)
    assert resultado.status == "ok"
    assert resultado.acumulador == 2114
    assert resultado.natureza == "ativo_imobilizado"


def test_pipeline_transferencia_sem_rota_gera_pendencia_e_nao_sugere_compra(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(transferencias, "ROTAS_PATH", tmp_path / "rotas_transferencia.json")
    nf = _nf(cnpj_emit=FILIAL_ORIGEM, cnpj_dest=EMPRESA)
    resultado = avaliar_item(nf, _item("5152"), engine, EMPRESA)
    assert resultado.status == "pendente"
    assert resultado.codigo_erro == TRANSFERENCIA_SEM_REGRA
    assert resultado.acumulador != 1151
    assert resultado.acumulador != 1152


def test_pipeline_transferencia_com_rota_cadastrada(engine, tmp_path, monkeypatch):
    rotas_path = tmp_path / "rotas_transferencia.json"
    monkeypatch.setattr(transferencias, "ROTAS_PATH", rotas_path)
    transferencias.registrar_rota(
        empresa_cnpj=EMPRESA, cnpj_origem=FILIAL_ORIGEM, cnpj_destino=EMPRESA,
        cfop_entrada="1152", acumulador=3003, usuario="contador.teste",
        motivo="Rota homologada.", path=rotas_path,
    )
    nf = _nf(cnpj_emit=FILIAL_ORIGEM, cnpj_dest=EMPRESA)
    resultado = avaliar_item(nf, _item("5152"), engine, EMPRESA)
    assert resultado.status == "ok"
    assert resultado.acumulador == 3003
    assert resultado.natureza == "transferencia"


def test_exportacao_bloqueia_item_pendente_sem_acumulador_contextual(engine, monkeypatch):
    import app as app_module

    monkeypatch.setattr(app_module, "_load_rules", lambda: {"acumulador_padrao": 0})
    monkeypatch.setattr(app_module, "_load_clients", lambda: [{"cnpj": EMPRESA, "ativo": True}])
    nf = _nf(FORNECEDOR)
    nf.itens = [_item("5105")]
    with pytest.raises(ValueError, match="pendentes de revisão"):
        app_module._validate_export_ready([nf], engine, EMPRESA)


def test_exportacao_permite_item_com_regra_contextual(engine, monkeypatch):
    import app as app_module

    monkeypatch.setattr(app_module, "_load_rules", lambda: {"acumulador_padrao": 0})
    monkeypatch.setattr(app_module, "_load_clients", lambda: [{"cnpj": EMPRESA, "ativo": True}])
    nf = _nf(FORNECEDOR)
    nf.itens = [_item("5102")]
    app_module._validate_export_ready([nf], engine, EMPRESA)


def test_conflito_entre_regras_de_mesma_prioridade(rules_path):
    payload = json.loads(rules_path.read_text(encoding="utf-8"))
    payload["regras_por_cfop"] = [
        {"descricao": "Regra A", "cfop": ["1102"], "acumulador": 1151},
        {"descricao": "Regra B conflitante", "cfop": ["1102"], "acumulador": 2115},
    ]
    rules_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    engine = RulesEngine(str(rules_path))

    nf = _nf(FORNECEDOR)
    resultado = avaliar_item(nf, _item("5102"), engine, EMPRESA)
    assert resultado.status == "conflito"
    assert resultado.codigo_erro == CONFLITO_DE_REGRAS


def test_sugestao_nao_abafa_conflito_de_regras(rules_path):
    payload = json.loads(rules_path.read_text(encoding="utf-8"))
    payload["regras_por_cfop"] = [
        {"descricao": "Regra A", "cfop": ["1102"], "acumulador": 1151},
        {"descricao": "Regra B conflitante", "cfop": ["1102"], "acumulador": 2115},
    ]
    rules_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    engine = RulesEngine(str(rules_path))
    resultado = avaliar_item(
        _nf(FORNECEDOR), _item("5102"), engine, EMPRESA,
        acumulador_sugerido=1151,
    )
    assert resultado.status == "conflito"
    assert resultado.codigo_erro == CONFLITO_DE_REGRAS


def test_regra_especifica_prevalece_sobre_regra_geral(rules_path):
    payload = json.loads(rules_path.read_text(encoding="utf-8"))
    payload["regras_por_fornecedor_cfop"] = [
        {"descricao": "Regra específica do fornecedor", "cnpj": FORNECEDOR, "cfop": ["1102"], "acumulador": 1151},
    ]
    rules_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    engine = RulesEngine(str(rules_path))

    nf = _nf(FORNECEDOR)
    resultado = avaliar_item(nf, _item("5102"), engine, EMPRESA)
    assert resultado.status == "ok"
    assert resultado.acumulador == 1151
    assert "CNPJ+CFOP" in resultado.motivo
