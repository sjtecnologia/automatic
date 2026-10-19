import io
import shutil
from pathlib import Path

from werkzeug.datastructures import MultiDict

import app as app_module
from src import sefaz_downloader


def test_preview_keeps_all_review_rows(monkeypatch, tmp_path):
    monkeypatch.setattr(app_module, "_parse_xml_notes", lambda xml_files, cliente_cnpj="": ([{"id": 1}], []))
    monkeypatch.setattr(app_module, "_load_rules", lambda: {"acumulador_padrao": 0})
    monkeypatch.setattr(app_module, "_load_clients", lambda: [])
    monkeypatch.setattr(app_module, "_infer_profile_from_cnaes", lambda cliente: {"perfil": ""})
    monkeypatch.setattr(
        app_module,
        "_build_audit_report",
        lambda *args, **kwargs: {"arquivo": "audit.csv", "path": tmp_path / "audit.csv", "total": 1, "pendentes": 0},
    )
    monkeypatch.setattr(
        app_module,
        "RulesEngine",
        lambda *args, **kwargs: type("Engine", (), {"set_context": lambda self, **_: None})(),
    )
    monkeypatch.setattr(app_module, "_build_review_rows", lambda *args, **kwargs: [{"id": i} for i in range(300)])
    monkeypatch.setattr(
        app_module,
        "_auto_fill_review_rows_with_ai",
        lambda *args, **kwargs: {"executado": False, "itens_analisados": 0, "sugestoes_aplicadas": 0, "aviso": ""},
    )

    payload = app_module._build_processing_preview(["fake.xml"], "utf-8", cliente_cnpj="")

    assert payload["review_total"] == 300
    assert len(payload["review_rows"]) == 300


def test_preview_autofill_sem_teto_de_itens(monkeypatch, tmp_path):
    """A prévia não pode reintroduzir o antigo `max_items=120` (teto de itens)."""
    chamadas: list[dict] = []

    def _registrar(rows, regras, **kwargs):
        chamadas.append(kwargs)
        return {"executado": False, "itens_analisados": 0, "sugestoes_aplicadas": 0, "aviso": ""}

    monkeypatch.setattr(app_module, "_parse_xml_notes", lambda xml_files, cliente_cnpj="": ([{"id": 1}], []))
    monkeypatch.setattr(app_module, "_load_rules", lambda: {"acumulador_padrao": 0})
    monkeypatch.setattr(app_module, "_load_clients", lambda: [])
    monkeypatch.setattr(app_module, "_infer_profile_from_cnaes", lambda cliente: {"perfil": ""})
    monkeypatch.setattr(
        app_module,
        "_build_audit_report",
        lambda *args, **kwargs: {"arquivo": "audit.csv", "path": tmp_path / "audit.csv", "total": 1, "pendentes": 0},
    )
    monkeypatch.setattr(
        app_module,
        "RulesEngine",
        lambda *args, **kwargs: type("Engine", (), {"set_context": lambda self, **_: None})(),
    )
    monkeypatch.setattr(app_module, "_build_review_rows", lambda *args, **kwargs: [{"id": i, "alerta_pendente": True} for i in range(300)])
    monkeypatch.setattr(app_module, "_auto_fill_review_rows_with_ai", _registrar)

    app_module._build_processing_preview(["fake.xml"], "utf-8", cliente_cnpj="")

    assert chamadas, "a prévia deve disparar o auto-fill"
    # `max_items` ausente ou 0 == analisar TODAS as pendências (default ilimitado).
    assert chamadas[0].get("max_items", 0) == 0


def test_uploaded_certificate_survives_scan_until_import(monkeypatch):
    captured = {}

    def fake_scan(upload_dir):
        cert_path = next(upload_dir.rglob("*.pfx"))
        captured["upload_dir"] = upload_dir
        return ([{
            "cnpj": "19508022000195",
            "cert_encontrado": True,
            "cert_arquivo": str(cert_path),
        }], [], upload_dir)

    monkeypatch.setattr(app_module, "_scan_clients_from_base_dir", fake_scan)
    endpoint = app_module.scan_clients_from_uploaded_folder
    while hasattr(endpoint, "__wrapped__"):
        endpoint = endpoint.__wrapped__

    payload = MultiDict([
        ("files", (io.BytesIO(b"certificate-bytes"), "cliente_19508022000195.pfx")),
        ("rel_paths", "03 - EMPRESAS ATIVAS/CLIENTE/01 - Legalização/13 - CERTIFICADO DIGITAL/cliente_19508022000195.pfx"),
    ])
    try:
        with app_module.app.test_request_context(
            "/api/clientes/importar/scan-upload",
            method="POST",
            data=payload,
        ):
            response = endpoint()

        cert_path = Path(response.get_json()["clientes"][0]["cert_arquivo"])
        assert cert_path.is_file()
    finally:
        if captured.get("upload_dir"):
            shutil.rmtree(captured["upload_dir"], ignore_errors=True)


def test_certificate_filename_does_not_infer_year_or_cnpj_as_password():
    assert app_module._extract_password_from_cert_filename(Path("empresa_2026.pfx")) == ""
    assert app_module._extract_password_from_cert_filename(Path("empresa_19508022000195.pfx")) == ""
    assert app_module._extract_password_from_cert_filename(Path("empresa_senha=Segredo@123.pfx")) == "Segredo@123"


def test_certificate_filename_accepts_unlabelled_final_token():
    assert app_module._extract_password_from_cert_filename(Path("empresa-Usar@123.pfx")) == "Usar@123"


def test_password_txt_with_only_password_is_a_candidate():
    assert app_module._extract_password_candidates_from_text("SenhaDoTxt@123\n") == ["SenhaDoTxt@123"]


def test_password_txt_accepts_special_characters():
    assert app_module._extract_password_candidates_from_text("Senha: A/b|#2026\n") == ["A/b|#2026"]


def test_filename_year_is_tried_only_when_certificate_confirms_it(monkeypatch, tmp_path):
    cert = tmp_path / "empresa_19508022000195 - 2026.pfx"
    cert.write_bytes(b"not-a-real-pfx")
    monkeypatch.setattr(
        app_module,
        "verificar_certificado",
        lambda _path, password: {"ok": password == "2026"},
    )

    password, source, info = app_module._find_valid_cert_password(tmp_path, cert)

    assert password == "2026"
    assert source == "nome_arquivo"
    assert info and info["ok"]


def test_scan_associates_certificate_folder_to_existing_client_by_name(monkeypatch, tmp_path):
    company = tmp_path / "BAGDASARYAN COSMETICOS LTDA (01)"
    cert_dir = company / "01 - Legalização" / "13 - CERTIFICADO DIGITAL"
    cert_dir.mkdir(parents=True)
    (cert_dir / "certificado-atual.pfx").write_bytes(b"not-a-real-pfx")
    client = {
        "cnpj": "19508022000195",
        "razao_social": "BAGDASARYAN COSMETICOS LTDA",
        "uf": "SP",
        "municipio": "",
    }

    monkeypatch.setattr(app_module, "_load_clients", lambda: [client])
    monkeypatch.setattr(app_module, "verificar_certificado", lambda *_args: {"ok": False})

    candidates, _warnings, _root = app_module._scan_clients_from_base_dir(tmp_path)

    assert len(candidates) == 1
    assert candidates[0]["cnpj"] == client["cnpj"]
    assert candidates[0]["ja_cadastrado"] is True


def test_latest_certificate_considers_all_legalizacao_folder_variants(monkeypatch, tmp_path):
    old_dir = tmp_path / "01 - Legalizacao" / "13 - CERTIFICADO DIGITAL"
    new_dir = tmp_path / "01 - Legalização" / "13 - CERTIFICADO DIGITAL"
    old_dir.mkdir(parents=True)
    new_dir.mkdir(parents=True)
    old_cert = old_dir / "certificado-antigo.pfx"
    new_cert = new_dir / "certificado-atual.pfx"
    old_cert.write_bytes(b"old")
    new_cert.write_bytes(b"new")
    monkeypatch.setattr(
        app_module,
        "_file_creation_ts",
        lambda path: 2 if path == new_cert else 1,
    )

    cert_dir, cert_file = app_module._find_latest_certificate_file(tmp_path)

    assert cert_dir == new_dir
    assert cert_file == new_cert


def test_confirmed_matrix_certificate_is_replicated_only_to_active_branches(monkeypatch):
    source = "52087749000111"
    branch = "52087749000383"
    inactive_branch = "52087749000464"
    clientes = [
        {"cnpj": source, "ativo": True},
        {"cnpj": branch, "ativo": True},
        {"cnpj": inactive_branch, "ativo": False},
        {"cnpj": "19508022000195", "ativo": True},
    ]
    stored = []
    monkeypatch.setattr(
        app_module,
        "_cert_store_save",
        lambda cnpj, _filename, _bytes: (stored.append(cnpj) or True, ""),
    )
    monkeypatch.setattr(app_module, "_encrypt_cert_password", lambda _password: "encrypted")

    updated, failures = app_module._propagate_certificate_to_branches(
        clientes=clientes,
        source_cnpj=source,
        certificate_cnpj=source,
        filename="matriz.pfx",
        cert_bytes=b"certificate",
        password="secret",
    )

    assert updated == 1
    assert failures == []
    assert stored == [branch]
    assert clientes[1]["cert_password_enc"] == "encrypted"


def test_scan_uses_cnpj_from_validated_pfx_when_folder_name_is_unknown(monkeypatch, tmp_path):
    company = tmp_path / "KMB RP COSMETICOS (01) MATRIZ"
    cert_dir = company / "01 - Legalização" / "13 - CERTIFICADO DIGITAL"
    cert_dir.mkdir(parents=True)
    cert = cert_dir / "certificado.pfx"
    cert.write_bytes(b"not-a-real-pfx")
    (cert_dir / "senha.txt").write_text("Senha: Matriz@123", encoding="utf-8")
    client = {"cnpj": "52087749000111", "razao_social": "KARABET BAGDASARYAN & CIA LTDA"}

    monkeypatch.setattr(app_module, "_load_clients", lambda: [client])
    monkeypatch.setattr(
        app_module,
        "verificar_certificado",
        lambda _path, password: {
            "ok": password == "Matriz@123",
            "cnpj": client["cnpj"],
            "titular": "KARABET BAGDASARYAN & CIA LTDA",
        },
    )

    candidates, _warnings, _root = app_module._scan_clients_from_base_dir(tmp_path)

    assert len(candidates) == 1
    assert candidates[0]["cnpj"] == client["cnpj"]
    assert candidates[0]["ja_cadastrado"] is True
    assert candidates[0]["cert_senha_origem"] == "arquivo:senha.txt"


def test_valid_password_from_txt_is_confirmed_against_certificate(monkeypatch, tmp_path):
    cert = tmp_path / "cliente_2026.pfx"
    cert.write_bytes(b"not-a-real-pfx")
    (tmp_path / "anotacoes.txt").write_text("Senha: incorreta\nSenhaDoTxt@123\n", encoding="utf-8")

    monkeypatch.setattr(
        app_module,
        "verificar_certificado",
        lambda _path, password: {"ok": password == "SenhaDoTxt@123", "cnpj": "19508022000195"},
    )

    password, source, info = app_module._find_valid_cert_password(tmp_path, cert)

    assert password == "SenhaDoTxt@123"
    assert source == "arquivo:anotacoes.txt"
    assert info and info["ok"]


def test_download_base_rejects_unmounted_network_ip(monkeypatch):
    monkeypatch.setattr(app_module, "_load_settings", lambda: {"pasta_base_downloads": "/192.168.0.52/08 - XMLS"})

    path, error = app_module._configured_download_base_path()

    assert path is None
    assert "compartilhamento SMB" in error


def test_lote_month_folder_does_not_reopen_xml_to_discover_month(monkeypatch, tmp_path):
    cnpj = "19508022000195"
    xml_dir = tmp_path / cnpj / "2026-07" / "nfe"
    xml_dir.mkdir(parents=True)
    xml_path = xml_dir / "nota.xml"
    xml_path.write_bytes(b"<xml-invalido-para-o-teste>")

    monkeypatch.setattr(
        app_module,
        "_load_settings",
        lambda: {"pasta_base_downloads": str(tmp_path)},
    )
    monkeypatch.setattr(
        app_module,
        "_load_clients",
        lambda: [{"cnpj": cnpj, "razao_social": "Cliente", "ativo": True}],
    )
    monkeypatch.setattr(
        app_module,
        "_extrair_mes_ano_xml",
        lambda _data: (_ for _ in ()).throw(AssertionError("XML mensal foi reaberto")),
    )

    entries, stats = app_module._collect_lote_entries("2026-07")

    assert stats["xml_total"] == 1
    assert entries[0]["xml_files"] == [str(xml_path)]


def test_lote_empty_month_folder_does_not_scan_client_history(monkeypatch, tmp_path):
    cnpj = "19508022000195"
    (tmp_path / cnpj / "2026-07" / "nfe").mkdir(parents=True)
    (tmp_path / cnpj / "nota-antiga.xml").write_bytes(b"<xml-antigo>")

    monkeypatch.setattr(
        app_module,
        "_load_settings",
        lambda: {"pasta_base_downloads": str(tmp_path)},
    )
    monkeypatch.setattr(
        app_module,
        "_load_clients",
        lambda: [{"cnpj": cnpj, "razao_social": "Cliente", "ativo": True}],
    )
    monkeypatch.setattr(
        app_module,
        "_extrair_mes_ano_xml",
        lambda _data: (_ for _ in ()).throw(AssertionError("Histórico do CNPJ foi lido")),
    )

    entries, stats = app_module._collect_lote_entries("2026-07")

    assert entries == []
    assert stats["clientes_sem_xml"] == 1


def test_incremental_batch_download_saves_nfe_in_its_emission_month(tmp_path):
    xml = b'''<?xml version="1.0" encoding="UTF-8"?>
    <nfeProc xmlns="http://www.portalfiscal.inf.br/nfe">
      <NFe><infNFe Id="NFe123"><ide><dhEmi>2026-09-03T10:30:00-03:00</dhEmi></ide></infNFe></NFe>
    </nfeProc>'''
    arquivos = []

    sefaz_downloader._salvar_doc(
        xml, "procNFe_v4.00.xsd", "000000000000001", str(tmp_path), arquivos,
        organizar_por_mes_emissao=True,
    )

    expected = tmp_path / "2026-09" / "nfe" / "123.xml"
    assert arquivos == [str(expected)]
    assert expected.read_bytes() == xml
    assert not (tmp_path / "nfe" / "123.xml").exists()


def test_stage_lote_entries_copies_xmls_and_preserves_output_dir(monkeypatch, tmp_path):
    source_dir = tmp_path / "remote" / "cliente"
    source_dir.mkdir(parents=True)
    first = source_dir / "nota.xml"
    second_dir = source_dir / "eventos"
    second_dir.mkdir()
    second = second_dir / "nota.xml"
    first.write_bytes(b"<nfe>primeira</nfe>")
    second.write_bytes(b"<evento>segundo</evento>")

    preview_dir = tmp_path / "previews"
    preview_dir.mkdir()
    monkeypatch.setattr(app_module, "LOTE_PREVIEW_DIR", preview_dir)

    staged_entries, stage_dir = app_module._stage_lote_entries([{
        "cliente_cnpj": "19508022000195",
        "source_dir": str(source_dir),
        "xml_files": [str(first), str(second)],
    }])

    try:
        assert staged_entries[0]["source_dir"] == str(source_dir)
        staged_files = [Path(path) for path in staged_entries[0]["xml_files"]]
        assert len(staged_files) == 2
        assert all(path.parent.parent == stage_dir for path in staged_files)
        assert [path.read_bytes() for path in staged_files] == [first.read_bytes(), second.read_bytes()]
        assert staged_files[0].name != staged_files[1].name
    finally:
        app_module._remove_lote_stage(stage_dir)

    assert not stage_dir.exists()


def test_discard_lote_preview_removes_payload_and_stage(monkeypatch, tmp_path):
    preview_dir = tmp_path / "previews"
    preview_dir.mkdir()
    monkeypatch.setattr(app_module, "LOTE_PREVIEW_DIR", preview_dir)
    stage_dir = preview_dir / "stage_abc123"
    stage_dir.mkdir()
    (stage_dir / "nota.xml").write_bytes(b"xml")
    token = app_module._store_lote_preview_payload({"stage_dir": str(stage_dir), "entries": [{}]})

    app_module._discard_lote_preview(token)

    assert not stage_dir.exists()
    assert not app_module._lote_preview_file(token).exists()


def test_endpoint_limpar_xmls_saida_usa_load_clients(monkeypatch, tmp_path):
    """Regressão: o endpoint chamava `_load_clientes` (inexistente) e estourava NameError."""
    xml_dir = tmp_path / "cliente"
    xml_dir.mkdir()
    monkeypatch.setattr(
        app_module,
        "_load_clients",
        lambda: [{"cnpj": "19508022000195", "pasta_xml": str(xml_dir)}],
    )
    monkeypatch.setattr(
        app_module,
        "_limpar_xmls_saida",
        lambda *args, **kwargs: {"removidos": 3, "mantidos": 5, "erros": []},
    )

    endpoint = app_module.limpar_xmls_saida
    while hasattr(endpoint, "__wrapped__"):
        endpoint = endpoint.__wrapped__

    with app_module.app.test_request_context(
        "/api/clientes/19508022000195/limpar-xmls-saida", method="POST"
    ):
        response = endpoint("19508022000195")

    payload = response.get_json()
    assert payload["ok"] is True
    assert payload["removidos"] == 3
    assert payload["mantidos"] == 5
