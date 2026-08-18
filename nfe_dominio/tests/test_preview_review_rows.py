import io
import shutil
from pathlib import Path

from werkzeug.datastructures import MultiDict

import app as app_module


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


def test_download_base_rejects_unmounted_network_ip(monkeypatch):
    monkeypatch.setattr(app_module, "_load_settings", lambda: {"pasta_base_downloads": "/192.168.0.52/08 - XMLS"})

    path, error = app_module._configured_download_base_path()

    assert path is None
    assert "compartilhamento SMB" in error
