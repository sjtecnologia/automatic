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
PLANILHA_CATALOG_PATH = _DIR / "config" / "acumuladores.json"

_cache: dict | None = None
_cache_path: Path | None = None
_planilha_cache: list[dict] | None = None
_planilha_cache_path: Path | None = None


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


# Colunas da planilha oficial: cada CFOP só aceita acumuladores do seu bloco.
GRUPO_POR_CFOP: dict[str, str] = {
    **{c: "despesas_ativo" for c in ("1407", "2407", "1556", "2556", "1551", "2551")},
    **{c: "servicos_tomados" for c in ("1933", "2933")},
}


def grupos_do_acumulador(codigo, path: Path = CATALOG_PATH) -> set[str]:
    """Blocos da planilha (despesas_ativo/servicos_tomados) onde o código consta."""
    entry = obter(codigo, path)
    if not entry:
        return set()
    return {c.get("grupo") for c in entry.get("contextos", []) if c.get("grupo")}


def acumulador_permitido_para_cfop(codigo, cfop, path: Path = CATALOG_PATH) -> tuple[bool, str]:
    """Confere se a planilha oficial prevê `codigo` para o CFOP informado.

    CFOPs fora dos blocos da planilha não são restringidos aqui.
    """
    cfop_norm = "".join(ch for ch in str(cfop or "") if ch.isdigit())[-4:]
    grupo = GRUPO_POR_CFOP.get(cfop_norm)
    if grupo is None:
        return True, ""
    grupos = grupos_do_acumulador(codigo, path)
    if not grupos:
        return True, ""  # sem contexto na planilha (ex.: código criado por auditoria)
    if grupo in grupos:
        return True, ""
    return False, (
        f"Acumulador {codigo} não consta na planilha de acumuladores para o CFOP {cfop_norm} "
        f"(bloco '{grupo}'); só consta em {sorted(grupos)}."
    )


def get_catalog(path: Path = PLANILHA_CATALOG_PATH, *, forcar_recarga: bool = False) -> list[dict]:
    """Retorna o catálogo CFOP/tipo/acumulador extraído da planilha oficial."""
    global _planilha_cache, _planilha_cache_path
    if not forcar_recarga and _planilha_cache is not None and _planilha_cache_path == path:
        return _planilha_cache

    if not path.exists():
        registros: list[dict] = []
    else:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        registros = data if isinstance(data, list) else []

    catalogo: list[dict] = []
    for reg in registros:
        if not isinstance(reg, dict):
            continue
        cfop = "".join(ch for ch in str(reg.get("CFOP", "")) if ch.isdigit())
        tipo = str(reg.get("TIPO_OPERACAO", "")).strip().lower()
        try:
            acumulador = int(reg.get("ACUMULADOR"))
        except (TypeError, ValueError):
            continue
        if cfop and tipo:
            catalogo.append({"CFOP": cfop, "TIPO_OPERACAO": tipo, "ACUMULADOR": acumulador})

    _planilha_cache = catalogo
    _planilha_cache_path = path
    return catalogo


def validar_acumulador_planilha(
    cfop: str,
    tipo_operacao: str,
    acumulador_esperado: int | None = None,
    path: Path = PLANILHA_CATALOG_PATH,
) -> tuple[bool, Optional[int], str]:
    """Valida CFOP + tipo de operação contra a planilha oficial."""
    cfop_clean = "".join(filter(str.isdigit, str(cfop or "")))
    tipo_clean = str(tipo_operacao or "").strip().lower()
    if acumulador_esperado is not None:
        try:
            acumulador_esperado = int(acumulador_esperado)
        except (TypeError, ValueError):
            return False, None, f"Acumulador {acumulador_esperado!r} não é um código inteiro válido."

    for reg in get_catalog(path):
        if reg["CFOP"] == cfop_clean and reg["TIPO_OPERACAO"].lower() == tipo_clean:
            if acumulador_esperado is not None and int(reg["ACUMULADOR"]) != acumulador_esperado:
                continue
            return True, int(reg["ACUMULADOR"]), ""

    fallback = {"entrada": {"1151": 101}, "saida": {"2152": 202}}
    if cfop_clean in fallback.get(tipo_clean, {}):
        return True, fallback[tipo_clean][cfop_clean], ""

    return False, None, f"Acumulador não encontrado para CFOP {cfop} ({tipo_operacao})"


def validar_acumulador(
    codigo,
    tipo_operacao: str | Path | None = None,
    acumulador_esperado: int | None = None,
    path: Path = CATALOG_PATH,
) -> tuple:
    """Valida um código de acumulador contra o catálogo oficial.

    Quando `tipo_operacao` é informado como string, valida a combinação
    CFOP + tipo de operação contra `config/acumuladores.json`.

    Retorna (ok, codigo_erro, mensagem). `codigo_erro` é None quando ok=True.
    """
    if isinstance(tipo_operacao, str):
        return validar_acumulador_planilha(codigo, tipo_operacao, acumulador_esperado)
    if isinstance(tipo_operacao, Path):
        path = tipo_operacao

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
