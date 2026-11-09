import json
from datetime import datetime

import pytest

import app as app_module
from src import transferencias
from src.nfe_parser import ItemNFe, NotaFiscal
from src.rules_engine import RulesEngine


EMPRESA = "11222333000181"
FORNECEDOR = "22333444000155"


def _item(cfop: str = "5152") -> ItemNFe:
    return ItemNFe(
        n_item=1,
        c_prod="P1",
        x_prod="Produto transferido",
        ncm="12345678",
        cfop=cfop,
        u_com="UN",
        q_com=1,
        v_un_com=10,
        v_prod=10,
        v_desc=0,
        cst_icms="00",
        v_bc_icms=0,
        p_icms=0,
        v_icms=0,
        v_outras_icms=0,
        v_isentas_icms=0,
        cst_ipi="",
        v_bc_ipi=0,
        p_ipi=0,
        v_ipi=0,
        v_outras_ipi=0,
        v_isentas_ipi=0,
        cst_pis_cofins="",
        v_bc_pis_cofins=0,
        p_pis=0,
        v_pis=0,
        p_cofins=0,
        v_cofins=0,
    )


def _nota() -> NotaFiscal:
    return NotaFiscal(
        cnpj_emit=FORNECEDOR,
        razao_social_emit="Fornecedor Teste",
        uf_emit="SP",
        municipio_emit="São Paulo",
        endereco_emit="",
        cnpj_dest=EMPRESA,
        razao_social_dest="Empresa Teste",
        n_nf="100",
        serie="1",
        data_emissao=datetime(2026, 1, 1),
        situacao=0,
        chave_acesso="1" * 44,
        itens=[_item()],
    )


def _ajuste(acumulador: int = 3003) -> dict:
    return {
        "process_cliente_cnpj": EMPRESA,
        "cnpj": FORNECEDOR,
        "cliente_cnpj": FORNECEDOR,
        "n_nf": "100",
        "serie": "1",
        "item_indice": 1,
        "cfop": "5152",
        "ncm": "12345678",
        "codigo_item": "P1",
        "acumulador_atual": 0,
        "acumulador_novo": acumulador,
        "motivo": "Rota confirmada na revisão.",
    }


@pytest.fixture
def engine(tmp_path):
    rules_path = tmp_path / "regras.json"
    rules_path.write_text(json.dumps({"acumulador_padrao": 0}), encoding="utf-8")
    return RulesEngine(str(rules_path))


def test_revisao_aceita_transferencia_e_grava_rota_exata(
    tmp_path, monkeypatch, engine
):
    rotas_path = tmp_path / "rotas_transferencia.json"
    monkeypatch.setattr(transferencias, "ROTAS_PATH", rotas_path)
    nf = _nota()
    ajustes = app_module._validar_ajustes_da_revisao(
        [nf],
        [_ajuste()],
        EMPRESA,
        engine,
    )

    assert ajustes[0]["natureza_fiscal"] == "transferencia"
    assert ajustes[0]["cfop_entrada"] == "1152"
    assert app_module._manual_adjustments_to_suggestions(ajustes) == []
    assert app_module._aplicar_rotas_transferencia_confirmadas(
        ajustes,
        empresa_cnpj=EMPRESA,
        usuario="revisor",
    ) == 1

    rota = transferencias.carregar_rotas(rotas_path)[0]
    assert rota["empresa_cnpj"] == EMPRESA
    assert rota["cnpj_origem"] == FORNECEDOR
    assert rota["cnpj_destino"] == EMPRESA
    assert rota["cfop_entrada"] == "1152"
    assert rota["acumulador"] == 3003
    assert transferencias.resolver_transferencia(
        empresa_cnpj=EMPRESA,
        cnpj_origem=FORNECEDOR,
        cnpj_destino=EMPRESA,
        cfop_entrada="1152",
        path=rotas_path,
    )[0] == 3003


def test_revisao_rejeita_acumulador_de_compra_em_transferencia(
    tmp_path, monkeypatch, engine
):
    monkeypatch.setattr(
        transferencias,
        "ROTAS_PATH",
        tmp_path / "rotas_transferencia.json",
    )

    with pytest.raises(ValueError, match="tipo transferência"):
        app_module._validar_ajustes_da_revisao(
            [_nota()],
            [_ajuste(1152)],
            EMPRESA,
            engine,
        )


def test_sugestao_por_linha_valida_transferencia_sem_rota(
    monkeypatch,
):
    argumentos = {}
    monkeypatch.setattr(app_module, "_load_rules", lambda: {})
    monkeypatch.setattr(app_module, "_load_clients", lambda: [])
    monkeypatch.setattr(
        app_module,
        "_sugerir_ajuste_revisao",
        lambda *args, **kwargs: (
            argumentos.update(kwargs)
            or {
                "acumulador_sugerido": 3003,
                "motivo_sugerido": "Rota de transferência",
                "modo": "heuristica",
            }
        ),
    )
    monkeypatch.setattr(
        app_module,
        "_avaliar_item_fiscal",
        lambda *_args, **_kwargs: pytest.fail(
            "transferência deve validar pelo tipo e pelo CFOP, não por regra comum"
        ),
    )

    endpoint = app_module.api_processar_sugerir_ajuste
    while hasattr(endpoint, "__wrapped__"):
        endpoint = endpoint.__wrapped__

    with app_module.app.test_request_context(
        "/api/processar/sugerir-ajuste",
        method="POST",
        json={
            "cliente_cnpj": EMPRESA,
            "cnpj": FORNECEDOR,
            "cfop": "5152",
            "cfop_entrada": "1152",
            "ncm": "12345678",
        },
    ):
        response = endpoint()

    resultado = response.get_json()
    assert argumentos["cfop_entrada"] == "1152"
    assert resultado["acumulador_sugerido"] == 3003
    assert resultado["cfop_entrada_sugerido"] == "1152"


def test_revisao_rejeita_dois_acumuladores_para_a_mesma_rota():
    ajustes = [
        {
            **_ajuste(3003),
            "natureza_fiscal": "transferencia",
            "cfop_entrada": "1152",
        },
        {
            **_ajuste(3004),
            "natureza_fiscal": "transferencia",
            "cfop_entrada": "1152",
        },
    ]

    with pytest.raises(ValueError, match="Ajustes conflitantes"):
        app_module._aplicar_rotas_transferencia_confirmadas(
            ajustes,
            empresa_cnpj=EMPRESA,
            usuario="revisor",
        )
