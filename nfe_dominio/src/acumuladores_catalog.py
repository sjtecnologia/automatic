"""
Catálogo oficial de acumuladores fiscais.

Fonte de verdade persistente: config/acumuladores_oficiais.json (gerado/
atualizado de forma idempotente por src/seed_acumuladores.py a partir de
config/acumuladores.json, preservando qualquer customização manual já feita
no arquivo oficial).

Nenhum fluxo do sistema deve aceitar um acumulador <= 0, inexistente ou
inativo: toda validação de acumulador deve passar por `validar_acumulador`.
"""

import json
from pathlib import Path
from typing import Optional

from .fiscal_errors import (
    ACUMULADOR_INATIVO,
    ACUMULADOR_INEXISTENTE,
    ACUMULADOR_INVALIDO,
)

_DIR = Path(__file__).resolve().parent.parent
CATALOG_PATH = _DIR / "config" / "acumuladores_oficiais.json"

_cache: dict | None = None
_cache_path: Path | None = None


def _load_raw(path: Path = CATALOG_PATH) -> dict:
    if not path.exists():
        return {"acumuladores": {}}
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        return {"acumuladores": {}}
    return data


def carregar_catalogo(path: Path = CATALOG_PATH, *, forcar_recarga: bool = False) -> dict:
    """Retorna {codigo_int: entrada_dict} do catálogo oficial."""
    global _cache, _cache_path
    if not forcar_recarga and _cache is not None and _cache_path == path:
        return _cache

    raw = _load_raw(path)
    entradas = raw.get("acumuladores", {})
    catalogo: dict[int, dict] = {}
    if isinstance(entradas, dict):
        iterable = entradas.values()
    elif isinstance(entradas, list):
        iterable = entradas
    else:
        iterable = []

    for entry in iterable:
        if not isinstance(entry, dict):
            continue
        try:
            codigo = int(entry.get("codigo"))
        except (TypeError, ValueError):
            continue
        catalogo[codigo] = entry

    _cache = catalogo
    _cache_path = path
    return catalogo


def reload_catalogo() -> dict:
    """Força releitura do arquivo em disco (útil após seed/edições)."""
    return carregar_catalogo(forcar_recarga=True)


def obter(codigo, path: Path = CATALOG_PATH) -> Optional[dict]:
    try:
        codigo_int = int(codigo)
    except (TypeError, ValueError):
        return None
    return carregar_catalogo(path).get(codigo_int)


def tipo_de(codigo, path: Path = CATALOG_PATH) -> Optional[str]:
    entry = obter(codigo, path)
    return entry.get("tipo") if entry else None


def acumuladores_do_tipo(tipo: str, path: Path = CATALOG_PATH) -> set:
    catalogo = carregar_catalogo(path)
    return {codigo for codigo, entry in catalogo.items() if entry.get("tipo") == tipo and entry.get("ativo", True)}


def validar_acumulador(codigo, path: Path = CATALOG_PATH) -> tuple[bool, Optional[str], str]:
    """Valida um código de acumulador contra o catálogo oficial.

    Retorna (ok, codigo_erro, mensagem). `codigo_erro` é None quando ok=True.
    """
    try:
        codigo_int = int(codigo)
    except (TypeError, ValueError):
        return False, ACUMULADOR_INVALIDO, f"Acumulador {codigo!r} não é um código inteiro válido."

    if codigo_int <= 0:
        return False, ACUMULADOR_INVALIDO, f"Acumulador {codigo_int} deve ser maior que zero."

    catalogo = carregar_catalogo(path)
    entry = catalogo.get(codigo_int)
    if entry is None:
        return False, ACUMULADOR_INEXISTENTE, (
            f"Acumulador {codigo_int} não existe na tabela oficial de acumuladores."
        )

    if not bool(entry.get("ativo", True)):
        substituto = entry.get("substituido_por")
        extra = f" Utilize o acumulador {substituto}." if substituto else ""
        return False, ACUMULADOR_INATIVO, (
            f"Acumulador {codigo_int} está inativo/descontinuado na tabela oficial.{extra}"
        )

    return True, None, f"Acumulador {codigo_int} válido."
