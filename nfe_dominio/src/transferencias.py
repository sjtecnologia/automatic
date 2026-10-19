"""
Rotas de transferência entre estabelecimentos.

Transferência (CFOP 5.151/5.152/5.153 e equivalentes interestaduais,
normalizados para entrada 1151/1152/1153/2151/2152/2153) NUNCA é tratada como
compra comum. A relação entre CNPJ emitente e CNPJ destinatário deve ser
cadastrada ou confirmada explicitamente por um usuário responsável — nunca
inferida automaticamente por coincidência de razão social ou raiz de CNPJ.

Quando não existir rota cadastrada e ativa para a combinação
(empresa, CNPJ origem, CNPJ destino, CFOP de entrada), o item é marcado com a
pendência TRANSFERENCIA_SEM_REGRA e o TXT não pode ser liberado.

Rotas coringa (mitigação de intervenção humana)
-----------------------------------------------
Para reduzir o número de rotas a cadastrar sem abrir mão da decisão fiscal,
cada campo da rota aceita um "coringa":

  * campo vazio ("") casa com qualquer valor;
  * CNPJ com exatamente 8 dígitos (raiz) casa com qualquer filial da mesma
    raiz (ex.: "04437575" casa com "04437575000399").

Assim, uma única rota ``empresa(raiz)+CFOP`` com origem/destino vazios cobre
todas as transferências entre filiais da mesma empresa. O casamento mais
específico sempre vence (CNPJ completo > raiz > vazio); em empate, a rota ativa
prevalece. O comportamento estrito permanece: sem nenhuma rota que case, o item
continua pendente.
"""

import json
import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from .fiscal_errors import FiscalValidationError, TRANSFERENCIA_SEM_REGRA

_DIR = Path(__file__).resolve().parent.parent
ROTAS_PATH = _DIR / "config" / "rotas_transferencia.json"


def _only_digits(value: str) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _normalizar_cfop(valor: str) -> str:
    return re.sub(r"\D", "", str(valor or ""))


@dataclass
class RotaTransferencia:
    id: str
    empresa_cnpj: str
    cnpj_origem: str
    cnpj_destino: str
    cfop_entrada: str
    acumulador: int
    ativo: bool
    motivo: str
    usuario: str
    criado_em: str
    atualizado_em: str

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "empresa_cnpj": self.empresa_cnpj,
            "cnpj_origem": self.cnpj_origem,
            "cnpj_destino": self.cnpj_destino,
            "cfop_entrada": self.cfop_entrada,
            "acumulador": self.acumulador,
            "ativo": self.ativo,
            "motivo": self.motivo,
            "usuario": self.usuario,
            "criado_em": self.criado_em,
            "atualizado_em": self.atualizado_em,
        }


def _load_raw(path: Optional[Path] = None) -> dict:
    path = path or ROTAS_PATH
    if not path.exists():
        return {"rotas": []}
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not isinstance(data.get("rotas"), list):
        return {"rotas": []}
    return data


def _save_raw(data: dict, path: Optional[Path] = None) -> None:
    path = path or ROTAS_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def carregar_rotas(path: Optional[Path] = None) -> list[dict]:
    return _load_raw(path).get("rotas", [])


def _chave(empresa_cnpj: str, cnpj_origem: str, cnpj_destino: str, cfop_entrada: str) -> tuple:
    return (
        _only_digits(empresa_cnpj),
        _only_digits(cnpj_origem),
        _only_digits(cnpj_destino),
        _normalizar_cfop(cfop_entrada),
    )


# Especificidade do casamento de um campo coringa: quanto maior, mais específico.
_MATCH_EXATO = 2
_MATCH_RAIZ = 1
_MATCH_QUALQUER = 0
_MATCH_NENHUM = -1


def _match_cnpj(padrao: str, valor: str) -> int:
    """Casa um campo CNPJ (empresa/origem/destino) admitindo coringa.

    * padrao vazio  -> casa com qualquer valor (menos específico);
    * padrao == valor -> casamento exato (mais específico);
    * padrao com 8 dígitos (raiz) -> casa qualquer filial com a mesma raiz.
    """
    pat = _only_digits(padrao)
    val = _only_digits(valor)
    if not pat:
        return _MATCH_QUALQUER
    if pat == val:
        return _MATCH_EXATO
    if len(pat) == 8 and len(val) == 14 and val.startswith(pat):
        return _MATCH_RAIZ
    return _MATCH_NENHUM


def _match_cfop(padrao: str, valor: str) -> int:
    pat = _normalizar_cfop(padrao)
    val = _normalizar_cfop(valor)
    if not pat:
        return _MATCH_QUALQUER
    if pat == val:
        return _MATCH_EXATO
    return _MATCH_NENHUM


def _especificidade_rota(
    rota: dict,
    empresa_cnpj: str,
    cnpj_origem: str,
    cnpj_destino: str,
    cfop_entrada: str,
) -> int:
    """Pontua o quão específica é a rota para a operação informada (-1 = não casa)."""
    e = _match_cnpj(rota.get("empresa_cnpj", ""), empresa_cnpj)
    if e == _MATCH_NENHUM:
        return _MATCH_NENHUM
    o = _match_cnpj(rota.get("cnpj_origem", ""), cnpj_origem)
    if o == _MATCH_NENHUM:
        return _MATCH_NENHUM
    d = _match_cnpj(rota.get("cnpj_destino", ""), cnpj_destino)
    if d == _MATCH_NENHUM:
        return _MATCH_NENHUM
    c = _match_cfop(rota.get("cfop_entrada", ""), cfop_entrada)
    if c == _MATCH_NENHUM:
        return _MATCH_NENHUM
    return e + o + d + c


def buscar_rota(
    empresa_cnpj: str,
    cnpj_origem: str,
    cnpj_destino: str,
    cfop_entrada: str,
    path: Optional[Path] = None,
) -> Optional[dict]:
    """Retorna a rota mais específica que casa com a operação.

    Campos coringa (vazio) e raiz de CNPJ (8 dígitos) são aceitos. Rotas
    inativas são ignoradas: se não houver rota ativa que case, retorna a rota
    inativa mais específica apenas para que o erro de pendência seja informativo
    (o chamador decide bloquear). Entre as rotas, o casamento mais específico
    vence; em empate, a primeira cadastrada.
    """
    melhor_ativo: Optional[dict] = None
    melhor_ativo_score = _MATCH_NENHUM
    melhor_inativo: Optional[dict] = None
    melhor_inativo_score = _MATCH_NENHUM

    for rota in carregar_rotas(path):
        score = _especificidade_rota(rota, empresa_cnpj, cnpj_origem, cnpj_destino, cfop_entrada)
        if score == _MATCH_NENHUM:
            continue
        if bool(rota.get("ativo", True)):
            if score > melhor_ativo_score:
                melhor_ativo = rota
                melhor_ativo_score = score
        elif score > melhor_inativo_score:
            melhor_inativo = rota
            melhor_inativo_score = score

    return melhor_ativo if melhor_ativo is not None else melhor_inativo


def registrar_rota(
    *,
    empresa_cnpj: str,
    cnpj_origem: str,
    cnpj_destino: str,
    cfop_entrada: str,
    acumulador: int,
    usuario: str,
    motivo: str,
    ativo: bool = True,
    path: Optional[Path] = None,
) -> dict:
    """Cria ou atualiza (upsert) uma rota de transferência, com auditoria.

    Aplica-se a todas as transferências futuras da mesma rota (mesma
    combinação empresa + origem + destino + CFOP de entrada).
    """
    if not str(usuario or "").strip():
        raise ValueError("Usuário é obrigatório para cadastrar/alterar uma rota de transferência.")
    if not str(motivo or "").strip():
        raise ValueError("Motivo é obrigatório para cadastrar/alterar uma rota de transferência.")

    acumulador_int = int(acumulador)
    if acumulador_int <= 0:
        raise ValueError("Acumulador da rota de transferência deve ser maior que zero.")

    from . import acumuladores_catalog

    ok, codigo_erro, mensagem = acumuladores_catalog.validar_acumulador(acumulador_int)
    if not ok:
        raise ValueError(f"[{codigo_erro}] {mensagem}")

    data = _load_raw(path)
    rotas = data["rotas"]
    agora = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"
    alvo = _chave(empresa_cnpj, cnpj_origem, cnpj_destino, cfop_entrada)

    for rota in rotas:
        atual = _chave(
            rota.get("empresa_cnpj", ""),
            rota.get("cnpj_origem", ""),
            rota.get("cnpj_destino", ""),
            rota.get("cfop_entrada", ""),
        )
        if atual == alvo:
            rota.update({
                "acumulador": acumulador_int,
                "ativo": bool(ativo),
                "motivo": str(motivo).strip(),
                "usuario": str(usuario).strip(),
                "atualizado_em": agora,
            })
            _save_raw(data, path)
            return rota

    nova = RotaTransferencia(
        id=uuid.uuid4().hex,
        empresa_cnpj=_only_digits(empresa_cnpj),
        cnpj_origem=_only_digits(cnpj_origem),
        cnpj_destino=_only_digits(cnpj_destino),
        cfop_entrada=_normalizar_cfop(cfop_entrada),
        acumulador=acumulador_int,
        ativo=bool(ativo),
        motivo=str(motivo).strip(),
        usuario=str(usuario).strip(),
        criado_em=agora,
        atualizado_em=agora,
    ).to_dict()
    rotas.append(nova)
    _save_raw(data, path)
    return nova


def resolver_transferencia(
    *,
    empresa_cnpj: str,
    cnpj_origem: str,
    cnpj_destino: str,
    cfop_entrada: str,
    path: Optional[Path] = None,
) -> tuple[int, str]:
    """Resolve o acumulador de uma transferência pela rota cadastrada.

    Levanta FiscalValidationError(TRANSFERENCIA_SEM_REGRA) quando não houver
    rota ativa cadastrada — nunca sugere acumulador de compra (1151/1152)
    como fallback.
    """
    rota = buscar_rota(empresa_cnpj, cnpj_origem, cnpj_destino, cfop_entrada, path)
    if not rota or not bool(rota.get("ativo", True)):
        raise FiscalValidationError(
            TRANSFERENCIA_SEM_REGRA,
            "Transferência entre "
            f"{_only_digits(cnpj_origem)} → {_only_digits(cnpj_destino)} "
            f"(CFOP {_normalizar_cfop(cfop_entrada)}) sem rota cadastrada. "
            "Cadastre a rota de transferência antes de liberar o TXT.",
        )

    motivo = f"[Regra de transferência] {rota.get('motivo', '')}".strip()
    return int(rota["acumulador"]), motivo
