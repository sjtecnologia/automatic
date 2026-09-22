from pathlib import Path

import pytest

import app
from src.sefaz_downloader import _salvar_doc


def invoice(date='2026-09-09T09:00:00-03:00'):
    return (f'<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe"><NFe>'
            f'<infNFe Id="NFe123"><ide><dhEmi>{date}</dhEmi></ide>'
            '</infNFe></NFe></nfeProc>').encode()


@pytest.mark.parametrize('options', [{}, {'organizar_por_mes_emissao': False}, {'organizar_por_mes_emissao': True}])
def test_month_is_required_even_for_legacy_callers(tmp_path, options):
    files = []
    for month in ['08', '09']:
        data = invoice(f'2026-{month}-09T09:00:00-03:00')
        _salvar_doc(data, 'procNFe_v4.00.xsd', '1', str(tmp_path), files, **options)
        assert (tmp_path / f'2026-{month}' / 'nfe' / '123.xml').read_bytes() == data
    assert not (tmp_path / 'nfe').exists()
    assert len(files) == 2


def test_month_in_output_path_is_not_repeated(tmp_path):
    files = []
    _salvar_doc(invoice(), 'procNFe_v4.00.xsd', '1', str(tmp_path / '2026-09'), files)
    assert files == [str(tmp_path / '2026-09' / 'nfe' / '123.xml')]


def test_cancel_event_uses_invoice_month_not_event_month(tmp_path):
    key = '352608' + '1' * 38
    xml = (f'<procEventoNFe xmlns="http://www.portalfiscal.inf.br/nfe">'
           f'<evento><infEvento><chNFe>{key}</chNFe>'
           '<dhEvento>2026-09-01T09:00:00-03:00</dhEvento>'
           '</infEvento></evento></procEventoNFe>').encode()
    files = []
    _salvar_doc(xml, 'procEventoNFe_v1.00.xsd', '1', str(tmp_path / '2026-09'), files)
    assert Path(files[0]).parent == tmp_path / '2026-08' / 'eventos'
    assert Path(files[0]).read_bytes() == xml


def test_unidentified_month_does_not_save_in_root(tmp_path):
    with pytest.raises(ValueError, match='mês de emissão'):
        _salvar_doc(invoice(''), 'procNFe_v4.00.xsd', '1', str(tmp_path), [])
    assert list(tmp_path.iterdir()) == []


def test_count_incremental_download_folders(tmp_path):
    client = tmp_path / '12345678000190'
    for month in ['2026-08', '2026-09']:
        folder = client / month / 'nfe'
        folder.mkdir(parents=True)
        (folder / 'nota.xml').write_bytes(invoice())
    assert app._count_xml_files_shallow(client) == 2
