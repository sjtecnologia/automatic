"""
Regressão de `_infer_item_usage` (contexto do prompt da IA).

A função referenciava `cfop_consumo_prod` sem definição: para qualquer item sem
evidência textual/NCM o Python levantava NameError, o try/except da sugestão
engolia o erro e a IA nunca era consultada para aquela linha.
"""

import app as app_module


def _uso(cfop: str, produto: str = "", ncm: str = "") -> str:
    return app_module._infer_item_usage(
        {"cfop": cfop, "ncm": ncm, "x_prod": produto, "codigo_item": "1",
         "cnpj": "99888777000166", "razao_social": "FORNECEDOR"}
    )


def test_sem_evidencia_nao_levanta_erro():
    # Caso que quebrava: scores zerados e CFOP fora de cfop_consumo.
    assert _uso("5105", "FITA ADESIVA 48MM", "39191000") == "indefinido"


def test_cfop_de_uso_e_consumo_retorna_consumo():
    # 5.556/1.407/5.409 espelham para a forma de entrada equivalente.
    assert _uso("5556") == "consumo"
    assert _uso("1407") == "consumo"
    assert _uso("5409") == "consumo"


def test_cfop_ja_normalizado_continua_funcionando():
    assert _uso("1556") == "consumo"


def test_descricao_de_combustivel_vence_cfop():
    assert _uso("5102", "GASOLINA ADITIVADA", "27101210") == "consumo"
