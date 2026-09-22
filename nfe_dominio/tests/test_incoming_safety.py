from pathlib import Path

import app as app_module
from src.dominio_generator import gerar_txt
from src.nfe_parser import cfop_para_entrada, parse_nfe_xml
from src.rules_engine import RulesEngine


CLIENTE = "12345678000190"
FORNECEDOR = "98765432000110"


def _nfe_xml(
    emitente: str,
    destinatario: str = CLIENTE,
    chave: str = "1" * 44,
    cfop: str = "5102",
) -> str:
    dest = f"<dest><CNPJ>{destinatario}</CNPJ><xNome>Cliente</xNome></dest>" if destinatario else ""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe">
  <NFe><infNFe Id="NFe{chave}">
    <ide><mod>55</mod><serie>1</serie><nNF>10</nNF><dhEmi>2026-08-01T10:00:00-03:00</dhEmi></ide>
    <emit><CNPJ>{emitente}</CNPJ><xNome>Fornecedor</xNome><enderEmit><UF>SP</UF><xMun>São Paulo</xMun></enderEmit></emit>
    {dest}
    <det nItem="1"><prod><cProd>A1</cProd><xProd>Produto</xProd><NCM>12345678</NCM><CFOP>{cfop}</CFOP><uCom>UN</uCom><qCom>1</qCom><vUnCom>10</vUnCom><vProd>10</vProd></prod><imposto/></det>
  </infNFe></NFe>
  <protNFe><infProt><cStat>100</cStat></infProt></protNFe>
</nfeProc>"""


def _cancelamento_xml(chave: str = "1" * 44) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<procEventoNFe xmlns="http://www.portalfiscal.inf.br/nfe">
  <evento><infEvento Id="ID110111{chave}01"><tpEvento>110111</tpEvento><chNFe>{chave}</chNFe></infEvento></evento>
  <retEvento><infEvento><cStat>135</cStat><tpEvento>110111</tpEvento><chNFe>{chave}</chNFe></infEvento></retEvento>
</procEventoNFe>"""


def _mock_cliente(monkeypatch):
    monkeypatch.setattr(app_module, "_load_clients", lambda: [{"cnpj": CLIENTE, "ativo": True}])


def test_parser_accepts_only_exact_recipient(monkeypatch, tmp_path):
    _mock_cliente(monkeypatch)
    entrada = tmp_path / "entrada.xml"
    saida = tmp_path / "saida.xml"
    sem_dest = tmp_path / "sem_dest.xml"
    entrada.write_text(_nfe_xml(FORNECEDOR), encoding="utf-8")
    saida.write_text(_nfe_xml(CLIENTE, FORNECEDOR, "2" * 44), encoding="utf-8")
    sem_dest.write_text(_nfe_xml(FORNECEDOR, "", "3" * 44), encoding="utf-8")

    notas, erros = app_module._parse_xml_notes([entrada, saida, sem_dest], CLIENTE)

    assert not erros
    assert len(notas) == 1
    assert notas[0].cnpj_emit == FORNECEDOR
    assert notas[0].cnpj_dest == CLIENTE


def test_client_is_mandatory(monkeypatch):
    monkeypatch.setattr(app_module, "_load_clients", lambda: [])
    try:
        app_module._parse_xml_notes([], "")
    except ValueError as exc:
        assert "Selecione um cliente" in str(exc)
    else:
        raise AssertionError("processamento sem cliente deveria ser bloqueado")


def test_authorized_cancellation_event_marks_note(monkeypatch, tmp_path):
    _mock_cliente(monkeypatch)
    nota = tmp_path / "nota.xml"
    evento = tmp_path / "evento.xml"
    nota.write_text(_nfe_xml(FORNECEDOR), encoding="utf-8")
    evento.write_text(_cancelamento_xml(), encoding="utf-8")

    notas, erros = app_module._parse_xml_notes([nota, evento], CLIENTE)

    assert not erros
    assert len(notas) == 1
    assert notas[0].situacao == 2


def test_cfop_is_converted_to_entry_perspective():
    assert cfop_para_entrada("5102") == "1102"
    assert cfop_para_entrada("6102") == "2102"
    assert cfop_para_entrada("5556") == "1556"
    assert cfop_para_entrada("6556") == "2556"
    assert cfop_para_entrada("1102") == "1102"
    assert cfop_para_entrada("5101") == "1101"
    assert cfop_para_entrada("5101", 2115) == "1556"
    assert cfop_para_entrada("6101", 2115) == "2556"


def test_txt_has_33_fields_and_entry_cfop(tmp_path):
    xml = tmp_path / "nota.xml"
    saida = tmp_path / "saida.txt"
    xml.write_text(_nfe_xml(FORNECEDOR), encoding="utf-8")
    nota = parse_nfe_xml(str(xml))

    class Engine:
        @staticmethod
        def explain_accumulator(nf, item):
            return 1151, "Teste"

    gerar_txt([nota], Engine(), str(saida), encoding="utf-8")
    linhas = saida.read_text(encoding="utf-8").splitlines()
    campos = linhas[1].split(";")
    assert len(campos) == 33
    assert campos[10] == "1102"


def test_uso_consumo_reclassifies_cfop_5101_as_1556_in_txt(tmp_path):
    xml = tmp_path / "uso_consumo.xml"
    saida = tmp_path / "uso_consumo.txt"
    xml.write_text(_nfe_xml(FORNECEDOR, cfop="5101"), encoding="utf-8")
    nota = parse_nfe_xml(str(xml))

    class Engine:
        @staticmethod
        def explain_accumulator(nf, item):
            return 2115, "Uso e consumo"

    gerar_txt([nota], Engine(), str(saida), encoding="utf-8")

    campos = saida.read_text(encoding="utf-8").splitlines()[1].split(";")
    assert campos[9] == "2115"
    assert campos[10] == "1556"


def test_fenix_fertilizer_rule_is_applied_during_processing(tmp_path):
    xml = tmp_path / "nf_70380.xml"
    xml.write_text(
        _nfe_xml("10363747000168", destinatario="34482371000179", cfop="5101")
        .replace("<NCM>12345678</NCM>", "<NCM>31043090</NCM>")
        .replace("<cProd>A1</cProd>", "<cProd>000004</cProd>")
        .replace("<xProd>Produto</xProd>", "<xProd>CODIPA SILINTEC 5 LT</xProd>"),
        encoding="utf-8",
    )
    nota = parse_nfe_xml(str(xml))
    engine = RulesEngine(str(app_module.RULES_PATH))
    engine.set_context(cliente_cnpj="34482371000179")

    acumulador, motivo = engine.explain_accumulator(nota, nota.itens[0])

    assert acumulador == 2115
    assert "Regra específica" in motivo
    assert cfop_para_entrada(nota.itens[0].cfop, acumulador) == "1556"


def test_business_profile_classifies_resale_before_ai(tmp_path):
    xml = tmp_path / "revenda.xml"
    xml.write_text(_nfe_xml(FORNECEDOR, cfop="5101"), encoding="utf-8")
    nota = parse_nfe_xml(str(xml))
    engine = RulesEngine(str(app_module.RULES_PATH))
    engine.set_context(perfil_atividade="revenda")

    acumulador, motivo = engine.explain_accumulator(nota, nota.itens[0])

    assert acumulador == 1151
    assert "Perfil revenda" in motivo
    assert cfop_para_entrada("5101", acumulador) == "1102"


def test_service_profile_classifies_consumption_before_ai(tmp_path):
    xml = tmp_path / "consumo.xml"
    xml.write_text(_nfe_xml(FORNECEDOR, cfop="5405"), encoding="utf-8")
    nota = parse_nfe_xml(str(xml))
    engine = RulesEngine(str(app_module.RULES_PATH))
    engine.set_context(perfil_atividade="uso_consumo")

    acumulador, motivo = engine.explain_accumulator(nota, nota.itens[0])

    assert acumulador == 2115
    assert "Perfil uso_consumo" in motivo
    assert cfop_para_entrada("5405", acumulador) == "1407"


def test_learned_description_does_not_match_only_generic_word(tmp_path):
    xml = tmp_path / "generico.xml"
    xml.write_text(
        _nfe_xml(FORNECEDOR, cfop="5405").replace(
            "<xProd>Produto</xProd>",
            "<xProd>PRODUTO PARA VENDA</xProd>",
        ),
        encoding="utf-8",
    )
    nota = parse_nfe_xml(str(xml))
    engine = RulesEngine(str(app_module.RULES_PATH))
    engine.set_context(perfil_atividade="revenda")

    acumulador, motivo = engine.explain_accumulator(nota, nota.itens[0])

    assert acumulador == 1402
    assert "Regra Descrição" not in motivo
