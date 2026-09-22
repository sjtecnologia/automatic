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


def buscar_rota(
    empresa_cnpj: str,
    cnpj_origem: str,
    cnpj_destino: str,
    cfop_entrada: str,
    path: Optional[Path] = None,
) -> Optional[dict]:
    alvo = _chave(empresa_cnpj, cnpj_origem, cnpj_destino, cfop_entrada)
    for rota in carregar_rotas(path):
        atual = _chave(
            rota.get("empresa_cnpj", ""),
            rota.get("cnpj_origem", ""),
            rota.get("cnpj_destino", ""),
            rota.get("cfop_entrada", ""),
        )
        if atual == alvo:
            return rota
    return None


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
