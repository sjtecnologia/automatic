"""
Seed/migration idempotente do catálogo oficial de acumuladores.

Lê `config/acumuladores.json` (tabela histórica agrupada por CFOP de
referência) e produz/atualiza `config/acumuladores_oficiais.json`, o cadastro
achatado e validável usado por `src.acumuladores_catalog`.

É seguro executar múltiplas vezes:
  - nunca remove um código já cadastrado manualmente;
  - preserva qualquer campo customizado manualmente (ex.: `tipo`, `ativo`,
    `grupo_cfop`) em execuções futuras, a menos que `--forcar` seja usado;
  - apenas adiciona códigos novos encontrados na fonte e corrige o caso
    conhecido do acumulador 1602 (inexistente na tabela oficial da Escrita
    Fiscal; o código correto para combustível é 1603).

Uso:
    python -m src.seed_acumuladores
"""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

_DIR = Path(__file__).resolve().parent.parent
SOURCE_PATH = _DIR / "config" / "acumuladores.json"
CATALOG_PATH = _DIR / "config" / "acumuladores_oficiais.json"

HOJE = date.today().isoformat()

# ---------------------------------------------------------------------------
# Correções e classificações conhecidas (regras fiscais explícitas fornecidas
# pelo contador/levantamento de auditoria). Têm prioridade sobre a heurística
# baseada em descrição.
# ---------------------------------------------------------------------------
OVERRIDES: dict[int, dict] = {
    1151: {"tipo": "mercadoria", "grupo_cfop": ["1102"]},
    1152: {"tipo": "mercadoria", "grupo_cfop": ["2102"]},
    1101: {"tipo": "mercadoria", "grupo_cfop": ["1101"]},
    1102: {"tipo": "mercadoria", "grupo_cfop": ["2101"]},
    1402: {"tipo": "ST", "grupo_cfop": ["1403", "2403"]},
    1603: {"tipo": "uso_consumo", "grupo_cfop": ["1653", "2653"], "ativo": True},
    1602: {
        "tipo": "uso_consumo",
        "grupo_cfop": [],
        "ativo": False,
        "substituido_por": 1603,
        "descricao": "COMBUSTÍVEL - CÓDIGO DESCONTINUADO (inexistente na tabela oficial; usar 1603)",
    },
    # Códigos de transferência entre filiais nomeados por filial na tabela
    # histórica (não são compras de mercadoria, mesmo estando no mesmo bloco).
    1406: {"tipo": "transferencia", "grupo_cfop": ["1151", "1152", "1153", "2151", "2152", "2153"]},
    1507: {"tipo": "transferencia", "grupo_cfop": ["1151", "1152", "1153", "2151", "2152", "2153"]},
    1702: {"tipo": "transferencia", "grupo_cfop": ["1151", "1152", "1153", "2151", "2152", "2153"]},
}

# Faixa 3003-3043: acumuladores de transferência (F.3 a F.32), conforme
# fornecido pelo contador.
for _codigo in list(range(3003, 3032)) + [3043]:
    OVERRIDES.setdefault(_codigo, {"tipo": "transferencia", "grupo_cfop": ["1151", "1152", "1153", "2151", "2152", "2153"]})

_ATIVO_KEYWORDS = (
    "MÓVEIS E UTENSÍLIOS",
    "COMPUTADORES E ACESS",
    "VEÍCULOS",
    "MÁQUINAS, EQUIPAMENTOS",
    "INSTALAÇÕES",
    "CONSTRUÇÃO",
    "BENFEITORIAS",
    "BENS DE NATUREZA PERMANENTE",
)

_SERVICO_GROUP_NAME = "servicos_tomados"


def _classificar_tipo(codigo: int, descricao: str, grupo_nome: str) -> str:
    if codigo in OVERRIDES and "tipo" in OVERRIDES[codigo]:
        return OVERRIDES[codigo]["tipo"]

    desc_upper = descricao.upper()
    if "TRANSFER" in desc_upper or desc_upper.startswith("TRANSF"):
        return "transferencia"
    if "USO E CONSUMO" in desc_upper or "USO/CONSUMO" in desc_upper:
        return "uso_consumo"
    if not desc_upper.startswith("DESPESA") and any(k in desc_upper for k in _ATIVO_KEYWORDS):
        return "ativo"
    if "1.403" in desc_upper or "2.403" in desc_upper or "COM ST" in desc_upper:
        return "ST"
    if "COMPRAS DE MERCADORIA" in desc_upper:
        return "mercadoria"
    if grupo_nome == _SERVICO_GROUP_NAME:
        return "servico_tomado"
    return "despesa"


def _carregar_fonte(path: Path = SOURCE_PATH) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _iterar_fonte(fonte) -> list[tuple[str, dict, dict]]:
    """Normaliza fontes antigas agrupadas e o JSON plano extraído da planilha."""
    if isinstance(fonte, dict):
        grupos = fonte.get("grupos", {})
        if not isinstance(grupos, dict):
            return []
        normalizados = []
        for grupo_nome, grupo in grupos.items():
            if not isinstance(grupo, dict):
                continue
            for entry in grupo.get("acumuladores", []) or []:
                normalizados.append((grupo_nome, grupo, entry))
        return normalizados

    if not isinstance(fonte, list):
        return []

    normalizados = []
    for entry in fonte:
        if not isinstance(entry, dict):
            continue
        cfop = "".join(ch for ch in str(entry.get("CFOP", "")) if ch.isdigit())
        grupo_nome = "servicos_tomados" if cfop in {"1933", "2933"} else "despesas_ativo"
        grupo = {
            "titulo": f"CFOP {cfop}",
            "cfops_referencia": [cfop] if cfop else [],
        }
        normalizados.append((
            grupo_nome,
            grupo,
            {
                "codigo": entry.get("ACUMULADOR"),
                "descricao": str(entry.get("DESCRICAO", "")).strip(),
                "vigencia": entry.get("VIGENCIA"),
            },
        ))
    return normalizados


def _carregar_catalogo_existente(path: Path = CATALOG_PATH) -> dict:
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    entradas = data.get("acumuladores", {}) if isinstance(data, dict) else {}
    return entradas if isinstance(entradas, dict) else {}


def seed(source_path: Path = SOURCE_PATH, catalog_path: Path = CATALOG_PATH, *, forcar: bool = False) -> dict:
    """Gera/atualiza o catálogo oficial de forma idempotente e não destrutiva."""
    fonte = _carregar_fonte(source_path)
    existentes = _carregar_catalogo_existente(catalog_path)

    vistos: dict[int, dict] = {}

    for grupo_nome, grupo, entry in _iterar_fonte(fonte):
        cfops_ref = grupo.get("cfops_referencia", []) or []
        try:
            codigo = int(entry.get("codigo"))
        except (TypeError, ValueError):
            continue
        descricao = str(entry.get("descricao", "")).strip()
        override = OVERRIDES.get(codigo, {})
        tipo = _classificar_tipo(codigo, descricao, grupo_nome)
        grupo_cfop = override.get("grupo_cfop", list(cfops_ref))
        ativo = override.get("ativo", True)

        contexto = {
            "grupo": grupo_nome,
            "titulo_grupo": str(grupo.get("titulo", "")),
            "descricao": descricao,
            "cfops_referencia": list(cfops_ref),
            "vigencia": entry.get("vigencia"),
        }
        if codigo in vistos:
            # O código pode ter significados diferentes por seção. Não
            # sobrescreva nem descarte a ocorrência: mantenha o primeiro
            # registro como identidade validável e todos os contextos
            # para seleção posterior por empresa/estabelecimento.
            vistos[codigo].setdefault("contextos", []).append(contexto)
            continue

        vistos[codigo] = {
            "codigo": codigo,
            "descricao": override.get("descricao", descricao),
            "grupo_cfop": grupo_cfop,
            "tipo": tipo,
            "ativo": ativo,
            "origem": "seed_tabela_historica",
            "atualizado_em": HOJE,
            "contextos": [contexto],
        }
        if "substituido_por" in override:
            vistos[codigo]["substituido_por"] = override["substituido_por"]

    # Garante presença de correções mesmo que não estejam na fonte histórica.
    for codigo, override in OVERRIDES.items():
        if codigo in vistos:
            continue
        vistos[codigo] = {
            "codigo": codigo,
            "descricao": override.get("descricao", f"Acumulador {codigo}"),
            "grupo_cfop": override.get("grupo_cfop", []),
            "tipo": override.get("tipo", "despesa"),
            "ativo": override.get("ativo", True),
            "origem": "correcao_auditoria",
            "atualizado_em": HOJE,
        }
        if "substituido_por" in override:
            vistos[codigo]["substituido_por"] = override["substituido_por"]

    final: dict[str, dict] = {}
    for codigo, entrada in vistos.items():
        chave = str(codigo)
        if not forcar and chave in existentes and isinstance(existentes[chave], dict):
            # Preserva customização manual já persistida; só adiciona campos novos.
            mesclada = dict(entrada)
            mesclada.update(existentes[chave])
            final[chave] = mesclada
        else:
            final[chave] = entrada

    # Nunca remove códigos já existentes, mesmo que não estejam mais na fonte.
    for chave, entrada in existentes.items():
        if chave not in final:
            final[chave] = entrada

    payload = {
        "origem": "config/acumuladores.json + correções de auditoria",
        "atualizado_em": HOJE,
        "acumuladores": dict(sorted(final.items(), key=lambda kv: int(kv[0]))),
    }

    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    with open(catalog_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")

    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--forcar", action="store_true", help="Sobrescreve customizações manuais existentes.")
    args = parser.parse_args()
    payload = seed(forcar=args.forcar)
    print(f"Catálogo oficial atualizado: {len(payload['acumuladores'])} acumulador(es) em {CATALOG_PATH}")


if __name__ == "__main__":
    main()
