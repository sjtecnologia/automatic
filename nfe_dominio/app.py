#!/usr/bin/env python3
"""
Interface web para gerenciamento de regras de acumuladores
e geração do TXT de importação no Domínio Sistemas.

Uso:
    pip install flask
    python app.py
    Acesse http://localhost:5050
"""

import json
import copy
import csv
import io
import logging
import os
import re
import secrets
import shutil
import uuid
import unicodedata
import base64
import hashlib
import time
import threading
import socket
import zipfile
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from functools import wraps
from pathlib import Path

from flask import Flask, jsonify, render_template, request, send_file, session, g, make_response
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.exceptions import HTTPException
from cryptography.fernet import Fernet, InvalidToken

# ── path setup ──────────────────────────────────────────────────────────────
import sys
sys.path.insert(0, str(Path(__file__).parent))

from src.nfe_parser import ItemNFe, NotaFiscal, cfop_para_entrada, parse_nfe_xml, read_nfe_event
from src.rules_engine import RulesEngine, perfis_efetivos
from src.dominio_generator import gerar_txt
from src.sefaz_downloader import baixar_nfes, verificar_certificado, _extrair_mes_ano_xml
from src.ia_feedback_store import IAFeedbackStore
from src import acumuladores_catalog, transferencias
from src.fiscal_pipeline import avaliar_item as _avaliar_item_fiscal
from src.cfop_acumulador_validator import validar_compatibilidade as _validar_compatibilidade
from src.natureza_fiscal import TRANSFERENCIA as _NATUREZA_TRANSFERENCIA, classificar_natureza
from src.fiscal_errors import TRANSFERENCIA_SEM_REGRA
from datetime import datetime, timedelta
import urllib.request
import urllib.error

# ── Flask app ────────────────────────────────────────────────────────────────
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 600 * 1024 * 1024   # 600 MB
app.secret_key = None

RULES_PATH    = Path(__file__).parent / "config" / "regras.json"
ACUM_PATH     = Path(__file__).parent / "config" / "acumuladores.json"
CLIENTS_PATH  = Path(__file__).parent / "config" / "clientes.json"
NATUREZA_ACUM_PATH = Path(__file__).parent / "config" / "natureza_acumulador.json"
USERS_PATH    = Path(__file__).parent / "config" / "usuarios.json"
SETTINGS_PATH = Path(__file__).parent / "config" / "settings.json"
CERTS_DIR     = Path(__file__).parent / "certs"
TMP_DIR      = Path(__file__).parent / ".tmp"
TMP_DIR.mkdir(exist_ok=True)
CERTS_DIR.mkdir(exist_ok=True)
LOTE_PREVIEW_DIR = TMP_DIR / "lote_previews"
LOTE_PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
# Permissão restritiva no diretório raiz de certificados
try:
    os.chmod(CERTS_DIR, 0o700)
except OSError:
    pass

_recent: list = []   # in-memory recent results (last 20)
_feedback_store = IAFeedbackStore(str(TMP_DIR / "ia_feedback.jsonl"))
_lote_jobs: dict[str, dict] = {}
_lote_jobs_lock = threading.Lock()
LOTE_JOBS_DIR = TMP_DIR / "lote_jobs"
LOTE_JOBS_DIR.mkdir(parents=True, exist_ok=True)
DOWNLOAD_TRACE_PATH = TMP_DIR / "download_trace.jsonl"
_download_trace_lock = threading.Lock()
_json_write_lock = threading.RLock()


def _append_download_trace(event: str, payload: dict) -> None:
    """Registra auditoria de download em JSONL para diagnostico de origem/pasta."""
    try:
        entry = {
            "ts": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
            "event": str(event or "").strip() or "download",
            "host": socket.gethostname(),
            "pid": os.getpid(),
            "payload": payload or {},
        }
        with _download_trace_lock:
            with open(DOWNLOAD_TRACE_PATH, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        # Auditoria nao pode interromper fluxo principal.
        pass

# ── .env loader ─────────────────────────────────────────────────────────────
def _load_dotenv(path: Path) -> None:
    """Carrega .env sem dependência externa (DEVE VIR APÓS DEFINIR SETTINGS_PATH)."""
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, _, v = line.partition("=")
                    os.environ.setdefault(k.strip(), v.strip())
    except FileNotFoundError:
        pass

_load_dotenv(Path(__file__).parent / ".env")

_configured_secret = str(os.environ.get("NFE_SECRET_KEY", "")).strip()
if not _configured_secret:
    _configured_secret = secrets.token_urlsafe(48)
    logging.getLogger(__name__).warning(
        "NFE_SECRET_KEY não configurada; usando chave temporária. "
        "Defina uma chave estável antes de executar em produção."
    )
app.secret_key = _configured_secret
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=str(os.environ.get("NFE_COOKIE_SECURE", "false")).lower()
    in {"1", "true", "yes", "on"},
)

OLLAMA_BASE: str = os.environ.get("OLLAMA_URL", "http://localhost:11434")

# OpenRouter (IA)
OR_URL:     str = os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
OR_TOKEN:   str = os.environ.get("OPENROUTER_API_KEY", "")
OR_MODEL:   str = os.environ.get("OPENROUTER_MODEL", "nvidia/nemotron-3.5-lightning:free")
OR_MODEL_FB: str = os.environ.get("OPENROUTER_MODEL_FALLBACK", "nvidia/nemotron-3-super-120b-a12b")
OR_TIMEOUT: int = int(os.environ.get("OPENROUTER_TIMEOUT_SECONDS", "120"))


def _env_float(name: str, default: float) -> float:
    """Lê um float do ambiente sem derrubar o processo em valor inválido."""
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# A prévia do lote é uma requisição HTTP síncrona: se a classificação por IA
# demorar mais que o timeout do gunicorn o worker é morto e o usuário recebe
# HTTP 500 sem JSON. Estes limites garantem que a prévia sempre responde.
# Orçamento total (segundos) gasto em IA por prévia de lote.
LOTE_AI_BUDGET_SECONDS: float = _env_float("NFE_LOTE_AI_BUDGET_SECONDS", 90.0)
# Timeout de UMA chamada ao OpenRouter durante a prévia (curto de propósito).
LOTE_AI_ITEM_TIMEOUT_SECONDS: float = _env_float("NFE_LOTE_AI_ITEM_TIMEOUT_SECONDS", 25.0)
# Após N falhas seguidas da IA, para de tentar IA no restante do lote.
LOTE_AI_MAX_FALHAS_SEGUIDAS: int = int(_env_float("NFE_LOTE_AI_MAX_FALHAS_SEGUIDAS", 3))

# Limite apenas do PROMPT enviado ao modelo (não é truncamento de dados
# retornados ao frontend nem da heurística, que usam a lista completa).
_IA_PROMPT_MAX_ITENS: int = int(os.environ.get("NFE_IA_PROMPT_MAX_ITENS", "120"))


# ── helpers ──────────────────────────────────────────────────────────────────

def _only_digits(s: str) -> str:
    return re.sub(r"\D", "", str(s or ""))


def _atomic_write_json(path: Path, payload) -> None:
    """Grava JSON de modo atômico para não deixar configuração truncada."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    with _json_write_lock:
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def _require_processing_client(cliente_cnpj: str) -> tuple[str, dict]:
    """Exige um cliente cadastrado e ativo para qualquer tratamento de XML."""
    cnpj = _only_digits(cliente_cnpj)
    if not re.fullmatch(r"\d{14}", cnpj):
        raise ValueError("Selecione um cliente com CNPJ válido antes de processar os XMLs.")
    cliente = next(
        (c for c in _load_clients() if _only_digits(c.get("cnpj", "")) == cnpj),
        None,
    )
    if not cliente:
        raise ValueError("O CNPJ selecionado não está cadastrado como cliente.")
    if not bool(cliente.get("ativo", True)):
        raise ValueError("O cliente selecionado está inativo.")
    return cnpj, cliente


def _is_strict_incoming_nfe(nf: NotaFiscal, cliente_cnpj: str) -> bool:
    """Verdadeiro somente se o cliente é o destinatário e não é o emitente."""
    cliente = _only_digits(cliente_cnpj)
    emitente = _only_digits(getattr(nf, "cnpj_emit", ""))
    destinatario = _only_digits(getattr(nf, "cnpj_dest", ""))
    return bool(cliente and destinatario == cliente and emitente != cliente)


def _load_settings() -> dict:
    """Carrega configurações globais do sistema."""
    defaults = {
        "pasta_base_downloads": "",
        "pasta_base_certificados": "",
    }
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            raw = json.load(f)
            if not isinstance(raw, dict):
                return dict(defaults)

            settings = dict(raw)

            # Compatibilidade com versões antigas que usavam outros nomes para a pasta base.
            pasta_base = str(settings.get("pasta_base_downloads", "")).strip()
            if not pasta_base:
                for legacy_key in (
                    "pasta_xml",
                    "pasta_xmls",
                    "pasta_base",
                    "pasta_destino",
                    "pasta_downloads",
                    "pasta_download_xml",
                ):
                    legacy_value = str(settings.get(legacy_key, "")).strip()
                    if legacy_value:
                        pasta_base = legacy_value
                        settings["pasta_base_downloads"] = pasta_base
                        try:
                            _save_settings(settings)
                        except Exception:
                            pass
                        break

            settings["pasta_base_downloads"] = pasta_base

            pasta_base_cert = str(settings.get("pasta_base_certificados", "")).strip()
            if not pasta_base_cert:
                for legacy_key in (
                    "pasta_certificados",
                    "pasta_base_certs",
                    "certificados_base_path",
                ):
                    legacy_value = str(settings.get(legacy_key, "")).strip()
                    if legacy_value:
                        pasta_base_cert = legacy_value
                        settings["pasta_base_certificados"] = pasta_base_cert
                        try:
                            _save_settings(settings)
                        except Exception:
                            pass
                        break

            settings["pasta_base_certificados"] = pasta_base_cert
            return settings
    except FileNotFoundError:
        return dict(defaults)
    except Exception:
        return dict(defaults)


def _validate_mapped_volume_path(path: Path) -> tuple[bool, str]:
    """Valida se um caminho em /Volumes aponta para volume realmente montado."""
    try:
        parts = path.parts
    except Exception:
        return False, "Caminho inválido para pasta base."

    if len(parts) < 3 or parts[0] != "/" or parts[1] != "Volumes":
        return True, ""

    mount_root = Path("/") / "Volumes" / parts[2]
    if not mount_root.exists():
        return False, (
            "Volume mapeado não encontrado nesta instância. "
            f"Monte o volume antes de usar este caminho ({mount_root})."
        )

    # Em execução fora do macOS, /Volumes pode existir como pasta local e gerar falsa impressão.
    if os.name != "nt" and sys.platform != "darwin" and not mount_root.is_mount():
        return False, (
            "Caminho em /Volumes detectado, mas o volume não está montado nesta instância. "
            "Isso pode indicar execução em servidor diferente do servidor local mapeado."
        )

    return True, ""


def _resolve_existing_path(raw_path: str) -> Path | None:
    """Resolve caminho existente tolerando diferenças de normalização Unicode (NFC/NFD)."""
    raw = str(raw_path or "").strip()
    if not raw:
        return None

    candidates: list[Path] = []
    for form in (None, "NFC", "NFD", "NFKC", "NFKD"):
        value = raw if form is None else unicodedata.normalize(form, raw)
        p = Path(value).expanduser()
        if p not in candidates:
            candidates.append(p)

    for p in candidates:
        try:
            if p.exists():
                return p
        except Exception:
            continue

    p = Path(raw).expanduser()
    parts = p.parts
    if not parts:
        return None

    try:
        if p.is_absolute():
            current = Path(parts[0])
            rest = parts[1:]
        else:
            current = Path.cwd()
            rest = parts

        for part in rest:
            direct = current / part
            if direct.exists():
                current = direct
                continue

            if not current.exists() or not current.is_dir():
                return None

            target_norm = unicodedata.normalize("NFD", part).casefold()
            match = None
            for child in current.iterdir():
                child_norm = unicodedata.normalize("NFD", child.name).casefold()
                if child_norm == target_norm:
                    match = child
                    break

            if match is None:
                return None

            current = match

        if current.exists():
            return current
    except Exception:
        return None

    return None


def _save_settings(settings: dict) -> None:
    """Salva configurações globais do sistema."""
    _atomic_write_json(SETTINGS_PATH, settings)


def _build_client_month_path(cnpj: str, mes_ano: str = "") -> Path:
    """Monta o caminho estruturado para o cliente: pasta_base/CNPJ/YYYY-MM
    
    Args:
        cnpj: CNPJ do cliente (com ou sem formatação)
        mes_ano: Mês/ano no formato 'YYYY-MM' (opcional)
    
    Returns:
        Path com a estrutura: pasta_base/CNPJ/YYYY-MM (ou pasta_base/CNPJ se mes_ano vazio)
    """
    settings = _load_settings()
    pasta_base = str(settings.get("pasta_base_downloads", "")).strip()
    
    if not pasta_base:
        # Fallback para .tmp se não configurado
        pasta_base = str(TMP_DIR / "xmls")
    
    cnpj_limpo = _only_digits(cnpj)
    path = Path(pasta_base) / cnpj_limpo
    
    if mes_ano:
        mes_ano_limpo = str(mes_ano).strip()
        path = path / mes_ano_limpo
    
    return path


def _configured_download_base_path() -> tuple[Path | None, str]:
    """Retorna a pasta base configurada para downloads de XML."""
    settings = _load_settings()
    pasta_base = str(settings.get("pasta_base_downloads", "")).strip()
    if not pasta_base:
        return None, "Pasta base de downloads (servidor local mapeado) não configurada. Defina em Configurações antes de baixar XMLs."

    path = Path(pasta_base).expanduser()
    # Em Linux, "/192.168.0.52/pasta" é apenas uma pasta local. Um servidor
    # SMB precisa estar montado em um ponto de montagem real antes do download.
    if re.match(r"^/(?:\d{1,3}\.){3}\d{1,3}(?:/|$)", str(path)):
        return None, (
            "A pasta base parece ser um IP de rede usado como caminho local. "
            "Monte o compartilhamento SMB na VPS e configure o ponto de montagem, "
            "não um caminho iniciado pelo IP do servidor."
        )
    if not path.exists() or not path.is_dir():
        return None, (
            "Pasta base configurada não encontrada nesta instância. "
            f"Verifique o mapeamento/local do servidor e o caminho configurado: {pasta_base}"
        )

    ok_volume, volume_err = _validate_mapped_volume_path(path)
    if not ok_volume:
        return None, volume_err

    if not os.access(path, os.W_OK):
        return None, f"Sem permissão de escrita na pasta base configurada: {pasta_base}"

    return path, ""


def _build_client_month_nfe_path(cnpj: str, mes_ano: str = "") -> Path:
    """Retorna o caminho final onde os XMLs de NF-e sao gravados (subpasta nfe)."""
    return _build_client_month_path(cnpj, mes_ano) / "nfe"


def _normalized_folder_key(value: str) -> str:
    return re.sub(r"[^0-9a-z]", "", str(value or "").lower())


def _month_folder_variants(mes_ano: str) -> set[str]:
    mes_ano_limpo = str(mes_ano or "").strip()
    if not mes_ano_limpo or not _mes_ano_valido(mes_ano_limpo):
        return {mes_ano_limpo} if mes_ano_limpo else set()

    ano, mes = mes_ano_limpo.split("-", 1)
    variantes = {
        mes_ano_limpo,
        f"{ano}_{mes}",
        f"{mes}_{ano}",
        f"{ano}{mes}",
        f"{mes}{ano}",
        f"{ano}/{mes}",
        f"{mes}/{ano}",
    }
    return {v for v in variantes if v}


def _find_nfe_subdir(root: Path) -> Path | None:
    if not root.exists() or not root.is_dir():
        return None

    nfe_keys = {_normalized_folder_key(nome) for nome in ("nfe", "NFe", "NF-e", "NFE")}
    for child in root.iterdir():
        if not child.is_dir():
            continue
        if _normalized_folder_key(child.name) in nfe_keys:
            return child
        for grandchild in child.iterdir():
            if grandchild.is_dir() and _normalized_folder_key(grandchild.name) in nfe_keys:
                return grandchild
    return None


def _directory_has_xml_files(path: Path) -> bool:
    if not path.exists() or not path.is_dir():
        return False
    for child in path.iterdir():
        if child.is_file() and child.suffix.lower() == ".xml":
            return True
    return any(path.rglob("*.xml")) or any(path.rglob("*.XML"))


def _count_xml_files_shallow(path: Path) -> int:
    """Conta XMLs da pasta ou das competências de um diretório de CNPJ."""
    if not path.exists() or not path.is_dir():
        return 0
    if re.fullmatch(r"\d{14}", path.name):
        return sum(
            _count_xml_files_shallow(month / "nfe")
            for month in path.iterdir()
            if month.is_dir() and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month.name)
        )
    count = 0
    for child in path.iterdir():
        if child.is_file() and child.suffix.lower() == ".xml":
            count += 1
    return count


def _count_existing_files(paths: list) -> int:
    total = 0
    for raw in paths or []:
        try:
            if Path(str(raw)).is_file():
                total += 1
        except Exception:
            continue
    return total


def _resolve_client_month_nfe_path(
    cnpj: str,
    mes_ano: str = "",
    *,
    deep_search: bool = True,
) -> Path:
    base_path = _build_client_month_path(cnpj, "")
    if not mes_ano:
        return base_path / "nfe"

    mes_ano_limpo = str(mes_ano).strip()
    exact_path = base_path / mes_ano_limpo / "nfe"
    if exact_path.is_dir():
        return exact_path

    month_dir = base_path / mes_ano_limpo
    if month_dir.is_dir() and _directory_has_xml_files(month_dir):
        return month_dir

    for month_variant in _month_folder_variants(mes_ano_limpo):
        month_dir = base_path / month_variant
        if not month_dir.is_dir():
            continue
        if _directory_has_xml_files(month_dir):
            return month_dir
        found = _find_nfe_subdir(month_dir)
        if found:
            return found

    if deep_search and base_path.exists() and base_path.is_dir():
        target_keys = {_normalized_folder_key(v) for v in _month_folder_variants(mes_ano_limpo)}
        for month_dir in base_path.rglob("*"):
            if not month_dir.is_dir():
                continue
            if _normalized_folder_key(month_dir.name) not in target_keys:
                continue
            if _directory_has_xml_files(month_dir):
                return month_dir
            found = _find_nfe_subdir(month_dir)
            if found:
                return found

    return exact_path


def _lote_pause_seconds(resultado: dict | None = None) -> float:
    try:
        base = float(os.environ.get("NFE_LOTE_PAUSE_SECONDS", "2.5"))
    except Exception:
        base = 2.5
    try:
        cooldown_pause = float(os.environ.get("NFE_LOTE_PAUSE_AFTER_COOLDOWN_SECONDS", "8.0"))
    except Exception:
        cooldown_pause = 8.0
    try:
        error_pause = float(os.environ.get("NFE_LOTE_PAUSE_AFTER_ERROR_SECONDS", "4.0"))
    except Exception:
        error_pause = 4.0

    pause = max(0.0, base)
    if resultado:
        if resultado.get("cooldown"):
            pause = max(pause, cooldown_pause)
        elif not bool(resultado.get("ok")):
            pause = max(pause, error_pause)
    return min(pause, 60.0)


def _lote_motivo_key(resultado: dict, fallback: str = "falha") -> str:
    if resultado.get("cooldown"):
        return "cooldown"
    erros = resultado.get("erros") or []
    if erros:
        texto = str(erros[0]).lower()
        if "http 403" in texto or "acesso negado" in texto:
            return "acesso_negado"
        if "cstat=472" in texto or "cpf consultado difere" in texto:
            return "cert_cpf"
        if "certificado" in texto:
            return "certificado"
        if "senha" in texto:
            return "senha"
        if "timeout" in texto or "tempo limite" in texto:
            return "timeout"
        if "sefaz" in texto or "cstat" in texto:
            return "sefaz"
        return "erro"
    return fallback


def _lote_job_set(job_id: str, patch: dict) -> None:
    with _lote_jobs_lock:
        # Recarrega do arquivo para não sobrescrever campos gravados por outro
        # worker do gunicorn com uma cópia de memória desatualizada.
        job = _lote_job_read(job_id) or _lote_jobs.get(job_id)
        if not job:
            return
        _lote_jobs[job_id] = job
        job.update(patch)
        _lote_job_write(job_id, job)


def _lote_job_get(job_id: str) -> dict | None:
    """Lê o job do arquivo (fonte da verdade entre workers do gunicorn).

    Com mais de um worker, o job pode ser atualizado no worker A enquanto a
    consulta de status cai no worker B. Se B usasse apenas o cache em memória
    veria um estado antigo para sempre; por isso o arquivo tem prioridade.
    """
    with _lote_jobs_lock:
        job_file = _lote_job_read(job_id)
        if job_file:
            _lote_jobs[job_id] = job_file
            return copy.deepcopy(job_file)
        job = _lote_jobs.get(job_id)
        return copy.deepcopy(job) if job else None


def _lote_job_file(job_id: str) -> Path:
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(job_id))
    return LOTE_JOBS_DIR / f"{safe_id}.json"


def _lote_job_write(job_id: str, job: dict) -> None:
    try:
        f = _lote_job_file(job_id)
        tmp = f.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        tmp.replace(f)
    except Exception:
        # Não bloqueia execução do lote por falha de persistência.
        pass


def _lote_job_read(job_id: str) -> dict | None:
    try:
        f = _lote_job_file(job_id)
        if not f.exists():
            return None
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _run_baixar_xml_lote_job(job_id: str, data: dict) -> None:
    try:
        base_path, base_err = _configured_download_base_path()
        if base_path is None:
            _lote_job_set(job_id, {
                "status": "error",
                "erro": base_err,
                "finished_at": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
            })
            return

        senha_lote = str(data.get("cert_senha", "")).strip()
        mes_ano = str(data.get("mes_ano", "")).strip()
        escopo = str(data.get("escopo", "todos")).strip().lower() or "todos"
        clientes_cnpj = data.get("clientes_cnpj", [])
        if not isinstance(clientes_cnpj, list):
            clientes_cnpj = []
        clientes_cnpj = [_only_digits(c) for c in clientes_cnpj if _only_digits(c)]

        apenas_ativos = bool(data.get("apenas_ativos", True))
        clientes = _load_clients()

        alvo_idx: list[int] = []
        ignorados: list[dict] = []
        if escopo == "selecionados":
            if not clientes_cnpj:
                _lote_job_set(job_id, {
                    "status": "error",
                    "erro": "Nenhum cliente selecionado para o lote.",
                    "finished_at": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
                })
                return

            selecionados = set(clientes_cnpj)
            encontrados: set[str] = set()
            for idx, c in enumerate(clientes):
                cnpj_cli = _only_digits(c.get("cnpj", ""))
                if cnpj_cli and cnpj_cli in selecionados:
                    alvo_idx.append(idx)
                    encontrados.add(cnpj_cli)

            faltantes = sorted(selecionados - encontrados)
            for cnpj_faltante in faltantes:
                ignorados.append({"cnpj": cnpj_faltante, "motivo": "cliente_nao_encontrado"})
        else:
            alvo_idx = list(range(len(clientes)))

        elegiveis_idx: list[int] = []
        for idx in alvo_idx:
            c = clientes[idx]
            cnpj_cli = _only_digits(c.get("cnpj", ""))
            if not cnpj_cli or not _cert_store_has(cnpj_cli):
                ignorados.append({"cnpj": c.get("cnpj"), "motivo": "sem_certificado"})
                continue
            if apenas_ativos and c.get("ativo") is False:
                ignorados.append({"cnpj": c.get("cnpj"), "motivo": "cliente_inativo"})
                continue
            elegiveis_idx.append(idx)

        total_clientes = len(elegiveis_idx)
        _lote_job_set(job_id, {
            "ignorados": ignorados,
            "total_clientes": total_clientes,
            "percentual": 0,
        })

        if not elegiveis_idx:
            _lote_job_set(job_id, {
                "status": "error",
                "erro": "Nenhum cliente elegível para download em lote.",
                "finished_at": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
            })
            return

        resultados: list[dict] = []
        total_notas = 0
        sucessos = 0
        falhas = 0
        cooldowns = 0
        processados = 0
        motivo_counts: dict[str, int] = {}

        for idx in elegiveis_idx:
            cliente = clientes[idx]
            cnpj = cliente.get("cnpj", "")
            razao = cliente.get("razao_social", "")
            resultado_execucao: dict | None = None

            _lote_job_set(job_id, {
                "cliente_atual": {"cnpj": cnpj, "razao_social": razao},
            })

            em_cooldown, cooldown_until_dt, cooldown_restante = _get_cliente_cooldown_state(cliente)
            if em_cooldown:
                pasta_cooldown = base_path / _only_digits(cnpj)
                if mes_ano:
                    pasta_cooldown = pasta_cooldown / str(mes_ano).strip()
                pasta_cooldown_nfe = pasta_cooldown / "nfe" if mes_ano else pasta_cooldown
                pasta_cooldown_nfe.mkdir(parents=True, exist_ok=True)

                cooldowns += 1
                cooldown_until_iso = cooldown_until_dt.replace(microsecond=0).isoformat() + "Z"
                motivo_counts["cooldown"] = motivo_counts.get("cooldown", 0) + 1
                resultado_execucao = {
                    "cnpj": cnpj,
                    "razao_social": razao,
                    "pasta_destino": str(pasta_cooldown_nfe),
                    "pasta_destino_exists": pasta_cooldown_nfe.exists(),
                    "ok": False,
                    "cooldown": True,
                    "cooldown_until": cooldown_until_iso,
                    "cooldown_remaining_minutes": cooldown_restante,
                    "notas_baixadas": 0,
                    "ult_nsu": cliente.get("ult_nsu", "0"),
                    "erros": [f"Cooldown ativo para este CNPJ. Tente novamente em aproximadamente {cooldown_restante} minuto(s)."],
                    "avisos": [f"Cooldown ativo ate {cooldown_until_iso}."],
                    "arquivos": [],
                }
                resultados.append(resultado_execucao)
                _append_download_trace("baixar_lote_job", {
                    "job_id": job_id,
                    "cnpj": cnpj,
                    "razao_social": razao,
                    "mes_ano": mes_ano,
                    "pasta_destino": str(pasta_cooldown_nfe),
                    "ok": False,
                    "cooldown": True,
                    "notas_baixadas": 0,
                    "arquivos_confirmados": 0,
                    "xmls_na_pasta": _count_xml_files_shallow(pasta_cooldown_nfe),
                    "erros": [f"Cooldown ativo para este CNPJ. Tente novamente em aproximadamente {cooldown_restante} minuto(s)."],
                })
            else:
                pasta = base_path / _only_digits(cnpj)
                if mes_ano:
                    pasta = pasta / str(mes_ano).strip()
                pasta.mkdir(parents=True, exist_ok=True)
                pasta_nfe = pasta / "nfe" if mes_ano else pasta
                pasta_nfe.mkdir(parents=True, exist_ok=True)

                senha_cliente = senha_lote or _decrypt_cert_password(str(cliente.get("cert_password_enc", "")))
                if not senha_cliente:
                    falhas += 1
                    motivo_counts["senha"] = motivo_counts.get("senha", 0) + 1
                    resultado_execucao = {
                        "cnpj": cnpj,
                        "razao_social": razao,
                        "pasta_destino": str(pasta_nfe),
                        "pasta_destino_exists": pasta_nfe.exists(),
                        "ok": False,
                        "cooldown": False,
                        "notas_baixadas": 0,
                        "ult_nsu": cliente.get("ult_nsu", "0"),
                        "erros": ["Senha do certificado nao cadastrada para este cliente."],
                        "avisos": [],
                        "arquivos": [],
                    }
                    resultados.append(resultado_execucao)
                    _append_download_trace("baixar_lote_job", {
                        "job_id": job_id,
                        "cnpj": cnpj,
                        "razao_social": razao,
                        "mes_ano": mes_ano,
                        "pasta_destino": str(pasta_nfe),
                        "ok": False,
                        "cooldown": False,
                        "notas_baixadas": 0,
                        "arquivos_confirmados": 0,
                        "xmls_na_pasta": _count_xml_files_shallow(pasta_nfe),
                        "erros": ["Senha do certificado nao cadastrada para este cliente."],
                    })
                else:
                    ult_nsu_base = _resolve_month_scan_nsu(cliente, mes_ano) if mes_ano else cliente.get("ult_nsu", "0")
                    pfx_runtime_path, pfx_erro = _materialize_cert_path_from_db(cnpj)
                    if not pfx_runtime_path:
                        falhas += 1
                        motivo_counts["certificado"] = motivo_counts.get("certificado", 0) + 1
                        resultado_execucao = {
                            "cnpj": cnpj,
                            "razao_social": razao,
                            "pasta_destino": str(pasta_nfe),
                            "pasta_destino_exists": pasta_nfe.exists(),
                            "ok": False,
                            "cooldown": False,
                            "notas_baixadas": 0,
                            "ult_nsu": cliente.get("ult_nsu", "0"),
                            "erros": [f"Certificado indisponivel no banco: {pfx_erro or 'erro desconhecido'}"],
                            "avisos": [],
                            "arquivos": [],
                        }
                        resultados.append(resultado_execucao)
                        _append_download_trace("baixar_lote_job", {
                            "job_id": job_id,
                            "cnpj": cnpj,
                            "razao_social": razao,
                            "mes_ano": mes_ano,
                            "pasta_destino": str(pasta_nfe),
                            "ok": False,
                            "cooldown": False,
                            "notas_baixadas": 0,
                            "arquivos_confirmados": 0,
                            "xmls_na_pasta": _count_xml_files_shallow(pasta_nfe),
                            "erros": [f"Certificado indisponivel no banco: {pfx_erro or 'erro desconhecido'}"],
                        })
                        processados += 1
                        _lote_job_set(job_id, {
                            "processados": processados,
                            "sucessos": sucessos,
                            "falhas": falhas,
                            "cooldowns": cooldowns,
                            "total_notas_baixadas": total_notas,
                            "percentual": int((processados / total_clientes) * 100) if total_clientes else 100,
                            "resultados": resultados,
                            "motivos": motivo_counts,
                        })
                        time.sleep(_lote_pause_seconds(resultado_execucao))
                        continue

                    result = baixar_nfes(
                        cnpj=cnpj,
                        uf=cliente.get("uf", "SP"),
                        pfx_path=pfx_runtime_path,
                        pfx_password=senha_cliente,
                        output_dir=str(pasta),
                        ult_nsu=ult_nsu_base,
                        tp_amb=cliente.get("tp_amb", "1"),
                        mes_ano=mes_ano,
                        organizar_por_mes_emissao=not bool(mes_ano),
                    )

                    notas = int(result.get("notas_baixadas") or 0)
                    total_notas += notas

                    arquivos_exec = result.get("arquivos", []) or []
                    arquivos_confirmados = _count_existing_files(arquivos_exec)
                    pasta_destino_existe = pasta_nfe.exists()
                    xmls_na_pasta = _count_xml_files_shallow(pasta_nfe)

                    if notas > 0 and arquivos_confirmados == 0:
                        erros_exec = list(result.get("erros") or [])
                        erros_exec.append(
                            "Inconsistencia detectada: o SEFAZ retornou NF-e, mas nenhum XML foi confirmado na pasta destino desta execução."
                        )
                        result["erros"] = erros_exec
                        result["ok"] = False

                    if result.get("cooldown"):
                        cooldown_until_iso, cooldown_minutes = _set_cliente_cooldown(cliente, _sefaz_cooldown_minutes())
                        result["cooldown_until"] = cooldown_until_iso
                        result["cooldown_remaining_minutes"] = cooldown_minutes
                    else:
                        if cliente.get("sefaz_cooldown_until"):
                            _clear_cliente_cooldown(cliente)

                    if result.get("ult_nsu"):
                        novo_ult_nsu = _normalizar_nsu(result["ult_nsu"])
                        if _normalizar_nsu(cliente.get("ult_nsu", "0")) != novo_ult_nsu:
                            clientes[idx]["ult_nsu"] = novo_ult_nsu

                    if mes_ano and result.get("ult_nsu"):
                        cliente["month_scan_state"] = _build_month_scan_state(mes_ano, result["ult_nsu"])
                        if result.get("scan_completo") and not result.get("cooldown"):
                            cliente["month_scan_state"] = {}

                    ok_cliente = bool(result.get("ok"))
                    resultado_execucao = {
                        "cnpj": cnpj,
                        "razao_social": razao,
                        "pasta_destino": str(pasta_nfe),
                        "pasta_destino_exists": bool(pasta_destino_existe),
                        "ok": ok_cliente,
                        "cooldown": bool(result.get("cooldown")),
                        "cooldown_until": result.get("cooldown_until", ""),
                        "cooldown_remaining_minutes": int(result.get("cooldown_remaining_minutes") or 0),
                        "notas_baixadas": notas,
                        "arquivos_confirmados": int(arquivos_confirmados),
                        "xmls_na_pasta": int(xmls_na_pasta),
                        "ult_nsu": result.get("ult_nsu", cliente.get("ult_nsu", "0")),
                        "erros": result.get("erros", []) or [],
                        "avisos": result.get("avisos", []) or [],
                        "arquivos": result.get("arquivos", []) or [],
                    }
                    if bool(result.get("cooldown")):
                        cooldowns += 1
                        motivo_counts["cooldown"] = motivo_counts.get("cooldown", 0) + 1
                    elif ok_cliente:
                        sucessos += 1
                    else:
                        falhas += 1
                        motivo_counts[_lote_motivo_key(result)] = motivo_counts.get(_lote_motivo_key(result), 0) + 1

                    resultados.append(resultado_execucao)
                    _append_download_trace("baixar_lote_job", {
                        "job_id": job_id,
                        "cnpj": cnpj,
                        "razao_social": razao,
                        "mes_ano": mes_ano,
                        "pasta_destino": str(pasta_nfe),
                        "pasta_destino_exists": bool(pasta_destino_existe),
                        "ok": bool(ok_cliente),
                        "cooldown": bool(result.get("cooldown")),
                        "notas_baixadas": int(notas),
                        "arquivos_confirmados": int(arquivos_confirmados),
                        "xmls_na_pasta": int(xmls_na_pasta),
                        "ult_nsu": str(result.get("ult_nsu", cliente.get("ult_nsu", "0"))),
                        "erros": list(result.get("erros") or []),
                    })

            processados += 1
            percentual = int((processados / total_clientes) * 100) if total_clientes else 100
            _lote_job_set(job_id, {
                "processados": processados,
                "sucessos": sucessos,
                "falhas": falhas,
                "cooldowns": cooldowns,
                "total_notas_baixadas": total_notas,
                "resultados": resultados,
                    "motivos": motivo_counts,
                "percentual": percentual,
            })

            if processados < total_clientes:
                time.sleep(_lote_pause_seconds(resultado_execucao))

        _save_clients(clientes)

        _lote_job_set(job_id, {
            "status": "done",
            "ok": falhas == 0,
            "cliente_atual": None,
            "motivos": motivo_counts,
            "finished_at": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
        })
    except Exception as exc:
        _lote_job_set(job_id, {
            "status": "error",
            "erro": f"Falha interna no lote: {exc}",
            "finished_at": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
        })


def _sefaz_cooldown_minutes() -> int:
    try:
        v = int(os.environ.get("NFE_SEFAZ_COOLDOWN_MINUTES", "60"))
        return max(5, min(v, 720))
    except Exception:
        return 60


def _parse_iso_dt(value: str) -> datetime | None:
    s = str(value or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        return dt
    except Exception:
        return None


def _get_cliente_cooldown_state(cliente: dict) -> tuple[bool, datetime | None, int]:
    until = _parse_iso_dt(cliente.get("sefaz_cooldown_until", ""))
    if until is None:
        return False, None, 0
    now = datetime.utcnow()
    if now >= until:
        return False, None, 0
    remaining = int((until - now).total_seconds() // 60) + 1
    return True, until, max(1, remaining)


def _set_cliente_cooldown(cliente: dict, minutes: int) -> tuple[str, int]:
    mins = max(1, int(minutes))
    until = datetime.utcnow() + timedelta(minutes=mins)
    iso = until.replace(microsecond=0).isoformat() + "Z"
    cliente["sefaz_cooldown_until"] = iso
    return iso, mins


def _clear_cliente_cooldown(cliente: dict) -> None:
    cliente["sefaz_cooldown_until"] = ""


def _normalizar_nsu(valor: str) -> str:
    return str(valor or "0").strip().zfill(15)


def _build_month_scan_state(mes_ano: str, ult_nsu: str) -> dict:
    return {
        "mes_ano": str(mes_ano or "").strip(),
        "ult_nsu": _normalizar_nsu(ult_nsu),
        "updated_at": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
    }


def _apply_manual_overrides_to_notas(notas: list, ajustes: list) -> int:
    """Aplica acumuladores ajustados diretamente nos itens para a geracao do TXT."""
    if not isinstance(ajustes, list):
        return 0

    preparados: list[dict] = []
    for raw in ajustes:
        if not isinstance(raw, dict):
            continue
        try:
            acumulador_novo = int(raw.get("acumulador_novo", raw.get("acumulador")))
        except Exception:
            continue

        prepared = {
            # Prioriza sempre o CNPJ do fornecedor da linha (cnpj).
            # cliente_cnpj e um fallback legado e pode representar o cliente processado.
            "cnpj": _only_digits(raw.get("cnpj", "")) or _only_digits(raw.get("cliente_cnpj", "")),
            "cfop": str(raw.get("cfop", "")).strip(),
            "ncm": _only_digits(raw.get("ncm", "")),
            "codigo_item": str(raw.get("codigo_item", "")).strip(),
            "n_nf": str(raw.get("n_nf", "")).strip(),
            "serie": str(raw.get("serie", "")).strip(),
            "item_indice": raw.get("item_indice"),
            "acumulador_novo": acumulador_novo,
            "motivo": str(raw.get("motivo", "")).strip(),
        }
        try:
            if prepared["item_indice"] is not None and str(prepared["item_indice"]).strip() != "":
                prepared["item_indice"] = int(prepared["item_indice"])
            else:
                prepared["item_indice"] = None
        except Exception:
            prepared["item_indice"] = None

        preparados.append(prepared)

    if not preparados:
        return 0

    especificos = [a for a in preparados if a.get("n_nf") and a.get("item_indice") is not None]
    genericos = [a for a in preparados if not (a.get("n_nf") and a.get("item_indice") is not None)]

    aplicados = 0

    def _match(nf, item, ajuste: dict) -> bool:
        # Quando a linha da auditoria informa NF + item, este e o identificador mais confiavel.
        tem_id_linha = bool(ajuste.get("n_nf")) and ajuste.get("item_indice") is not None
        if tem_id_linha:
            if str(getattr(nf, "n_nf", "")).strip() != str(ajuste.get("n_nf", "")).strip():
                return False
            if ajuste.get("serie") and str(getattr(nf, "serie", "")).strip() != str(ajuste.get("serie", "")).strip():
                return False
            try:
                if int(getattr(item, "n_item", 0)) != int(ajuste.get("item_indice")):
                    return False
            except Exception:
                return False

            # Campos auxiliares validam quando vierem preenchidos.
            if ajuste.get("cfop") and str(getattr(item, "cfop", "")).strip() != ajuste["cfop"]:
                return False
            if ajuste.get("ncm") and _only_digits(getattr(item, "ncm", "")) != ajuste["ncm"]:
                return False
            if ajuste.get("codigo_item") and str(getattr(item, "c_prod", "")).strip() != ajuste["codigo_item"]:
                return False
            return True

        # Fallback legado quando n_nf/item_indice nao vierem.
        if ajuste.get("cnpj") and _only_digits(getattr(nf, "cnpj_dest", "")) != ajuste["cnpj"]:
            return False
        if ajuste.get("cfop") and str(getattr(item, "cfop", "")).strip() != ajuste["cfop"]:
            return False
        if ajuste.get("ncm") and _only_digits(getattr(item, "ncm", "")) != ajuste["ncm"]:
            return False
        if ajuste.get("codigo_item") and str(getattr(item, "c_prod", "")).strip() != ajuste["codigo_item"]:
            return False
        return True

    for nf in notas:
        for item in nf.itens:
            escolhido = None
            for ajuste in especificos:
                if _match(nf, item, ajuste):
                    escolhido = ajuste
                    break
            if escolhido is None:
                for ajuste in genericos:
                    if _match(nf, item, ajuste):
                        escolhido = ajuste
                        break
            if escolhido is None:
                continue

            setattr(item, "acumulador_forcado", int(escolhido["acumulador_novo"]))
            if escolhido.get("motivo"):
                setattr(item, "motivo_forcado", str(escolhido.get("motivo")))
            aplicados += 1

    return aplicados


def _validar_ajustes_da_revisao(
    notas: list,
    ajustes: list,
    cliente_cnpj: str,
    engine: RulesEngine,
) -> list[dict]:
    """Confere ajustes recebidos com os itens reais da prévia antes de aprender/aplicar."""
    if not isinstance(ajustes, list):
        return []
    encontrados: dict[str, tuple] = {}
    for nf in notas:
        for item in nf.itens:
            chave = "|".join((
                _only_digits(cliente_cnpj), _only_digits(nf.cnpj_emit),
                str(nf.n_nf).strip(), str(nf.serie).strip(), str(item.n_item).strip(),
            ))
            encontrados[chave] = (nf, item)

    validos: list[dict] = []
    vistos: set[str] = set()
    for idx, raw in enumerate(ajustes, start=1):
        if not isinstance(raw, dict):
            continue
        cnpj_proc = _only_digits(raw.get("process_cliente_cnpj", "")) or _only_digits(cliente_cnpj)
        fornecedor = _only_digits(raw.get("cnpj", "")) or _only_digits(raw.get("cliente_cnpj", ""))
        chave = "|".join((
            cnpj_proc, fornecedor, str(raw.get("n_nf", "")).strip(),
            str(raw.get("serie", "")).strip(), str(raw.get("item_indice", "")).strip(),
        ))
        if chave in vistos or chave not in encontrados:
            raise ValueError(f"Ajuste #{idx}: a linha informada não corresponde a um item da prévia.")
        vistos.add(chave)
        nf, item = encontrados[chave]
        if _only_digits(nf.cnpj_dest) != _only_digits(cliente_cnpj):
            raise ValueError(f"Ajuste #{idx}: destinatário divergente do cliente selecionado.")
        if raw.get("cfop") and str(raw.get("cfop")).strip() != str(item.cfop).strip():
            raise ValueError(f"Ajuste #{idx}: CFOP divergente do XML.")
        if raw.get("ncm") and _only_digits(raw.get("ncm")) != _only_digits(item.ncm):
            raise ValueError(f"Ajuste #{idx}: NCM divergente do XML.")
        if raw.get("codigo_item") and str(raw.get("codigo_item")).strip() != str(item.c_prod).strip():
            raise ValueError(f"Ajuste #{idx}: código do item divergente do XML.")
        try:
            acumulador = int(raw.get("acumulador_novo"))
        except Exception as exc:
            raise ValueError(f"Ajuste #{idx}: acumulador inválido.") from exc
        atual = _avaliar_item_fiscal(nf, item, engine, cliente_cnpj)
        if atual.natureza == _NATUREZA_TRANSFERENCIA:
            if acumuladores_catalog.tipo_de(acumulador) != "transferencia":
                raise ValueError(
                    f"Ajuste #{idx}: transferência exige um acumulador do tipo transferência."
                )
            compat = _validar_compatibilidade(
                atual.cfop_entrada,
                acumulador,
                natureza=_NATUREZA_TRANSFERENCIA,
            )
            if not compat.ok:
                raise ValueError(f"Ajuste #{idx}: {compat.mensagem}")
            if not str(raw.get("motivo", "")).strip():
                raise ValueError(f"Ajuste #{idx}: informe o motivo para cadastrar a rota.")
            validos.append({
                **raw,
                "acumulador_novo": acumulador,
                "natureza_fiscal": atual.natureza,
                "cfop_entrada": atual.cfop_entrada,
            })
            continue

        sugestao = _avaliar_item_fiscal(
            nf, item, engine, cliente_cnpj,
            acumulador_sugerido=acumulador,
            motivo_sugerido=str(raw.get("motivo", "")),
        )
        if atual.codigo_erro in ("CONFLITO_DE_REGRAS", TRANSFERENCIA_SEM_REGRA):
            raise ValueError(f"Ajuste #{idx}: conflito fiscal exige correção de regra/rota antes da aprovação.")
        if sugestao.status != "ok":
            raise ValueError(f"Ajuste #{idx}: {sugestao.mensagem or sugestao.motivo}")
        validos.append({**raw, "acumulador_novo": acumulador})
    return validos


def _eh_ajuste_transferencia(ajuste: dict) -> bool:
    cfop_entrada = cfop_para_entrada(str(ajuste.get("cfop", "")).strip(), None)
    return classificar_natureza(cfop_entrada) == _NATUREZA_TRANSFERENCIA


def _aplicar_rotas_transferencia_confirmadas(
    ajustes: list[dict],
    empresa_cnpj: str,
    usuario: str,
) -> int:
    propostas: dict[tuple[str, str, str, str], dict] = {}
    empresa = _only_digits(empresa_cnpj)

    for idx, ajuste in enumerate(ajustes or [], start=1):
        if not _eh_ajuste_transferencia(ajuste):
            continue
        if str(ajuste.get("natureza_fiscal", "")) != _NATUREZA_TRANSFERENCIA:
            raise ValueError(f"Ajuste #{idx}: natureza da transferência não foi validada.")

        try:
            acumulador = int(ajuste.get("acumulador_novo"))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Ajuste #{idx}: acumulador inválido para a rota.") from exc

        try:
            if int(ajuste.get("acumulador_atual")) == acumulador:
                continue
        except (TypeError, ValueError):
            pass

        if acumuladores_catalog.tipo_de(acumulador) != "transferencia":
            raise ValueError(f"Ajuste #{idx}: rota exige um acumulador do tipo transferência.")

        origem = _only_digits(ajuste.get("cnpj", "") or ajuste.get("cliente_cnpj", ""))
        destino = empresa
        cfop_entrada = str(ajuste.get("cfop_entrada", "")).strip()
        motivo = str(ajuste.get("motivo", "")).strip()
        if not _validate_cnpj(empresa) or not _validate_cnpj(origem) or not cfop_entrada:
            raise ValueError(f"Ajuste #{idx}: dados insuficientes para cadastrar a rota exata.")
        if not motivo:
            raise ValueError(f"Ajuste #{idx}: informe o motivo para cadastrar a rota.")

        chave = (empresa, origem, destino, cfop_entrada)
        proposta = {
            "empresa_cnpj": empresa,
            "cnpj_origem": origem,
            "cnpj_destino": destino,
            "cfop_entrada": cfop_entrada,
            "acumulador": acumulador,
            "motivo": motivo,
        }
        existente = propostas.get(chave)
        if existente and existente["acumulador"] != acumulador:
            raise ValueError(
                f"Ajustes conflitantes: a mesma rota de transferência recebeu "
                f"os acumuladores {existente['acumulador']} e {acumulador}."
            )
        propostas.setdefault(chave, proposta)

    for proposta in propostas.values():
        transferencias.registrar_rota(
            **proposta,
            usuario=usuario,
        )
    return len(propostas)


def _aplicar_ajustes_validos_como_overrides(notas: list, ajustes: list) -> int:
    """Aplica ajustes já validados sem deixar regras recém-aprendidas alterar o lote atual."""
    aplicados = 0
    for ajuste in ajustes or []:
        for nf in notas:
            if str(nf.n_nf).strip() != str(ajuste.get("n_nf", "")).strip():
                continue
            if str(nf.serie).strip() != str(ajuste.get("serie", "")).strip():
                continue
            if _only_digits(nf.cnpj_emit) != (_only_digits(ajuste.get("cnpj", "")) or _only_digits(ajuste.get("cliente_cnpj", ""))):
                continue
            for item in nf.itens:
                if str(item.n_item).strip() != str(ajuste.get("item_indice", "")).strip():
                    continue
                item.acumulador_forcado = int(ajuste["acumulador_novo"])
                item.motivo_forcado = str(ajuste.get("motivo", "Ajuste confirmado"))
                aplicados += 1
    return aplicados


def _build_audit_report(
    uid: str,
    notas: list,
    engine: RulesEngine,
    acumulador_padrao: int,
    cliente_cnpj: str = "",
    cliente_razao_social: str = "",
) -> dict:
    audit_dir = TMP_DIR / "auditoria"
    audit_dir.mkdir(parents=True, exist_ok=True)
    audit_path = audit_dir / f"auditoria_{uid}.csv"

    fieldnames = [
        "cliente_cnpj",
        "razao_social",
        "n_nf",
        "serie",
        "data",
        "item_indice",
        "cfop_xml",
        "cfop_entrada",
        "ncm",
        "codigo_item",
        "produto",
        "acumulador_aplicado",
        "motivo",
        "alerta_pendente",
    ]

    total = 0
    pendentes = 0
    with audit_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, delimiter=";")
        writer.writeheader()
        for nf in notas:
            for item in nf.itens:
                acumulador, motivo = engine.explain_accumulator(nf, item)
                acumulador_forcado = getattr(item, "acumulador_forcado", None)
                if acumulador_forcado is not None:
                    try:
                        acumulador = int(acumulador_forcado)
                        motivo_forcado = str(getattr(item, "motivo_forcado", "")).strip()
                        motivo = f"[Ajuste manual] {motivo_forcado}".strip()
                    except Exception:
                        pass
                else:
                    acumulador_sugerido = getattr(item, "acumulador_sugerido", None)
                    if acumulador_sugerido is not None:
                        try:
                            acumulador = int(acumulador_sugerido)
                            motivo = str(getattr(item, "motivo_sugerido", "Classificação automática validada"))
                        except Exception:
                            pass
                alerta = int(acumulador == acumulador_padrao or "Padrão" in motivo)
                pendentes += alerta
                total += 1
                writer.writerow({
                    "cliente_cnpj": _only_digits(cliente_cnpj) or _only_digits(nf.cnpj_dest),
                    "razao_social": (cliente_razao_social or "").strip() or nf.razao_social_dest,
                    "n_nf": nf.n_nf,
                    "serie": nf.serie,
                    "data": nf.data_emissao.strftime("%d/%m/%Y") if getattr(nf, "data_emissao", None) else "",
                    "item_indice": item.n_item,
                    "cfop_xml": item.cfop,
                    "cfop_entrada": cfop_para_entrada(item.cfop, acumulador),
                    "ncm": item.ncm,
                    "codigo_item": item.c_prod,
                    "produto": item.x_prod,
                    "acumulador_aplicado": acumulador,
                    "motivo": motivo,
                    "alerta_pendente": "1" if alerta else "0",
                })

    return {
        "arquivo": audit_path.name,
        "path": str(audit_path),
        "total": total,
        "pendentes": pendentes,
    }


def _resolve_month_scan_nsu(cliente: dict, mes_ano: str) -> str:
    state = cliente.get("month_scan_state")
    if not isinstance(state, dict):
        return "0"

    mes = str(state.get("mes_ano") or "").strip()
    if mes != str(mes_ano or "").strip():
        return "0"

    return _normalizar_nsu(str(state.get("ult_nsu") or "0"))


def _build_cert_password_cipher() -> Fernet:
    key_env = str(os.environ.get("NFE_CERT_PASSWORD_KEY", "")).strip()
    if key_env:
        try:
            key_bytes = key_env.encode("utf-8")
            # Valida formato de chave Fernet
            decoded = base64.urlsafe_b64decode(key_bytes)
            if len(decoded) != 32:
                raise ValueError("invalid key length")
            return Fernet(key_bytes)
        except Exception:
            # Se vier uma senha textual, deriva uma chave estável
            digest = hashlib.sha256(key_env.encode("utf-8")).digest()
            return Fernet(base64.urlsafe_b64encode(digest))

    seed = str(os.environ.get("NFE_SECRET_KEY", app.secret_key))
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


_CERT_PASSWORD_CIPHER = _build_cert_password_cipher()


def _encrypt_cert_password(password: str) -> str:
    if not password:
        return ""
    return _CERT_PASSWORD_CIPHER.encrypt(password.encode("utf-8")).decode("utf-8")


def _decrypt_cert_password(password_enc: str) -> str:
    if not password_enc:
        return ""
    try:
        return _CERT_PASSWORD_CIPHER.decrypt(password_enc.encode("utf-8")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        return ""


def _db_settings() -> dict | None:
    host = str(os.environ.get("DB_HOST", "")).strip()
    port_raw = str(os.environ.get("DB_PORT", "5432")).strip() or "5432"
    dbname = str(os.environ.get("DB_NAME", "")).strip()
    user = str(os.environ.get("DB_USER", "")).strip()
    password = str(os.environ.get("DB_PASSWORD", "")).strip()
    if not (host and dbname and user):
        return None
    try:
        port = int(port_raw)
    except Exception:
        port = 5432
    return {
        "host": host,
        "port": port,
        "dbname": dbname,
        "user": user,
        "password": password,
    }


def _db_connect():
    cfg = _db_settings()
    if not cfg:
        return None
    try:
        import psycopg
    except Exception:
        return None
    return psycopg.connect(**cfg)


def _build_cert_blob_cipher() -> Fernet:
    key_env = str(os.environ.get("NFE_CERT_BLOB_KEY", "")).strip()
    if key_env:
        try:
            key_bytes = key_env.encode("utf-8")
            decoded = base64.urlsafe_b64decode(key_bytes)
            if len(decoded) != 32:
                raise ValueError("invalid key length")
            return Fernet(key_bytes)
        except Exception:
            digest = hashlib.sha256(key_env.encode("utf-8")).digest()
            return Fernet(base64.urlsafe_b64encode(digest))

    seed = str(os.environ.get("NFE_SECRET_KEY", app.secret_key)) + "|cert_blob"
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


_CERT_BLOB_CIPHER = _build_cert_blob_cipher()


def _encrypt_cert_blob(blob: bytes) -> bytes:
    if not blob:
        return b""
    return _CERT_BLOB_CIPHER.encrypt(blob)


def _decrypt_cert_blob(blob_enc: bytes) -> bytes:
    if not blob_enc:
        return b""
    try:
        return _CERT_BLOB_CIPHER.decrypt(blob_enc)
    except (InvalidToken, ValueError, TypeError):
        return b""


def _ensure_cert_store_table() -> bool:
    conn = _db_connect()
    if conn is None:
        return False
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS cliente_certificados (
                  cnpj VARCHAR(14) PRIMARY KEY,
                  cert_filename TEXT NOT NULL DEFAULT 'cert.pfx',
                  cert_blob_enc BYTEA NOT NULL,
                  cert_sha256 VARCHAR(64) NOT NULL,
                  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
        conn.commit()
        return True
    except Exception:
        return False
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _cert_store_save(cnpj: str, filename: str, cert_bytes: bytes) -> tuple[bool, str]:
    cnpj_norm = _only_digits(cnpj)
    if not _validate_cnpj(cnpj_norm):
        return False, "CNPJ invalido para armazenamento de certificado."
    if not cert_bytes:
        return False, "Arquivo de certificado vazio."

    conn = _db_connect()
    if conn is None:
        return False, "Banco de dados nao configurado/disponivel para armazenar certificado."

    cert_blob_enc = _encrypt_cert_blob(cert_bytes)
    cert_sha256 = hashlib.sha256(cert_bytes).hexdigest()
    cert_filename = str(filename or "cert.pfx").strip() or "cert.pfx"

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS cliente_certificados (
                  cnpj VARCHAR(14) PRIMARY KEY,
                  cert_filename TEXT NOT NULL DEFAULT 'cert.pfx',
                  cert_blob_enc BYTEA NOT NULL,
                  cert_sha256 VARCHAR(64) NOT NULL,
                  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            cur.execute(
                """
                INSERT INTO cliente_certificados (cnpj, cert_filename, cert_blob_enc, cert_sha256)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (cnpj) DO UPDATE
                SET cert_filename = EXCLUDED.cert_filename,
                    cert_blob_enc = EXCLUDED.cert_blob_enc,
                    cert_sha256 = EXCLUDED.cert_sha256,
                    updated_at = NOW()
                """,
                (cnpj_norm, cert_filename, cert_blob_enc, cert_sha256),
            )
        conn.commit()
        return True, ""
    except Exception as exc:
        return False, str(exc)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _cert_store_get_bytes(cnpj: str) -> bytes | None:
    cnpj_norm = _only_digits(cnpj)
    if not _validate_cnpj(cnpj_norm):
        return None

    conn = _db_connect()
    if conn is None:
        return None

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT cert_blob_enc FROM cliente_certificados WHERE cnpj = %s",
                (cnpj_norm,),
            )
            row = cur.fetchone()
        if not row:
            return None
        blob_enc = row[0]
        if blob_enc is None:
            return None
        if isinstance(blob_enc, memoryview):
            blob_enc = blob_enc.tobytes()
        elif not isinstance(blob_enc, (bytes, bytearray)):
            blob_enc = bytes(blob_enc)
        blob = _decrypt_cert_blob(bytes(blob_enc))
        return blob or None
    except Exception:
        return None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _cert_store_has(cnpj: str) -> bool:
    return _cert_store_get_bytes(cnpj) is not None


def _cert_store_delete(cnpj: str) -> None:
    cnpj_norm = _only_digits(cnpj)
    if not _validate_cnpj(cnpj_norm):
        return
    conn = _db_connect()
    if conn is None:
        return
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM cliente_certificados WHERE cnpj = %s", (cnpj_norm,))
        conn.commit()
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _materialize_cert_path_from_db(cnpj: str) -> tuple[str | None, str | None]:
    cert_bytes = _cert_store_get_bytes(cnpj)
    if not cert_bytes:
        return None, "Certificado nao encontrado no banco de dados."

    cert_dir = TMP_DIR / "cert_runtime" / _only_digits(cnpj)
    cert_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(cert_dir, 0o700)
    except OSError:
        pass

    cert_path = cert_dir / "cert.pfx"
    try:
        cert_path.write_bytes(cert_bytes)
        try:
            os.chmod(cert_path, 0o600)
        except OSError:
            pass
        return str(cert_path), None
    except Exception as exc:
        return None, str(exc)


def _propagate_certificate_to_branches(
    clientes: list[dict],
    source_cnpj: str,
    certificate_cnpj: str,
    filename: str,
    cert_bytes: bytes,
    password: str,
) -> tuple[int, list[dict]]:
    """Replica um certificado confirmado para filiais da mesma raiz de CNPJ."""
    source = _only_digits(source_cnpj)
    holder = _only_digits(certificate_cnpj)
    if not (_validate_cnpj(source) and _validate_cnpj(holder)):
        return 0, []
    if source[:8] != holder[:8] or not cert_bytes:
        return 0, []

    updated = 0
    failures: list[dict] = []
    password_enc = _encrypt_cert_password(password)
    for cliente in clientes:
        target = _only_digits(cliente.get("cnpj", ""))
        if target == source or target[:8] != holder[:8] or not _validate_cnpj(target):
            continue
        if not bool(cliente.get("ativo", True)):
            continue

        ok_store, erro_store = _cert_store_save(target, filename, cert_bytes)
        if not ok_store:
            failures.append({
                "cnpj": target,
                "arquivo": filename,
                "erro": f"Falha ao replicar certificado da matriz: {erro_store}",
            })
            continue
        cliente["cert_path"] = None
        cliente["cert_password_enc"] = password_enc
        updated += 1
    return updated, failures


def _is_likely_wrong_cert_password(error_message: str) -> bool:
    msg = str(error_message or "").lower()
    if not msg:
        return False
    keywords = (
        "invalid password",
        "senha",
        "mac verify failure",
        "pkcs12",
        "bad decrypt",
    )
    return any(k in msg for k in keywords)


def _build_cert_status(cnpj: str, cert_password_enc: str = "") -> dict:
    """Monta diagnóstico do certificado para listagens/filtros da UI."""
    cnpj_norm = _only_digits(cnpj)
    has_cert = bool(cnpj_norm and _cert_store_has(cnpj_norm))
    has_password = bool(str(cert_password_enc or "").strip())

    status = {
        "tem_certificado": has_cert,
        "tem_senha_enc": has_password,
        "cert_status": "sem_certificado",
        "cert_expirado": False,
        "cert_senha_invalida": False,
        "cert_valido_ate": "",
        "cert_erro": "",
        "cert_status_score": 0,
    }

    if not has_cert:
        return status

    senha = _decrypt_cert_password(str(cert_password_enc or ""))
    if not senha:
        status.update({
            "cert_status": "sem_senha",
            "cert_status_score": 1,
        })
        return status

    cert_path, cert_err = _materialize_cert_path_from_db(cnpj_norm)
    if not cert_path:
        status.update({
            "cert_status": "erro_certificado",
            "cert_erro": cert_err or "Certificado indisponível no banco.",
            "cert_status_score": 2,
        })
        return status

    try:
        info = verificar_certificado(cert_path, senha)
    finally:
        try:
            Path(cert_path).unlink(missing_ok=True)
        except Exception:
            pass

    if not info.get("ok"):
        erro = str(info.get("erro", "")).strip()
        senha_invalida = _is_likely_wrong_cert_password(erro)
        status.update({
            "cert_status": "senha_errada" if senha_invalida else "erro_certificado",
            "cert_senha_invalida": bool(senha_invalida),
            "cert_erro": erro,
            "cert_status_score": 3 if senha_invalida else 2,
        })
        return status

    expirado = bool(info.get("expirado"))
    status.update({
        "cert_status": "vencido" if expirado else "ok",
        "cert_expirado": expirado,
        "cert_valido_ate": str(info.get("valido_ate", "") or ""),
        "cert_status_score": 4 if expirado else 5,
    })
    return status


def _migrate_existing_valid_certs_to_db() -> dict:
    clientes = _load_clients()
    if not clientes:
        return {
            "ok": True,
            "total_clientes": 0,
            "migrados": 0,
            "ignorados": 0,
            "falhas": [],
        }

    migrados = 0
    migrados_sem_validacao = 0
    ignorados = 0
    falhas: list[dict] = []
    alterou_clientes = False

    for idx, cliente in enumerate(clientes):
        cnpj = _only_digits(cliente.get("cnpj", ""))
        if not _validate_cnpj(cnpj):
            ignorados += 1
            continue

        if _cert_store_has(cnpj):
            if cliente.get("cert_path"):
                clientes[idx]["cert_path"] = None
                alterou_clientes = True
            ignorados += 1
            continue

        cert_path = str(cliente.get("cert_path") or "").strip()
        if cert_path:
            path_obj = Path(cert_path)
        else:
            # Fallback: caminho padrao por CNPJ no servidor legado.
            path_obj = CERTS_DIR / cnpj / "cert.pfx"

        if not path_obj.exists():
            ignorados += 1
            continue

        senha = _decrypt_cert_password(str(cliente.get("cert_password_enc", "")))
        if senha:
            info = verificar_certificado(str(path_obj), senha)
            if not info.get("ok"):
                falhas.append({"cnpj": cnpj, "erro": f"Certificado invalido: {info.get('erro', 'erro desconhecido')}"})
                continue
            if bool(info.get("expirado")):
                falhas.append({"cnpj": cnpj, "erro": "Certificado expirado; migracao ignorada."})
                continue

        try:
            cert_bytes = path_obj.read_bytes()
        except Exception as exc:
            falhas.append({"cnpj": cnpj, "erro": f"Falha ao ler arquivo: {exc}"})
            continue

        ok_store, erro_store = _cert_store_save(cnpj, path_obj.name, cert_bytes)
        if not ok_store:
            falhas.append({"cnpj": cnpj, "erro": f"Falha ao gravar no banco: {erro_store}"})
            continue

        clientes[idx]["cert_path"] = None
        alterou_clientes = True
        if senha:
            migrados += 1
        else:
            migrados_sem_validacao += 1

    if alterou_clientes:
        _save_clients(clientes)

    return {
        "ok": True,
        "total_clientes": len(clientes),
        "migrados": migrados,
        "migrados_sem_validacao": migrados_sem_validacao,
        "ignorados": ignorados,
        "falhas": falhas,
    }


PERMISSION_CATALOG = [
    {"key": "dashboard.view", "label": "Visualizar dashboard", "group": "Dashboard"},
    {"key": "regras.read", "label": "Visualizar regras", "group": "Regras"},
    {"key": "regras.write", "label": "Editar regras", "group": "Regras"},
    {"key": "processar.execute", "label": "Processar XML e gerar TXT", "group": "Processamento"},
    {"key": "ia.use", "label": "Usar recursos de IA", "group": "IA"},
    {"key": "clientes.read", "label": "Visualizar clientes", "group": "Clientes"},
    {"key": "clientes.write", "label": "Criar e editar clientes", "group": "Clientes"},
    {"key": "clientes.import", "label": "Importar clientes", "group": "Clientes"},
    {"key": "clientes.delete", "label": "Excluir clientes", "group": "Clientes"},
    {"key": "certificados.manage", "label": "Gerenciar certificados", "group": "Certificados"},
    {"key": "sefaz.download", "label": "Baixar XML da SEFAZ", "group": "SEFAZ"},
    {"key": "util.pick_folder", "label": "Selecionar pastas no servidor", "group": "Utilitários"},
    {"key": "settings.read", "label": "Visualizar configurações do sistema", "group": "Sistema"},
    {"key": "settings.write", "label": "Alterar configurações do sistema", "group": "Sistema"},
    {"key": "usuarios.manage", "label": "Gerenciar usuários e permissões", "group": "Sistema"},
]

VALID_PERMISSIONS = {item["key"] for item in PERMISSION_CATALOG}

ROLE_LABELS = {
    "admin": "Administrador",
    "operador": "Operador",
    "consulta": "Consulta",
    "custom": "Personalizado",
}

ROLE_PERMISSIONS = {
    "admin": ["*"],
    "operador": [
        "dashboard.view",
        "regras.read",
        "regras.write",
        "processar.execute",
        "ia.use",
        "clientes.read",
        "clientes.write",
        "clientes.import",
        "clientes.delete",
        "certificados.manage",
        "sefaz.download",
        "util.pick_folder",
        "settings.read",
    ],
    "consulta": [
        "dashboard.view",
        "regras.read",
        "clientes.read",
    ],
    "custom": [],
}


def _normalize_permissions(raw_permissions) -> list[str]:
    if not isinstance(raw_permissions, list):
        return []

    normalized: list[str] = []
    for perm in raw_permissions:
        key = str(perm or "").strip()
        if key and key in VALID_PERMISSIONS and key not in normalized:
            normalized.append(key)
    return normalized


def _load_users() -> list:
    try:
        raw = json.loads(USERS_PATH.read_text(encoding="utf-8"))
        users = raw.get("usuarios", [])
        return users if isinstance(users, list) else []
    except Exception:
        return []


def _save_users(users: list) -> None:
    _atomic_write_json(USERS_PATH, {"usuarios": users})


def _ensure_default_admin() -> None:
    users = _load_users()
    if users:
        return

    admin_user = os.environ.get("NFE_ADMIN_USER", "admin").strip() or "admin"
    admin_pass = os.environ.get("NFE_ADMIN_PASS", "").strip()
    if not admin_pass:
        admin_pass = secrets.token_urlsafe(18)
        app.logger.warning(
            "Nenhum usuário existe. Foi criado o administrador %r com senha temporária %r. "
            "Altere-a imediatamente e configure NFE_ADMIN_PASS na primeira instalação.",
            admin_user,
            admin_pass,
        )
    users = [{
        "id": str(uuid.uuid4()),
        "username": admin_user,
        "senha_hash": generate_password_hash(admin_pass),
        "role": "admin",
        "permissions": [],
        "ativo": True,
    }]
    _save_users(users)


def _permissions_of(user: dict) -> set[str]:
    role = str(user.get("role", "consulta")).strip().lower()
    perms = set(ROLE_PERMISSIONS.get(role, []))
    perms.update(_normalize_permissions(user.get("permissions") or []))
    return perms


def _has_permission(user: dict, perm: str) -> bool:
    perms = _permissions_of(user)
    return "*" in perms or perm in perms


def _current_user() -> dict | None:
    user_id = session.get("user_id")
    if not user_id:
        return None
    for user in _load_users():
        if user.get("id") == user_id and user.get("ativo", True):
            return user
    return None


def require_permission(permission: str):
    def _decorator(fn):
        @wraps(fn)
        def _wrapped(*args, **kwargs):
            user = _current_user()
            if not user:
                return jsonify({"ok": False, "erro": "Nao autenticado."}), 401
            if not _has_permission(user, permission):
                return jsonify({"ok": False, "erro": "Acesso negado."}), 403
            g.current_user = user
            return fn(*args, **kwargs)
        return _wrapped
    return _decorator


@app.before_request
def _auth_guard_api():
    path = request.path or ""
    if not path.startswith("/api/"):
        return None
    if path.startswith("/api/auth/"):
        return None
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        origin = str(request.headers.get("Origin", "")).rstrip("/")
        expected = str(request.host_url or "").rstrip("/")
        if origin and origin != expected:
            return jsonify({"ok": False, "erro": "Origem da requisição não autorizada."}), 403
    user = _current_user()
    if not user:
        return jsonify({"ok": False, "erro": "Nao autenticado."}), 401
    g.current_user = user
    return None


@app.errorhandler(Exception)
def _handle_api_exceptions(exc):
    """Garante retorno JSON para falhas em rotas /api/ (evita HTML no frontend)."""
    if not (request.path or "").startswith("/api/"):
        return exc

    if isinstance(exc, HTTPException):
        msg = str(exc.description or "Erro na requisição")
        return jsonify({"ok": False, "erro": msg}), int(exc.code or 500)

    app.logger.exception("Erro não tratado em %s", request.path, exc_info=exc)
    return jsonify({"ok": False, "erro": "Erro interno inesperado. Consulte os logs do servidor."}), 500


_ensure_default_admin()


# Cache de arquivos JSON lidos com muita frequência (clientes/regras) durante a
# prévia e a finalização do lote. Chaveado por (mtime, tamanho) para se
# auto-invalidar quando o arquivo muda; devolve sempre uma cópia profunda para
# preservar o isolamento entre chamadores que eventualmente mutam o resultado.
_JSON_READ_CACHE: dict[str, tuple[float, int, object]] = {}


def _read_json_cached(path: Path, default):
    """Lê `path` com cache por mtime/tamanho, retornando cópia profunda.

    Em erro de leitura, retorna `default` (nunca deixa o cache servindo dado
    velho de um arquivo que deixou de existir).
    """
    try:
        stat = path.stat()
    except OSError:
        return default
    key = str(path)
    hit = _JSON_READ_CACHE.get(key)
    if hit and hit[0] == stat.st_mtime and hit[1] == stat.st_size:
        return copy.deepcopy(hit[2])
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default
    _JSON_READ_CACHE[key] = (stat.st_mtime, stat.st_size, data)
    return copy.deepcopy(data)


def _load_rules() -> dict:
    data = _read_json_cached(RULES_PATH, None)
    if not isinstance(data, dict):
        # Mantém o contrato histórico: regras inválidas/ausentes é erro do fluxo.
        with open(RULES_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    return data


def _save_rules(data: dict) -> None:
    existing = _load_rules()
    # Preserve documentation-only fields
    for key in ("_instrucoes",):
        if key in existing:
            data.setdefault(key, existing[key])
    _atomic_write_json(RULES_PATH, data)


def _resolve_txt_output_dir(source_dir: str) -> Path:
    """Resolve pasta de saída do TXT a partir da pasta de XML.

    Estratégia:
      1. Se source_dir termina com /nfe (ou similar), usa a pasta pai + /txt
      2. Se source_dir é tipo pasta_base/CNPJ/YYYY-MM, usa /txt dentro dela
      3. Fallback: pasta_source/txt
    """
    base = Path(str(source_dir or "")).expanduser()
    if not str(base).strip():
        return TMP_DIR

    try:
        base = base.resolve()
    except Exception:
        base = base

    # Se termina com /nfe, retira e coloca /txt no pai
    if base.name.lower() in ("nfe", "xmls", "xml"):
        return base.parent / "txt"

    # Se é uma pasta mensal (YYYY-MM), cria /txt dentro dela
    if re.match(r"^\d{4}-\d{2}$", base.name):
        return base / "txt"

    # Fallback geral
    return base / "txt"


def _build_txt_filename(source_dir: str, cliente_cnpj: str, uid: str) -> str:
    """Monta um nome legível para o TXT salvo.

        Preferência:
            importacao_<YYYY-MM>_<CNPJ>_<UID>.txt
        Fallbacks:
            importacao_<pasta>_<CNPJ>_<UID>.txt
            importacao_<CNPJ>_<UID>.txt
            importacao_<UID>.txt
    """
    cnpj = _only_digits(cliente_cnpj)
    uid = "".join(c for c in str(uid or "") if c.isalnum())[:10] or uuid.uuid4().hex[:10]

    base = Path(str(source_dir or "")).expanduser()
    if not str(base).strip():
        if cnpj:
            return f"importacao_{cnpj}_{uid}.txt"
        return f"importacao_{uid}.txt"

    try:
        base = base.resolve()
    except Exception:
        pass

    # Ex.: .../2026-06/nfe -> usa o mês do diretório pai.
    month_hint = ""
    if base.name.lower() == "nfe" and base.parent.name:
        month_hint = base.parent.name.strip()
    elif base.name:
        month_hint = base.name.strip()

    month_hint = re.sub(r"[^0-9A-Za-z._-]", "-", month_hint).strip("-._")
    if month_hint and cnpj:
        return f"importacao_{month_hint}_{cnpj}_{uid}.txt"
    if month_hint and not cnpj:
        return f"importacao_{month_hint}_{uid}.txt"
    if cnpj:
        return f"importacao_{cnpj}_{uid}.txt"
    return f"importacao_{uid}.txt"


def _find_output_file_by_uid(uid: str) -> Path | None:
    uid = "".join(c for c in str(uid or "") if c.isalnum())[:10]
    if not uid:
        return None

    # Preferência: caminho persistido no histórico recente.
    for item in reversed(_recent):
        if str(item.get("uid", "")) != uid:
            continue
        p = str(item.get("arquivo_path", "")).strip()
        if p and Path(p).exists():
            return Path(p)
        break

    # Compatibilidade: formato antigo em .tmp
    legacy_candidates = [
        TMP_DIR / f"importacao_{uid}.txt",
    ]
    legacy_candidates.extend(sorted(TMP_DIR.rglob(f"importacao_*{uid}*.txt")))
    for legacy in legacy_candidates:
        if legacy.exists():
            return legacy
    return None


def _parse_xml_notes(xml_files: list, cliente_cnpj: str = "") -> tuple[list, list]:
    cliente_digits, _ = _require_processing_client(cliente_cnpj)
    notas, erros = [], []
    canceladas: set[str] = set()

    # Eventos não são NF-e e não devem aparecer como erro de leitura. Eventos
    # de cancelamento autorizados são associados à nota pela chave de acesso.
    eventos: set[Path] = set()
    for xml_file in sorted(xml_files):
        try:
            evento = read_nfe_event(str(xml_file))
            if not evento:
                continue
            eventos.add(Path(xml_file))
            chave = _only_digits(evento.get("chave", ""))
            if evento.get("cancelado") and len(chave) == 44:
                canceladas.add(chave)
        except Exception:
            # O parser principal produzirá um erro detalhado se for XML de NF-e.
            continue

    por_chave: dict[str, NotaFiscal] = {}
    for xml_file in sorted(xml_files):
        if Path(xml_file) in eventos:
            continue
        try:
            nf = parse_nfe_xml(str(xml_file))

            # Barreira central: destinatário ausente, diferente, ou cliente como
            # emitente tornam o documento inelegível para este sistema.
            if not _is_strict_incoming_nfe(nf, cliente_digits):
                continue

            chave = _only_digits(getattr(nf, "chave_acesso", ""))
            if chave in canceladas:
                nf.situacao = 2
            dedup_key = chave or f"{_only_digits(nf.cnpj_emit)}|{nf.serie}|{nf.n_nf}"
            por_chave.setdefault(dedup_key, nf)
        except Exception as exc:
            erros.append({"arquivo": Path(xml_file).name, "erro": str(exc)})
    notas.extend(por_chave.values())
    return notas, erros


def _validate_export_ready(notas: list, engine: RulesEngine, cliente_cnpj: str) -> None:
    """Impede TXT com saída, destinatário incerto ou acumulador inválido."""
    cliente_digits, _ = _require_processing_client(cliente_cnpj)
    invalidas = [nf for nf in notas if not _is_strict_incoming_nfe(nf, cliente_digits)]
    if invalidas:
        raise ValueError(
            "A geração foi bloqueada porque há documento que não é NF-e de entrada "
            "do cliente selecionado. Refaça a prévia."
        )

    regras = _load_rules()
    validos = _valid_accumulators_set(regras)
    pendentes: list[str] = []
    for nf in notas:
        if int(getattr(nf, "situacao", 0) or 0) == 2:
            continue
        for item in nf.itens:
            acumulador_forcado = getattr(item, "acumulador_forcado", None)
            if acumulador_forcado is not None:
                ok_cat, codigo_cat, msg_cat = acumuladores_catalog.validar_acumulador(acumulador_forcado)
                if not ok_cat:
                    pendentes.append(f"NF {nf.n_nf}, item {item.n_item}: [{codigo_cat}] {msg_cat}")
                continue

            resultado = _avaliar_item_fiscal(nf, item, engine, cliente_digits)
            if resultado.status != "ok":
                pendentes.append(
                    f"NF {nf.n_nf}, item {item.n_item}, acumulador {resultado.acumulador}: "
                    f"[{resultado.codigo_erro or 'PENDENTE'}] {resultado.mensagem}"
                )
                continue
            if resultado.acumulador <= 0 or (validos and resultado.acumulador not in validos):
                pendentes.append(f"NF {nf.n_nf}, item {item.n_item}, acumulador {resultado.acumulador}")

    if pendentes:
        amostra = "; ".join(pendentes[:5])
        adicional = f" e mais {len(pendentes) - 5}" if len(pendentes) > 5 else ""
        raise ValueError(
            "A geração foi bloqueada: existem itens sem acumulador válido, com divergência fiscal "
            "não aprovada ou pendentes de revisão. "
            f"Revise todas as linhas ({amostra}{adicional})."
        )


def _apply_automatic_classifications(
    notas: list,
    engine: RulesEngine,
    cliente_cnpj: str,
    cliente: dict | None = None,
    *,
    usar_ia: bool = True,
) -> dict:
    """Propõe acumuladores para itens sem regra, sem aprová-los para o TXT."""
    resumo = {"analisados": 0, "aplicados": 0, "pendentes": 0}
    regras = _load_rules()
    for nf in notas:
        if int(getattr(nf, "situacao", 0) or 0) != 0:
            continue
        for item in nf.itens:
            if getattr(item, "acumulador_forcado", None) is not None:
                continue
            atual = _avaliar_item_fiscal(nf, item, engine, cliente_cnpj)
            if atual.status == "ok":
                continue
            resumo["analisados"] += 1
            if atual.codigo_erro in ("CONFLITO_DE_REGRAS", TRANSFERENCIA_SEM_REGRA):
                resumo["pendentes"] += 1
                continue
            try:
                if usar_ia:
                    sugestao = _sugerir_ajuste_revisao(
                        cliente_cnpj=cliente_cnpj,
                        cnpj=_only_digits(nf.cnpj_emit),
                        razao_social=nf.razao_social_emit,
                        cfop=item.cfop,
                        ncm=item.ncm,
                        codigo_item=item.c_prod,
                        produto=item.x_prod,
                        natureza=atual.natureza,
                        cfop_entrada=atual.cfop_entrada,
                        regras=regras,
                        clientes=[cliente] if cliente else [],
                        engine=engine,
                    )
                else:
                    sugestao = _sugestao_por_natureza(atual.natureza, item.cfop, atual.cfop_entrada) or {}
                    if not sugestao:
                        contexto_item = {
                            "cfop": item.cfop, "ncm": item.ncm, "x_prod": item.x_prod,
                            "codigo_item": item.c_prod, "cnpj": _only_digits(nf.cnpj_emit),
                            "razao_social": nf.razao_social_emit,
                        }
                        heuristicas = _sugestoes_heuristicas([contexto_item], regras)
                        if heuristicas:
                            h = heuristicas[0]
                            sugestao = {"acumulador_sugerido": h.get("acumulador"), "motivo_sugerido": h.get("motivo", ""), "modo": "heuristica"}
                acc = int(sugestao.get("acumulador_sugerido") or 0)
                if not acc:
                    resumo["pendentes"] += 1
                    continue
                check = _avaliar_item_fiscal(
                    nf, item, engine, cliente_cnpj,
                    acumulador_sugerido=acc,
                    motivo_sugerido=str(sugestao.get("motivo_sugerido", "")),
                )
                if check.status != "ok":
                    resumo["pendentes"] += 1
                    continue
                item.acumulador_sugerido = acc
                item.motivo_sugerido = str(sugestao.get("motivo_sugerido", "Classificação automática validada"))
                resumo["aplicados"] += 1
            except Exception:
                resumo["pendentes"] += 1
    return resumo


def _review_row_key(row: dict) -> str:
    """Chave estável da linha de revisão (usada no export/import em Excel).

    Identifica unicamente um item dentro de uma prévia: cliente do processo +
    fornecedor + NF + série + item. Mantida em um único lugar para que a
    exportação e a importação gerem/exijam exatamente a mesma chave.
    """
    campos = (
        "process_cliente_cnpj",
        "cliente_cnpj",
        "n_nf",
        "serie",
        "item_indice",
    )
    return "|".join(str(row.get(campo, "") or "").strip() for campo in campos)


def _build_review_rows(
    notas: list,
    engine: RulesEngine,
    acumulador_padrao: int,
    cliente_cnpj: str = "",
    cliente_razao_social: str = "",
) -> list[dict]:
    rows: list[dict] = []
    cliente_digits, _ = _require_processing_client(cliente_cnpj)
    for nf in notas:
        if nf.situacao != 0:
            continue
        if not _is_strict_incoming_nfe(nf, cliente_digits):
            continue
        
        for item in nf.itens:
            resultado_fiscal = _avaliar_item_fiscal(nf, item, engine, cliente_digits)
            # A prévia deve refletir o resultado fiscal efetivamente validado.
            # Não exiba o acumulador padrão como se fosse uma classificação
            # válida: isso mascarava pendências como 2115/"Regras".
            if resultado_fiscal.status == "ok":
                acumulador = resultado_fiscal.acumulador
                motivo = resultado_fiscal.motivo
                acumulador_novo = acumulador
            else:
                acumulador = 0
                acumulador_novo = 0
                motivo = resultado_fiscal.mensagem or resultado_fiscal.motivo
            row = {
                "process_cliente_cnpj": _only_digits(cliente_cnpj),
                "process_cliente_razao": (cliente_razao_social or "").strip(),
                # Compatibilidade com frontend: `cliente_cnpj`/`razao_social` representam o fornecedor da linha.
                "cliente_cnpj": _only_digits(nf.cnpj_emit),
                "razao_social": nf.razao_social_emit,
                "n_nf": nf.n_nf,
                "serie": nf.serie,
                "data": nf.data_emissao.strftime("%d/%m/%Y") if getattr(nf, "data_emissao", None) else "",
                "item_indice": item.n_item,
                "cfop": item.cfop,
                "cfop_xml": item.cfop,
                "cfop_entrada": (
                    resultado_fiscal.cfop_entrada
                    if resultado_fiscal.cfop_entrada
                    else cfop_para_entrada(item.cfop, None)
                ),
                "ncm": item.ncm,
                "codigo_item": item.c_prod,
                "produto": item.x_prod,
                "acumulador_atual": acumulador,
                "acumulador_novo": acumulador_novo,
                "acumulador_sugerido": acumulador,
                "motivo_atual": motivo,
                "motivo_sugerido": motivo,
                "alerta_pendente": resultado_fiscal.status != "ok",
                # Campos da matriz fiscal (natureza, status de validação e pendências).
                "natureza_fiscal": resultado_fiscal.natureza,
                "status_validacao": resultado_fiscal.status,
                "codigo_erro_fiscal": resultado_fiscal.codigo_erro or "",
                "motivo_pendencia": resultado_fiscal.mensagem if resultado_fiscal.status != "ok" else "",
                "modo_sugerido": "regras" if resultado_fiscal.status == "ok" else "",
                "motivo_ajuste": "",
            }
            row["chave_linha"] = _review_row_key(row)
            rows.append(row)
    return rows


def _sugerir_ajuste_revisao(
    cliente_cnpj: str,
    cnpj: str,
    razao_social: str,
    cfop: str,
    ncm: str,
    codigo_item: str,
    produto: str,
    *,
    natureza: str = "",
    cfop_entrada: str = "",
    regras: dict | None = None,
    clientes: list | None = None,
    engine: "RulesEngine | None" = None,
    usar_ia: bool = True,
    ia_timeout: float | None = None,
    ia_deadline: float | None = None,
) -> dict:
    cliente = None
    perfil = ""
    aviso = ""
    if cliente_cnpj:
        clientes_ref = clientes if clientes is not None else _load_clients()
        cliente = next((c for c in clientes_ref if _only_digits(c.get("cnpj", "")) == _only_digits(cliente_cnpj)), None)
        if cliente:
            perfil = _infer_profile_from_cnaes(cliente).get("perfil", "")
        else:
            aviso = "Cliente não encontrado. Usando tabela de acumuladores e regras."

    # 0) Mapeamento configurável natureza -> acumulador (opt-in).
    #    Prioriza a decisão do contador para naturezas que hoje ficariam
    #    pendentes por ausência de regra contextual (industrialização etc.).
    sugestao_natureza = _sugestao_por_natureza(natureza, cfop, cfop_entrada)
    if sugestao_natureza:
        sugestao_natureza["perfil"] = perfil
        sugestao_natureza["aviso"] = aviso
        return sugestao_natureza

    # 1) Tenta IA (OpenRouter → Ollama → heurística com tabela completa).
    try:
        regras = regras if regras is not None else _load_rules()
        acum_ctx = _acum_context(regras)
        item_linha = {
            "cfop": str(cfop or "").strip(),
            "ncm": str(ncm or "").strip(),
            "x_prod": str(produto or "").strip(),
            "codigo_item": str(codigo_item or "").strip(),
            "cnpj": _only_digits(cnpj),
            "razao_social": str(razao_social or "").strip(),
        }

        # Monta um objeto mínimo de cliente se não existir, para passar o contexto
        cliente_ctx = cliente or {
            "cnpj": _only_digits(cliente_cnpj),
            "razao_social": "",
            "cnae_principal_codigo": "",
            "cnae_principal_descricao": "",
            "cnaes_secundarios": [],
        }
        # Inferir tipo de uso do item (matéria-prima, revenda, consumo, etc)
        item_usage = _infer_item_usage(item_linha)
        
        # Contexto expandido com CNAEs primários e secundários
        cnaes_list = []
        if cliente_ctx.get('cnae_principal_codigo'):
            cnaes_list.append(f"Principal: {cliente_ctx.get('cnae_principal_codigo')} - {cliente_ctx.get('cnae_principal_descricao', '')}")
        
        secundarios = cliente_ctx.get('cnaes_secundarios', []) or []
        for idx, sec in enumerate(secundarios, start=1):
            if isinstance(sec, dict):
                cod = sec.get('codigo', '')
                desc = sec.get('descricao', '')
                if cod:
                    cnaes_list.append(f"Secundário {idx}: {cod} - {desc}")
        
        cnaes_texto = "\n  ".join(cnaes_list) if cnaes_list else "Não informados"
        
        bloco_cliente = (
            f"Cliente processado: CNPJ {_only_digits(cliente_cnpj)}, "
            f"razão social {cliente_ctx.get('razao_social','')}\n"
            f"  CNAEs:\n  {cnaes_texto}\n"
            f"  Perfil inferido: {perfil or 'indefinido'}\n"
            f"  Tipo de item: {item_usage}."
        ) if cliente_cnpj else ""

        if usar_ia and _openrouter_available():
            prompt = _build_prompt_revisao_linha(item_linha, acum_ctx, bloco_cliente)
            raw = _openrouter_generate(
                prompt,
                OR_MODEL,
                timeout=ia_timeout,
                deadline=ia_deadline,
            )
            m = re.search(r"\{[^}]+\}", raw, re.DOTALL)
            if not m:
                raise ValueError("OpenRouter não retornou JSON")
            s = json.loads(m.group())
            acumulador_ia = int(s.get("acumulador", 0))
            motivo_ia = str(s.get("motivo", "")).strip()
            tipo = str(s.get("tipo_regra", "")).strip()
            acumulador_ia, normalizacao_msg = _normalize_ai_accumulator(acumulador_ia, regras, cfop)
            motivo_final = f"[OpenRouter/{tipo or 'cfop'}] {motivo_ia}".strip() if motivo_ia else f"[OpenRouter/{tipo or 'cfop'}]"
            if normalizacao_msg:
                motivo_final = f"{motivo_final} | {normalizacao_msg}".strip()
            return {
                "acumulador_sugerido": acumulador_ia,
                "motivo_sugerido": motivo_final,
                "perfil": perfil,
                "modo": "openrouter",
            }
    except Exception as exc_ia:
        aviso = aviso or f"IA indisponível ({exc_ia}). Usando heurística com tabela."

    # 2) Heurística com tabela completa de acumuladores como fallback.
    try:
        regras = regras if regras is not None else _load_rules()
        item_linha = {
            "cfop": str(cfop or "").strip(),
            "ncm": str(ncm or "").strip(),
            "x_prod": str(produto or "").strip(),
            "codigo_item": str(codigo_item or "").strip(),
            "cnpj": _only_digits(cnpj),
            "razao_social": str(razao_social or "").strip(),
        }
        sugestoes = _sugestoes_heuristicas([item_linha], regras)
        if sugestoes:
            s0 = sugestoes[0] if isinstance(sugestoes[0], dict) else {}
            acum_h = int(s0.get("acumulador", 0))
            motivo_h = str(s0.get("motivo", "")).strip()
            tipo_h = str(s0.get("tipo_regra", "")).strip()
            acum_h, normalizacao_msg = _normalize_ai_accumulator(acum_h, regras, cfop)
            if normalizacao_msg:
                motivo_h = f"{motivo_h} | {normalizacao_msg}".strip()
            if acum_h:
                return {
                    "acumulador_sugerido": acum_h,
                    "motivo_sugerido": f"[Heurística/{tipo_h or 'cfop'}] {motivo_h}".strip(),
                    "perfil": perfil,
                    "modo": "heuristica",
                    "aviso": aviso,
                }
    except Exception:
        pass

    # 3) Fallback final: motor de regras atual.
    if engine is None:
        engine = RulesEngine(str(RULES_PATH))
    engine.set_context(cliente_cnpj=cliente_cnpj, perfil_atividade=perfil)
    nf = SimpleNamespace(
        cnpj_emit=_only_digits(cnpj) or _only_digits(cliente_cnpj),
        razao_social_emit=razao_social or (cliente.get("razao_social", "") if cliente else ""),
        data_emissao=None, n_nf="", serie="", situacao=0,
    )
    item = SimpleNamespace(
        cfop=str(cfop or "").strip(), ncm=str(ncm or "").strip(),
        c_prod=str(codigo_item or "").strip(), x_prod=str(produto or "").strip(), n_item=1,
    )
    sugerido, motivo = engine.explain_accumulator(nf, item)
    return {
        "acumulador_sugerido": sugerido,
        "motivo_sugerido": f"[Regras] {motivo}",
        "perfil": perfil,
        "modo": "regras",
        "aviso": aviso,
    }


def _build_prompt_revisao_linha(item: dict, acum_ctx: str, contexto_cliente: str = "") -> str:
    """Prompt focado em sugerir o acumulador mais preciso para UMA linha de NF-e com análise de tipo de item e CNAEs."""
    cfop = item.get("cfop", "")
    ncm = item.get("ncm", "")
    produto = item.get("x_prod", "")
    cnpj = item.get("cnpj", "")
    razao = item.get("razao_social", "")
    bloco_ctx = f"\nCONTEXTO DO CLIENTE:\n{contexto_cliente}\n" if contexto_cliente else ""
    
    exemplos_classificacao = """
EXEMPLOS DE CLASSIFICAÇÃO CORRETA (CNAE + Tipo Item = Acumulador):
- CNAE: Bar/Restaurante (revenda), Item: Powerade (bebida) → REVENDA
- CNAE: Indústria aço (produção), Item: Aço nervurado 500 rolo → MATERIA_PRIMA/INSUMO
- CNAE: Indústria aço (produção), Item: Pino montado de=32 → COMPONENTE/INSUMO
- CNAE: Consultoria (serviço), Item: Serviço técnico → SERVICOS_TOMADOS
- CNAE: Escritório administrativo (consumo), Item: Papel A4, Caneta → MATERIAL_CONSUMO
"""
    
    return (
        "Você é especialista em escrita fiscal brasileira. Classifique UMA linha de NF-e "
        "de ENTRADA (o emitente é o FORNECEDOR) com o acumulador Domínio mais preciso.\n"
        "IMPORTANTE: O campo acumulador deve conter SOMENTE código de acumulador da tabela. "
        "NUNCA retorne CFOP (ex.: 1102, 1101) no campo acumulador.\n"
        "IMPORTANTE: Use TODOS os CNAEs (principal E secundários) para inferir a atividade real do cliente.\n"
        f"{bloco_ctx}\n"
        f"TABELA DE ACUMULADORES DISPONÍVEIS:\n{acum_ctx}\n\n"
        "GUIA DE CFOPs DE ENTRADA:\n"
        "  1102/2102 = Mercadoria p/ revenda\n"
        "  1101/2101 = Matéria-prima ou insumo (produção)\n"
        "  1551/2551 = Ativo imobilizado (máquinas, equipamentos)\n"
        "  1556/2556/1403/2403 = Uso e consumo (escritório, limpeza, material de expediente)\n"
        "  1933/2933 = Serviços tomados (consultoria, manutenção)\n"
        "  1201/2201 = Devolução\n"
        "  3xxx = Importação\n\n"
        f"{exemplos_classificacao}\n"
        f"LINHA A CLASSIFICAR:\n"
        f"  CFOP: {cfop}  NCM: {ncm}\n"
        f"  Fornecedor CNPJ: {cnpj}  Razão Social: {razao}\n"
        f"  Descrição do produto/serviço: {produto}\n\n"
        "Responda SOMENTE com JSON de objeto único (sem texto extra):\n"
        '{"acumulador": <codigo_inteiro>, "motivo": "<explicação breve>", "tipo_regra": "<cfop|cfop_ncm|fornecedor_cfop|fornecedor_cfop_ncm>"}'
    )


def _normalizar_keyword_texto(valor: str) -> str:
    texto = unicodedata.normalize("NFD", str(valor or ""))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = texto.upper()
    texto = re.sub(r"[^A-Z0-9]+", " ", texto)
    return re.sub(r"\s+", " ", texto).strip()


def _palavras_chave_aprendizado(produto: str) -> list[str]:
    texto = _normalizar_keyword_texto(produto)
    if not texto:
        return []

    keywords: list[str] = []
    if "ESPONJA" in texto:
        keywords.extend(["ESPONJA", "DUPLA FACE"])
    if "P HIG" in texto or "PAPEL HIG" in texto or "P HIGIENICO" in texto:
        keywords.extend(["P HIG", "PAPEL HIGIENICO", "DUETTO"])
    if "DET" in texto or "DETERG" in texto or "LIMPOL" in texto:
        keywords.extend(["DETERGENTE", "LIMPOL"])

    stopwords = {
        "REF", "COM", "C", "FD", "NEUTRO", "ORIGINAL", "CAIXA", "FRASCO",
        "LT", "LTS", "ML", "UN", "PCT", "ROLOS", "X", "CM", "M",
        "PARA", "SEM", "PRODUTO", "MATERIAL", "ITEM", "MARCA", "MODELO",
        "TIPO", "UNIDADE", "COR", "CLARO", "ESCURO",
    }
    for token in texto.split():
        if token.isdigit() or len(token) <= 2 or token in stopwords:
            continue
        if re.fullmatch(r"\d+[A-Z]*", token):
            continue
        keywords.append(token)

    dedup: list[str] = []
    for kw in keywords:
        if kw and kw not in dedup:
            dedup.append(kw)
    return dedup[:6]


def _manual_adjustments_to_suggestions(ajustes: list, cliente_cnpj: str = "", perfil_atividade: str = "") -> list[dict]:
    sugestoes: list[dict] = []
    if not isinstance(ajustes, list):
        return sugestoes

    for idx, raw in enumerate(ajustes, start=1):
        if not isinstance(raw, dict):
            continue
        if _eh_ajuste_transferencia(raw):
            continue

        motivo = str(raw.get("motivo", "")).strip()
        if not motivo:
            raise ValueError(f"Ajuste #{idx}: informe o motivo para cada linha alterada.")

        try:
            acumulador = int(raw.get("acumulador_novo", raw.get("acumulador")))
        except Exception:
            raise ValueError(f"Ajuste #{idx}: informe um acumulador válido para cada linha alterada.")

        acumulador_atual = raw.get("acumulador_atual")
        try:
            if acumulador_atual is not None and str(acumulador_atual).strip() != "":
                if int(acumulador_atual) == acumulador:
                    continue
        except Exception:
            pass

        # Prioriza o CNPJ do fornecedor da linha; evita gravar regra com CNPJ do cliente processado.
        cnpj = _only_digits(raw.get("cnpj", "")) or _only_digits(raw.get("cliente_cnpj", ""))
        cfop = str(raw.get("cfop", "")).strip()
        ncm = str(raw.get("ncm", "")).strip()
        codigo_item = str(raw.get("codigo_item", "")).strip()
        razao_social = str(raw.get("razao_social", "")).strip()
        produto = str(raw.get("produto", "")).strip()

        if cnpj and cfop and ncm:
            tipo_regra = "fornecedor_cfop_ncm"
        elif codigo_item:
            tipo_regra = "especifica"
        elif cnpj and cfop:
            tipo_regra = "fornecedor_cfop"
        elif cnpj and ncm:
            tipo_regra = "fornecedor_ncm"
        elif cnpj:
            tipo_regra = "fornecedor"
        elif cfop and ncm:
            tipo_regra = "cfop_ncm"
        else:
            tipo_regra = "cfop"

        sugestao = {
            "tipo_regra": tipo_regra,
            "acumulador": acumulador,
            "motivo": f"Ajuste manual: {motivo}"[:500],
            "cfops": [cfop] if cfop else [],
            "ncms": [ncm] if ncm else [],
            "cnpj": cnpj,
            "razao_social": razao_social,
            "x_prod": produto,
        }
        if codigo_item and tipo_regra == "especifica":
            sugestao["codigo_item"] = codigo_item
        sugestoes.append(sugestao)

    return sugestoes


def _aplicar_ajustes_manuais(regras: dict, ajustes: list, cliente_cnpj: str = "", perfil_atividade: str = "") -> int:
    sugestoes = _manual_adjustments_to_suggestions(ajustes, cliente_cnpj=cliente_cnpj, perfil_atividade=perfil_atividade)
    if not sugestoes:
        return 0
    return _apply_ai_suggestions_to_rules(
        regras,
        sugestoes,
        cliente_cnpj=cliente_cnpj,
        perfil_atividade=perfil_atividade,
        overwrite_existing=True,
    )


def _run_processing(
    xml_files: list,
    encoding: str,
    cliente_cnpj: str = "",
    auto_ai_rules: bool = False,
    source_dir: str = "",
) -> dict:
    engine = RulesEngine(str(RULES_PATH))
    perfil_atividade = ""
    if cliente_cnpj:
        cliente_ctx = next((c for c in _load_clients() if _only_digits(c.get("cnpj", "")) == _only_digits(cliente_cnpj)), None)
        if cliente_ctx:
            perfil_atividade = _infer_profile_from_cnaes(cliente_ctx).get("perfil", "")
    engine.set_context(cliente_cnpj=cliente_cnpj, perfil_atividade=perfil_atividade)
    notas, erros = _parse_xml_notes(xml_files, cliente_cnpj=cliente_cnpj)

    if not notas:
        raise ValueError("Nenhuma NF-e de entrada encontrada para o cliente selecionado.")

    _validate_export_ready(notas, engine, cliente_cnpj)

    uid = uuid.uuid4().hex[:10]
    out_dir = _resolve_txt_output_dir(source_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    arquivo_nome = _build_txt_filename(source_dir, cliente_cnpj, uid)
    out = out_dir / arquivo_nome

    _validate_export_ready(notas, engine, cliente_cnpj)
    stats = gerar_txt(
        notas=notas,
        rules_engine=engine,
        output_path=str(out),
        encoding=encoding,
        incluir_cabecalho=True,
        verbose=False,
    )

    # Collect unmatched items for AI rule suggestion
    _rules = _load_rules()
    _padrao = int(_rules.get("acumulador_padrao", 0))
    itens_sem_regra: list = []
    for _nf in notas:
        if _nf.situacao != 0:
            continue
        for _it in _nf.itens:
            if engine.get_accumulator(_nf, _it) == _padrao:
                itens_sem_regra.append({
                    "cfop": _it.cfop,
                    "ncm": _it.ncm,
                    "x_prod": _it.x_prod,
                    "codigo_item": _it.c_prod,
                    "cnpj": _nf.cnpj_emit,
                    "razao_social": _nf.razao_social_emit,
                })

    # Dedup para diminuir custo de inferência e manter diversidade (fornecedor+cfop+ncm).
    _seen: set[tuple[str, str, str]] = set()
    itens_sem_regra_unicos: list = []
    for it in itens_sem_regra:
        key = (
            str(it.get("cnpj", "")).strip(),
            str(it.get("cfop", "")).strip(),
            str(it.get("ncm", "")).strip(),
        )
        if key in _seen:
            continue
        _seen.add(key)
        itens_sem_regra_unicos.append(it)

    ia_auto = {
        "ativado": bool(auto_ai_rules and cliente_cnpj),
        "executado": False,
        "modo": "",
        "regras_adicionadas": 0,
        "itens_analisados": 0,
        "cliente_perfil": "",
        "aviso": "",
    }

    # Pipeline automático: sugere regras com IA (cliente+CNAE+fornecedor+CFOP+NCM),
    # aplica regras no escopo do cliente e regenera o TXT no mesmo processamento.
    if auto_ai_rules and cliente_cnpj and itens_sem_regra_unicos:
        cliente = next((c for c in _load_clients() if c.get("cnpj") == _only_digits(cliente_cnpj)), None)
        if cliente:
            ia_auto["executado"] = True
            perfil_info = _infer_profile_from_cnaes(cliente)
            ia_auto["cliente_perfil"] = perfil_info.get("perfil", "")

            contexto_auto = _build_cliente_ia_context(cliente).get("contexto", "")
            cliente_ctx = (
                f"- {cliente.get('cnpj', '')} | {cliente.get('razao_social', '')} | UF {cliente.get('uf', '')}\n"
                f"  Perfil CNAE: {perfil_info.get('perfil', 'indefinido')} | "
                f"CNAE {cliente.get('cnae_principal_codigo', '')}"
            )

            regras_ctx = _effective_rules_for_client(
                _rules,
                cliente_cnpj,
                perfil_info.get("perfil", ""),
            )
            prompt = _prompt_sugerir(
                itens_sem_regra_unicos[:_IA_PROMPT_MAX_ITENS],
                _acum_context(regras_ctx),
                prompt_usuario=(
                    "Crie regras priorizando tipo_regra fornecedor_cfop e cfop_ncm quando houver evidência "
                    "por fornecedor/NCM; use cfop apenas quando for genérico."
                ),
                contexto_usuario="Classificação automática durante geração do TXT.",
                clientes_ctx=cliente_ctx,
                contexto_cliente_auto=contexto_auto,
            )

            sugestoes = []
            modo = ""
            erro_ia = ""

            if _openrouter_available():
                try:
                    raw = _openrouter_generate(prompt, OR_MODEL)
                    match = re.search(r"\[.*\]", raw, re.DOTALL)
                    if not match:
                        raise ValueError("OpenRouter não retornou JSON array válido")
                    sugestoes = json.loads(match.group())
                    modo = "openrouter"
                except Exception as exc:
                    erro_ia = str(exc)

            if not sugestoes:
                try:
                    model_ollama = (_ollama_models() or ["llama3.1:8b"])[0]
                    raw = _ollama_generate(prompt, model_ollama)
                    match = re.search(r"\[.*\]", raw, re.DOTALL)
                    if not match:
                        raise ValueError("Ollama não retornou JSON array válido")
                    sugestoes = json.loads(match.group())
                    modo = "ollama"
                except Exception as exc:
                    erro_ia = erro_ia or str(exc)

            if not sugestoes:
                sugestoes = _sugestoes_heuristicas(itens_sem_regra_unicos, regras_ctx)
                modo = "heuristica"

            ia_auto["modo"] = modo
            ia_auto["itens_analisados"] = len(itens_sem_regra_unicos)
            if erro_ia and modo == "heuristica":
                ia_auto["aviso"] = erro_ia

            adicionadas = _apply_ai_suggestions_to_rules(
                _rules,
                sugestoes,
                cliente_cnpj=cliente_cnpj,
                perfil_atividade=perfil_info.get("perfil", ""),
            )
            ia_auto["regras_adicionadas"] = int(adicionadas)

            if adicionadas > 0:
                _save_rules(_rules)

                # Regenera com as novas regras já aplicadas.
                engine = RulesEngine(str(RULES_PATH))
                engine.set_context(
                    cliente_cnpj=cliente_cnpj,
                    perfil_atividade=perfil_info.get("perfil", ""),
                )
                stats = gerar_txt(
                    notas=notas,
                    rules_engine=engine,
                    output_path=str(out),
                    encoding=encoding,
                    incluir_cabecalho=True,
                    verbose=False,
                )

                # Recalcula pendências após auto-aprendizado.
                itens_sem_regra_final: list = []
                seen_final: set[tuple[str, str, str]] = set()
                for _nf in notas:
                    if _nf.situacao != 0:
                        continue
                    for _it in _nf.itens:
                        if engine.get_accumulator(_nf, _it) == _padrao:
                            it = {
                                "cfop": _it.cfop,
                                "ncm": _it.ncm,
                                "x_prod": _it.x_prod,
                                "codigo_item": _it.c_prod,
                                "cnpj": _nf.cnpj_emit,
                                "razao_social": _nf.razao_social_emit,
                            }
                            key = (
                                str(it.get("cnpj", "")).strip(),
                                str(it.get("cfop", "")).strip(),
                                str(it.get("ncm", "")).strip(),
                            )
                            if key in seen_final:
                                continue
                            seen_final.add(key)
                            itens_sem_regra_final.append(it)
                itens_sem_regra_unicos = itens_sem_regra_final

    audit = _build_audit_report(
        uid,
        notas,
        engine,
        _padrao,
        cliente_cnpj=cliente_cnpj,
        cliente_razao_social=(cliente.get("razao_social", "") if cliente else ""),
    )

    return {
        "ok": True,
        "uid": uid,
        "arquivo":        arquivo_nome,
        "notas":          stats["notas_processadas"],
        "itens":          stats["itens_gerados"],
        "canceladas":     stats["notas_canceladas"],
        "alertas":        stats["alertas"],
        "erros":          erros,
        "arquivo_path":   str(out),
        "auditoria":      audit["arquivo"],
        "auditoria_path": audit["path"],
        "auditoria_total": audit["total"],
        "auditoria_pendentes": audit["pendentes"],
        "itens_sem_regra": itens_sem_regra_unicos,
        "ia_auto":        ia_auto,
    }


def _auto_fill_review_rows_with_ai(
    review_rows: list[dict],
    regras: dict,
    cliente_cnpj: str,
    cliente: dict | None,
    perfil_atividade: str,
    max_items: int = 0,
    time_budget_seconds: float | None = None,
    ia_timeout: float | None = None,
) -> dict:
    """Preenche sugestões na prévia usando a mesma lógica do botão IA (linha a linha).

    `max_items <= 0` analisa TODAS as pendências (sem limite), que é o
    comportamento desejado na prévia do lote para reduzir itens sem acumulador.

    `time_budget_seconds` limita o tempo total gasto na análise (a prévia é
    uma requisição síncrona; sem teto o gunicorn mata o worker e o frontend
    recebe HTTP 500). Linhas não analisadas por falta de tempo continuam
    pendentes para revisão manual — nada é aplicado sem validação fiscal.
    """
    if not cliente_cnpj or not review_rows:
        return {
            "executado": False,
            "modo": "",
            "itens_analisados": 0,
            "sugestoes_aplicadas": 0,
            "aviso": "",
        }

    pending_rows = [row for row in review_rows if bool(row.get("alerta_pendente"))]
    if not pending_rows:
        return {
            "executado": False,
            "modo": "",
            "itens_analisados": 0,
            "sugestoes_aplicadas": 0,
            "aviso": "",
        }

    # Contexto compartilhado: evita recarregar clientes/regras e recriar o
    # RulesEngine a cada linha (a prévia do lote analisa centenas de itens).
    clientes_ref = [cliente] if cliente else []
    engine_compartilhado = RulesEngine(str(RULES_PATH))
    engine_compartilhado.set_context(cliente_cnpj=cliente_cnpj, perfil_atividade=perfil_atividade)

    orcamento = (
        LOTE_AI_BUDGET_SECONDS
        if time_budget_seconds is None
        else max(0.0, float(time_budget_seconds))
    )
    deadline = time.monotonic() + orcamento
    timeout_item = ia_timeout if ia_timeout and ia_timeout > 0 else LOTE_AI_ITEM_TIMEOUT_SECONDS

    aplicadas = 0
    erros: list[str] = []
    itens_analisados = 0
    ignorados_por_tempo = 0
    reaproveitadas = 0
    falhas_ia_seguidas = 0
    usar_ia = True
    cache: dict[tuple, dict] = {}

    def _aplicar_sugestao(row: dict, sugestao_linha: dict) -> bool:
        acc = int(sugestao_linha.get("acumulador_sugerido") or 0)
        if not acc:
            return False

        # Sugestões automáticas só viram classificação efetiva após passar
        # pelo catálogo e pela validação CFOP x acumulador.
        ok_cat, _codigo_cat, _msg_cat = acumuladores_catalog.validar_acumulador(acc)
        if not ok_cat:
            return False
        cfop_validacao = str(row.get("cfop_entrada", "")).strip() or cfop_para_entrada(row.get("cfop", ""), acc)
        natureza = str(row.get("natureza_fiscal", "") or "")
        if (
            natureza == _NATUREZA_TRANSFERENCIA
            and acumuladores_catalog.tipo_de(acc) != "transferencia"
        ):
            row["motivo_sugestao_rejeitada"] = (
                "Transferência exige um acumulador do tipo transferência."
            )
            return False
        compat = _validar_compatibilidade(
            cfop_validacao,
            acc,
            natureza=natureza,
        )
        if not compat.ok:
            row["motivo_sugestao_rejeitada"] = compat.mensagem
            return False

        motivo = str(sugestao_linha.get("motivo_sugerido", "")).strip()
        modo = str(sugestao_linha.get("modo", "regras")).strip() or "regras"
        motivo_ajuste = re.sub(r"^\[[^\]]+\]\s*", "", motivo).strip()

        row["acumulador_sugerido"] = acc
        row["acumulador_novo"] = acc
        row["cfop_entrada"] = cfop_para_entrada(row.get("cfop", ""), acc)
        row["motivo_sugerido"] = motivo or f"[IA Auto/{modo}] Sugestão automática aplicada"
        row["modo_sugerido"] = modo
        row["motivo_ajuste"] = motivo_ajuste or "Sugestão automática validada fiscalmente"
        row["sugestao_automatica_aplicada"] = True
        row["alerta_pendente"] = True  # revisão do contador ainda é obrigatória
        row["status_validacao"] = "sugerido"
        row["codigo_erro_fiscal"] = ""
        row["motivo_pendencia"] = "Sugestão automática validada fiscalmente; confirme para aplicar."
        return True

    for row in pending_rows:
        if max_items and itens_analisados >= max_items:
            break
        if deadline is not None and time.monotonic() >= deadline:
            ignorados_por_tempo = len(pending_rows) - itens_analisados
            break
        itens_analisados += 1

        chave = (
            cliente_cnpj,
            _only_digits(row.get("cliente_cnpj", "")),
            str(row.get("cfop", "")).strip(),
            str(row.get("ncm", "")).strip(),
            str(row.get("codigo_item", "")).strip(),
            str(row.get("produto", "")).strip(),
            str(row.get("natureza_fiscal", "")).strip(),
            str(row.get("cfop_entrada", "")).strip(),
        )
        sugestao_linha = cache.get(chave)
        if sugestao_linha is not None:
            reaproveitadas += 1
        else:
            try:
                sugestao_linha = _sugerir_ajuste_revisao(
                    cliente_cnpj=cliente_cnpj,
                    cnpj=_only_digits(row.get("cliente_cnpj", "")),
                    razao_social=str(row.get("razao_social", "")).strip(),
                    cfop=str(row.get("cfop", "")).strip(),
                    ncm=str(row.get("ncm", "")).strip(),
                    codigo_item=str(row.get("codigo_item", "")).strip(),
                    produto=str(row.get("produto", "")).strip(),
                    natureza=str(row.get("natureza_fiscal", "")).strip(),
                    cfop_entrada=str(row.get("cfop_entrada", "")).strip(),
                    regras=regras,
                    clientes=clientes_ref,
                    engine=engine_compartilhado,
                    usar_ia=usar_ia,
                    ia_timeout=timeout_item,
                    ia_deadline=deadline,
                )
                cache[chave] = sugestao_linha
                falhas_ia_seguidas = 0
            except Exception as exc:
                falhas_ia_seguidas += 1
                if len(erros) < 3:
                    erros.append(str(exc))
                if usar_ia and falhas_ia_seguidas >= LOTE_AI_MAX_FALHAS_SEGUIDAS:
                    # IA instável/indisponível: segue só com heurística para não
                    # gastar o orçamento de tempo repetindo a mesma falha.
                    usar_ia = False
                    if len(erros) < 3:
                        erros.append("IA desativada nesta prévia após falhas seguidas")
                continue

        if not sugestao_linha.get("acumulador_sugerido") and "IA indisponível" in str(sugestao_linha.get("aviso", "")):
            falhas_ia_seguidas += 1
            if usar_ia and falhas_ia_seguidas >= LOTE_AI_MAX_FALHAS_SEGUIDAS:
                usar_ia = False
        elif sugestao_linha.get("acumulador_sugerido"):
            falhas_ia_seguidas = 0

        if _aplicar_sugestao(row, sugestao_linha):
            aplicadas += 1

    aviso = ""
    if erros:
        aviso = "erros: " + "; ".join(erros)
    if ignorados_por_tempo:
        aviso = (
            f"{aviso + ' | ' if aviso else ''}"
            f"tempo limite da IA atingido: {ignorados_por_tempo} item(ns) seguem pendentes para revisão manual"
        )

    return {
        "executado": True,
        "modo": "linha",
        "itens_analisados": itens_analisados,
        "sugestoes_aplicadas": aplicadas,
        "sugestoes_reaproveitadas": reaproveitadas,
        "itens_ignorados_por_tempo": ignorados_por_tempo,
        "ia_desativada": not usar_ia,
        "aviso": aviso,
    }


def _build_processing_preview(
    xml_files: list,
    encoding: str,
    cliente_cnpj: str = "",
    source_dir: str = "",
) -> dict:
    engine = RulesEngine(str(RULES_PATH))
    perfil_atividade = ""
    cliente = None
    if cliente_cnpj:
        cliente = next((c for c in _load_clients() if _only_digits(c.get("cnpj", "")) == _only_digits(cliente_cnpj)), None)
        if cliente:
            perfil_atividade = _infer_profile_from_cnaes(cliente).get("perfil", "")
    engine.set_context(cliente_cnpj=cliente_cnpj, perfil_atividade=perfil_atividade)
    notas, erros = _parse_xml_notes(xml_files, cliente_cnpj=cliente_cnpj)

    if not notas:
        raise ValueError("Nenhuma NF-e de entrada encontrada para o cliente selecionado.")

    _rules = _load_rules()
    _padrao = int(_rules.get("acumulador_padrao", 0))
    review_rows = _build_review_rows(
        notas,
        engine,
        _padrao,
        cliente_cnpj=cliente_cnpj,
        cliente_razao_social=(cliente.get("razao_social", "") if cliente else ""),
    )

    ia_auto_previa = _auto_fill_review_rows_with_ai(
        review_rows,
        _rules,
        cliente_cnpj=cliente_cnpj,
        cliente=cliente,
        perfil_atividade=perfil_atividade,
    )

    audit = _build_audit_report(
        uuid.uuid4().hex[:10],
        notas,
        engine,
        _padrao,
        cliente_cnpj=cliente_cnpj,
        cliente_razao_social=(cliente.get("razao_social", "") if cliente else ""),
    )

    total_itens = len(review_rows)
    itens_sem_regra = []
    for row in review_rows:
        if row.get("alerta_pendente"):
            itens_sem_regra.append({
                "cfop": row.get("cfop", ""),
                "ncm": row.get("ncm", ""),
                "x_prod": row.get("produto", ""),
                "codigo_item": row.get("codigo_item", ""),
                "cnpj": row.get("cliente_cnpj", ""),
                "razao_social": row.get("razao_social", ""),
            })

    return {
        "ok": True,
        "preparacao": True,
        "cliente_cnpj": _only_digits(cliente_cnpj),
        "cliente_perfil": perfil_atividade,
        "notas": len(notas),
        "itens": total_itens,
        "alertas": sum(1 for r in review_rows if r.get("alerta_pendente")),
        "erros": erros,
        "review_rows": review_rows,
        "review_total": total_itens,
        "arquivo": audit["arquivo"],
        "auditoria": audit["arquivo"],
        "auditoria_path": audit["path"],
        "auditoria_total": audit["total"],
        "auditoria_pendentes": audit["pendentes"],
        "itens_sem_regra": itens_sem_regra,
        "ia_auto_previa": ia_auto_previa,
        "encoding": encoding,
        "source_dir": source_dir,
    }


def _store_uploaded_xml_files(files) -> tuple[str, Path, list]:
    token = uuid.uuid4().hex[:10]
    upload_dir = TMP_DIR / f"up_preview_{token}"
    upload_dir.mkdir(parents=True, exist_ok=True)

    for f in files:
        if f.filename and f.filename.lower().endswith(".xml"):
            f.save(str(upload_dir / Path(f.filename).name))

    xml_files = list(upload_dir.glob("*.xml")) + list(upload_dir.glob("*.XML"))
    return token, upload_dir, xml_files


def _sanitize_preview_token(raw: str) -> str:
    token = "".join(c for c in str(raw or "") if c.isalnum())[:12]
    return token


def _mes_ano_valido(mes_ano: str) -> bool:
    return bool(re.fullmatch(r"\d{4}-\d{2}", str(mes_ano or "").strip()))


def _lote_preview_file(token: str) -> Path:
    safe = _sanitize_preview_token(token)
    return LOTE_PREVIEW_DIR / f"{safe}.json"


def _store_lote_preview_payload(payload: dict) -> str:
    token = uuid.uuid4().hex[:12]
    f = _lote_preview_file(token)
    f.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return token


def _load_lote_preview_payload(token: str) -> dict | None:
    safe = _sanitize_preview_token(token)
    if not safe:
        return None
    f = _lote_preview_file(safe)
    if not f.exists():
        return None
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _remove_lote_stage(stage_dir_raw: str | Path | None) -> None:
    if not stage_dir_raw:
        return
    try:
        stage_dir = Path(stage_dir_raw).resolve()
        preview_root = LOTE_PREVIEW_DIR.resolve()
        if (
            stage_dir.parent == preview_root
            and stage_dir.name.startswith("stage_")
            and stage_dir.is_dir()
        ):
            shutil.rmtree(stage_dir)
    except OSError as exc:
        _lote_log(f"falha_limpeza_stage pasta={stage_dir_raw} erro={exc}", "warning")


def _cleanup_expired_lote_previews(max_age_seconds: int = 24 * 60 * 60) -> None:
    cutoff = time.time() - max(60, int(max_age_seconds))
    try:
        candidates = list(LOTE_PREVIEW_DIR.glob("stage_*")) + list(LOTE_PREVIEW_DIR.glob("*.json"))
    except OSError:
        return
    for candidate in candidates:
        try:
            if candidate.stat().st_mtime >= cutoff:
                continue
            if candidate.is_dir():
                _remove_lote_stage(candidate)
            elif candidate.is_file():
                candidate.unlink()
        except OSError:
            continue


def _discard_lote_preview(token: str) -> None:
    payload = _load_lote_preview_payload(token)
    if payload:
        _remove_lote_stage(payload.get("stage_dir"))
    preview_file = _lote_preview_file(token)
    try:
        if preview_file.is_file():
            preview_file.unlink()
    except OSError as exc:
        _lote_log(f"falha_limpeza_previa arquivo={preview_file} erro={exc}", "warning")


def _stage_lote_entries(entries: list[dict]) -> tuple[list[dict], Path]:
    """Copia XMLs remotos em paralelo para leitura local durante previa/finalizacao."""
    _cleanup_expired_lote_previews()
    stage_dir = LOTE_PREVIEW_DIR / f"stage_{uuid.uuid4().hex[:12]}"
    stage_dir.mkdir(parents=True, exist_ok=False)
    staged_entries: list[dict] = []
    copy_jobs: list[tuple[Path, Path]] = []

    for entry_index, entry in enumerate(entries):
        staged_entry = dict(entry)
        entry_dir = stage_dir / f"entry_{entry_index:04d}"
        entry_dir.mkdir(parents=True, exist_ok=False)
        staged_xml_files: list[str] = []
        for xml_index, raw_path in enumerate(entry.get("xml_files") or []):
            source = Path(str(raw_path))
            destination = entry_dir / f"{xml_index:06d}_{source.name}"
            copy_jobs.append((source, destination))
            staged_xml_files.append(str(destination))
        staged_entry["xml_files"] = staged_xml_files
        staged_entries.append(staged_entry)

    if not copy_jobs:
        _remove_lote_stage(stage_dir)
        raise ValueError("Nenhum XML encontrado para preparar a previa do lote.")

    try:
        workers_raw = os.getenv("NFE_LOTE_STAGE_WORKERS", "16")
        workers = max(1, min(int(workers_raw), 32, len(copy_jobs)))
    except (TypeError, ValueError):
        workers = min(16, len(copy_jobs))

    started_at = time.monotonic()
    try:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            list(executor.map(lambda job: shutil.copyfile(job[0], job[1]), copy_jobs))
    except Exception as exc:
        _remove_lote_stage(stage_dir)
        raise ValueError(f"Nao foi possivel preparar os XMLs do lote: {exc}") from exc

    elapsed = time.monotonic() - started_at
    _lote_log(
        f"stage_concluido xmls={len(copy_jobs)} workers={workers} segundos={elapsed:.2f} pasta={stage_dir}"
    )
    return staged_entries, stage_dir


def _lote_log(message: str, level: str = "info") -> None:
    try:
        logger = app.logger
        log_fn = getattr(logger, level, logger.info)
        log_fn(f"[lote] {message}")
    except Exception:
        print(f"[lote] {message}")


def _collect_lote_entries(
    mes_ano: str,
    clientes_cnpj: list[str] | None = None,
    progress_cb=None,
) -> tuple[list[dict], dict]:
    settings = _load_settings()
    pasta_base = str(settings.get("pasta_base_downloads", "")).strip()
    if not pasta_base:
        raise ValueError("Pasta base (servidor local mapeado) não configurada. Defina em Configurações antes de processar em lote.")

    base_path = Path(pasta_base).expanduser()
    if not base_path.exists() or not base_path.is_dir():
        raise ValueError(f"Pasta base não encontrada: {pasta_base}")

    filtro = set(_only_digits(c) for c in (clientes_cnpj or []) if _validate_cnpj(_only_digits(c)))
    clientes = []
    for c in _load_clients():
        cnpj = _only_digits(c.get("cnpj", ""))
        if not _validate_cnpj(cnpj):
            continue
        if filtro and cnpj not in filtro:
            continue
        if not bool(c.get("ativo", True)):
            continue
        clientes.append(c)

    entries: list[dict] = []
    stats = {
        "clientes_totais": len(clientes),
        "clientes_com_xml": 0,
        "clientes_sem_pasta": 0,
        "clientes_sem_xml": 0,
        "xml_total": 0,
    }

    _lote_log(
        f"inicio mes={mes_ano} base={base_path} clientes={len(clientes)} filtro={'sim' if filtro else 'nao'}"
    )

    def _xmls_por_mes(paths: list[Path]) -> list[Path]:
        if not mes_ano:
            return paths
        filtrados: list[Path] = []
        for xml_path in paths:
            try:
                if _extrair_mes_ano_xml(xml_path.read_bytes()) == mes_ano:
                    filtrados.append(xml_path)
            except Exception:
                continue
        return filtrados

    def _scan_cliente(cliente: dict) -> dict:
        cnpj = _only_digits(cliente.get("cnpj", ""))
        source_dir = _resolve_client_month_nfe_path(cnpj, mes_ano, deep_search=False)
        candidate_dirs: list[tuple[Path, bool]] = []
        for candidate, month_scoped in (
            (source_dir, True),
            (base_path / cnpj / "nfe", False),
            (base_path / cnpj, False),
        ):
            if candidate.exists() and candidate.is_dir() and candidate not in candidate_dirs:
                candidate_dirs.append((candidate, month_scoped))

        if not candidate_dirs:
            return {
                "status": "sem_pasta",
                "cliente": cliente,
                "cnpj": cnpj,
                "source_dir": source_dir,
                "candidate_dirs": candidate_dirs,
                "xml_files": [],
            }

        xml_files: list[Path] = []
        matched_dir: Path | None = None
        for candidate, month_scoped in candidate_dirs:
            encontrados = sorted(set(list(candidate.rglob("*.xml")) + list(candidate.rglob("*.XML"))))
            if not encontrados:
                # Se a pasta mensal existe, sua ausência de XML é conclusiva.
                # Não percorra o histórico do CNPJ, que pode conter anos de
                # arquivos e fica especialmente lento em volumes SMB.
                if month_scoped:
                    break
                continue
            # A pasta resolvida por mês (CNPJ/AAAA-MM/nfe e variantes)
            # já delimita o período. Evita abrir cada XML pela rede SMB
            # apenas para extrair novamente a data de emissão.
            if not month_scoped:
                encontrados = _xmls_por_mes(encontrados)
            if encontrados:
                xml_files = encontrados
                matched_dir = candidate
                break

        if not xml_files:
            return {
                "status": "sem_xml",
                "cliente": cliente,
                "cnpj": cnpj,
                "source_dir": source_dir,
                "candidate_dirs": candidate_dirs,
                "xml_files": [],
            }

        if matched_dir is not None:
            source_dir = matched_dir
        return {
            "status": "ok",
            "cliente": cliente,
            "cnpj": cnpj,
            "source_dir": source_dir,
            "candidate_dirs": candidate_dirs,
            "xml_files": xml_files,
        }

    try:
        scan_workers = int(os.environ.get("NFE_LOTE_SCAN_WORKERS", "8"))
    except (TypeError, ValueError):
        scan_workers = 8
    scan_workers = max(1, min(scan_workers, 16, len(clientes) or 1))

    with ThreadPoolExecutor(max_workers=scan_workers, thread_name_prefix="lote-scan") as executor:
        scan_results = executor.map(_scan_cliente, clientes)
        for scan_idx, scan in enumerate(scan_results, start=1):
            if progress_cb is not None:
                try:
                    progress_cb(
                        {
                            "etapa": "varrendo_pastas",
                            "clientes_processados": scan_idx,
                            "clientes_total": len(clientes),
                        }
                    )
                except Exception:
                    pass
            status = scan["status"]
            cliente = scan["cliente"]
            cnpj = scan["cnpj"]
            source_dir = scan["source_dir"]
            _lote_log(f"checando cnpj={cnpj} pasta={source_dir}")

            if status == "sem_pasta":
                stats["clientes_sem_pasta"] += 1
                _lote_log(f"sem_pasta cnpj={cnpj} pasta={source_dir}", "warning")
                continue
            if status == "sem_xml":
                stats["clientes_sem_xml"] += 1
                _lote_log(
                    f"sem_xml cnpj={cnpj} pasta={source_dir} "
                    f"candidatos={[str(c) for c, _ in scan['candidate_dirs']]}",
                    "warning",
                )
                continue

            xml_files = scan["xml_files"]
            stats["clientes_com_xml"] += 1
            stats["xml_total"] += len(xml_files)
            _lote_log(f"encontrados cnpj={cnpj} pasta={source_dir} xmls={len(xml_files)}")
            entries.append({
                "cliente_cnpj": cnpj,
                "cliente_razao_social": str(cliente.get("razao_social", "")).strip(),
                "source_dir": str(source_dir),
                "xml_files": [str(p) for p in xml_files],
            })

    return entries, stats


def _build_processing_preview_lote(
    mes_ano: str,
    encoding: str,
    clientes_cnpj: list[str] | None = None,
    progress_cb=None,
) -> dict:
    """Monta a prévia do lote.

    `progress_cb` recebe dicionários de andamento ({etapa, ...}) para a versão
    assíncrona da prévia. A prévia é demorada (varredura SMB + IA), por isso
    o endpoint síncrono foi mantido apenas como compatibilidade.
    """
    if not _mes_ano_valido(mes_ano):
        raise ValueError("Informe o ano-mês no formato AAAA-MM.")

    def _report(**info) -> None:
        if progress_cb is None:
            return
        try:
            progress_cb(info)
        except Exception:
            pass

    _report(etapa="varrendo_pastas", percentual=2)
    entries, stats = _collect_lote_entries(
        mes_ano,
        clientes_cnpj=clientes_cnpj,
        progress_cb=lambda info: _report(
            percentual=min(25, 2 + int(23 * info.get("clientes_processados", 0) / max(1, info.get("clientes_total", 1)))),
            **info,
        ),
    )
    if not entries:
        _lote_log(
            "nenhum_xml_encontrado "
            f"mes={mes_ano} totais={stats['clientes_totais']} "
            f"com_xml={stats['clientes_com_xml']} sem_pasta={stats['clientes_sem_pasta']} sem_xml={stats['clientes_sem_xml']}",
            "warning",
        )
        raise ValueError("Nenhum XML encontrado para os clientes ativos no mês informado.")

    _report(etapa="arquivos_encontrados", percentual=26, clientes=len(entries))
    entries, stage_dir = _stage_lote_entries(entries)
    _report(etapa="lendo_xmls", percentual=30)

    regras = _load_rules()
    acumulador_padrao = int(regras.get("acumulador_padrao", 0))
    review_rows: list[dict] = []
    erros: list[dict] = []
    itens_sem_regra: list[dict] = []
    lote_resumo: list[dict] = []
    ia_auto_resumo: list[dict] = []
    total_notas = 0
    # Orçamento ÚNICO de IA para toda a prévia do lote: garante que a
    # requisição (síncrona) termine antes do timeout do gunicorn.
    ia_deadline = time.monotonic() + LOTE_AI_BUDGET_SECONDS

    for entry_idx, entry in enumerate(entries, start=1):
        _report(
            etapa="processando_clientes",
            percentual=30 + int(60 * (entry_idx - 1) / max(1, len(entries))),
            clientes_processados=entry_idx - 1,
            clientes_total=len(entries),
        )
        cliente_cnpj = _only_digits(entry.get("cliente_cnpj", ""))
        cliente_razao = str(entry.get("cliente_razao_social", "")).strip()
        source_dir = str(entry.get("source_dir", "")).strip()
        xml_files = [Path(p) for p in (entry.get("xml_files") or [])]

        engine = RulesEngine(str(RULES_PATH))
        cliente_ctx = next((c for c in _load_clients() if _only_digits(c.get("cnpj", "")) == cliente_cnpj), None)
        perfil = _infer_profile_from_cnaes(cliente_ctx).get("perfil", "") if cliente_ctx else ""
        engine.set_context(cliente_cnpj=cliente_cnpj, perfil_atividade=perfil)

        notas, erros_cliente = _parse_xml_notes(xml_files, cliente_cnpj=cliente_cnpj)
        total_notas += len(notas)
        if erros_cliente:
            for e in erros_cliente:
                erros.append({
                    "cliente_cnpj": cliente_cnpj,
                    "cliente_razao_social": cliente_razao,
                    **e,
                })

        if not notas:
            lote_resumo.append({
                "cliente_cnpj": cliente_cnpj,
                "cliente_razao_social": cliente_razao,
                "source_dir": source_dir,
                "notas": 0,
                "itens": 0,
                "alertas": 0,
                "erros": len(erros_cliente),
            })
            continue

        rows_cliente = _build_review_rows(
            notas,
            engine,
            acumulador_padrao,
            cliente_cnpj=cliente_cnpj,
            cliente_razao_social=cliente_razao,
        )

        # Aplica sugestao automatica na previa de lote com a mesma logica do botao IA.
        ia_restante = max(0.0, ia_deadline - time.monotonic())
        ia_auto_cliente = _auto_fill_review_rows_with_ai(
            rows_cliente,
            regras,
            cliente_cnpj=cliente_cnpj,
            cliente=cliente_ctx,
            perfil_atividade=perfil,
            time_budget_seconds=ia_restante,
            ia_timeout=LOTE_AI_ITEM_TIMEOUT_SECONDS,
        )
        _lote_log(
            f"ia_auto cnpj={cliente_cnpj} analisados={ia_auto_cliente.get('itens_analisados', 0)} "
            f"aplicadas={ia_auto_cliente.get('sugestoes_aplicadas', 0)} "
            f"ignorados_tempo={ia_auto_cliente.get('itens_ignorados_por_tempo', 0)} "
            f"desativada={ia_auto_cliente.get('ia_desativada', False)}"
        )
        ia_auto_resumo.append({
            "cliente_cnpj": cliente_cnpj,
            "cliente_razao_social": cliente_razao,
            "executado": bool(ia_auto_cliente.get("executado")),
            "itens_analisados": int(ia_auto_cliente.get("itens_analisados") or 0),
            "sugestoes_aplicadas": int(ia_auto_cliente.get("sugestoes_aplicadas") or 0),
            "sugestoes_reaproveitadas": int(ia_auto_cliente.get("sugestoes_reaproveitadas") or 0),
            "itens_ignorados_por_tempo": int(ia_auto_cliente.get("itens_ignorados_por_tempo") or 0),
            "ia_desativada": bool(ia_auto_cliente.get("ia_desativada")),
            "aviso": str(ia_auto_cliente.get("aviso", "") or ""),
        })

        review_rows.extend(rows_cliente)

        alertas_cliente = 0
        for row in rows_cliente:
            if row.get("alerta_pendente"):
                alertas_cliente += 1
                itens_sem_regra.append({
                    "process_cliente_cnpj": row.get("process_cliente_cnpj", ""),
                    "process_cliente_razao": row.get("process_cliente_razao", ""),
                    "cfop": row.get("cfop", ""),
                    "ncm": row.get("ncm", ""),
                    "x_prod": row.get("produto", ""),
                    "codigo_item": row.get("codigo_item", ""),
                    "cnpj": row.get("cliente_cnpj", ""),
                    "razao_social": row.get("razao_social", ""),
                })

        lote_resumo.append({
            "cliente_cnpj": cliente_cnpj,
            "cliente_razao_social": cliente_razao,
            "source_dir": source_dir,
            "notas": len(notas),
            "itens": len(rows_cliente),
            "alertas": alertas_cliente,
            "erros": len(erros_cliente),
        })

    if not review_rows:
        _remove_lote_stage(stage_dir)
        raise ValueError("Nenhuma nota fiscal válida encontrada para revisão no lote informado.")

    # Resumo das transferências sem rota: agrupa em (empresa, CFOP de entrada)
    # para que o contador cadastre poucas rotas coringa (empresa+CFOP, com
    # origem/destino vazios) em vez de revisar item a item.
    transferencias_agrupadas: dict[tuple[str, str], int] = {}
    for row in review_rows:
        if row.get("codigo_erro_fiscal") != TRANSFERENCIA_SEM_REGRA:
            continue
        empresa = _only_digits(row.get("process_cliente_cnpj", ""))
        cfop_entrada = str(row.get("cfop_entrada", "") or "").strip()
        chave = (empresa, cfop_entrada)
        transferencias_agrupadas[chave] = transferencias_agrupadas.get(chave, 0) + 1
    transferencias_sem_rota = sorted(
        (
            {
                "empresa_cnpj": empresa,
                "empresa_raiz": empresa[:8] if len(empresa) == 14 else empresa,
                "cfop_entrada": cfop_entrada,
                "itens": itens,
            }
            for (empresa, cfop_entrada), itens in transferencias_agrupadas.items()
        ),
        key=lambda r: r["itens"],
        reverse=True,
    )

    _report(etapa="montando_previa", percentual=95)
    payload = {
        "mes_ano": mes_ano,
        "entries": entries,
        "stage_dir": str(stage_dir),
    }
    try:
        token = _store_lote_preview_payload(payload)
    except Exception:
        _remove_lote_stage(stage_dir)
        raise

    return {
        "ok": True,
        "preparacao": True,
        "lote": True,
        "mes_ano": mes_ano,
        "notas": total_notas,
        "itens": len(review_rows),
        "alertas": sum(1 for r in review_rows if r.get("alerta_pendente")),
        "erros": erros,
        "review_rows": review_rows,
        "review_total": len(review_rows),
        "itens_sem_regra": itens_sem_regra,
        "transferencias_sem_rota": transferencias_sem_rota,
        "ia_auto_previa_lote": ia_auto_resumo,
        "encoding": encoding,
        "source_kind": "lote",
        "source_ref": token,
        "lote_resumo": lote_resumo,
        "lote_stats": stats,
    }


def _finalize_processing_lote_from_preview(
    token: str,
    encoding: str,
    ajustes: list | None = None,
    usuario: str = "",
) -> dict:
    payload = _load_lote_preview_payload(token)
    if not payload:
        raise ValueError("Prévia de lote não encontrada. Refaça a prévia para continuar.")

    entries = payload.get("entries") or []
    if not isinstance(entries, list) or not entries:
        raise ValueError("Prévia de lote inválida. Refaça a prévia para continuar.")

    ajustes_list = ajustes if isinstance(ajustes, list) else []
    ajustes_por_cliente: dict[str, list] = {}
    for raw in ajustes_list:
        if not isinstance(raw, dict):
            continue
        cnpj_proc = _only_digits(raw.get("process_cliente_cnpj", ""))
        if not _validate_cnpj(cnpj_proc):
            continue
        ajustes_por_cliente.setdefault(cnpj_proc, []).append(raw)

    regras = _load_rules()
    ajustes_aplicados = 0
    rotas_transferencia_aplicadas = 0

    regras_after = _load_rules()
    acumulador_padrao = int(regras_after.get("acumulador_padrao", 0))

    resultados: list[dict] = []
    erros_globais: list[dict] = []
    total_notas = 0
    total_itens = 0
    total_canceladas = 0
    total_forcados = 0

    for entry in entries:
        cliente_cnpj = _only_digits(entry.get("cliente_cnpj", ""))
        cliente_razao = str(entry.get("cliente_razao_social", "")).strip()
        source_dir = str(entry.get("source_dir", "")).strip()
        xml_paths = [str(p) for p in (entry.get("xml_files") or []) if str(p).strip()]
        xml_files = [Path(p) for p in xml_paths if Path(p).exists()]

        if not xml_files:
            resultados.append({
                "ok": False,
                "cliente_cnpj": cliente_cnpj,
                "cliente_razao_social": cliente_razao,
                "message": "Nenhum XML encontrado no momento da geração.",
            })
            continue

        notas, erros = _parse_xml_notes(xml_files, cliente_cnpj=cliente_cnpj)
        if erros:
            for e in erros:
                erros_globais.append({
                    "cliente_cnpj": cliente_cnpj,
                    "cliente_razao_social": cliente_razao,
                    **e,
                })

        if not notas:
            resultados.append({
                "ok": False,
                "cliente_cnpj": cliente_cnpj,
                "cliente_razao_social": cliente_razao,
                "message": "Nenhuma nota fiscal válida encontrada para este cliente.",
                "erros": erros,
            })
            continue

        ajustes_cliente = ajustes_por_cliente.get(cliente_cnpj, [])
        engine = RulesEngine(str(RULES_PATH))
        cliente_ctx = next((c for c in _load_clients() if _only_digits(c.get("cnpj", "")) == cliente_cnpj), None)
        perfil = _infer_profile_from_cnaes(cliente_ctx).get("perfil", "") if cliente_ctx else ""
        engine.set_context(cliente_cnpj=cliente_cnpj, perfil_atividade=perfil)

        try:
            ajustes_cliente = _validar_ajustes_da_revisao(
                notas, ajustes_cliente, cliente_cnpj, engine
            )
        except ValueError as exc:
            resultados.append({
                "ok": False,
                "cliente_cnpj": cliente_cnpj,
                "cliente_razao_social": cliente_razao,
                "message": str(exc),
            })
            continue

        rotas_transferencia_aplicadas += _aplicar_rotas_transferencia_confirmadas(
            ajustes_cliente,
            empresa_cnpj=cliente_cnpj,
            usuario=usuario,
        )

        sugestoes = _manual_adjustments_to_suggestions(
            ajustes_cliente,
            cliente_cnpj=cliente_cnpj,
            perfil_atividade=perfil,
        )
        if sugestoes:
            adicionadas = _apply_ai_suggestions_to_rules(
                regras,
                sugestoes,
                cliente_cnpj=cliente_cnpj,
                perfil_atividade=perfil,
                overwrite_existing=True,
            )
            ajustes_aplicados += adicionadas
            if adicionadas > 0:
                _save_rules(regras)

        ajustes_forcados = _aplicar_ajustes_validos_como_overrides(notas, ajustes_cliente) if ajustes_cliente else 0
        total_forcados += int(ajustes_forcados)
        try:
            _validate_export_ready(notas, engine, cliente_cnpj)
        except ValueError as exc:
            resultados.append({
                "ok": False,
                "cliente_cnpj": cliente_cnpj,
                "cliente_razao_social": cliente_razao,
                "message": str(exc),
            })
            continue

        uid = uuid.uuid4().hex[:10]
        out_dir = _resolve_txt_output_dir(source_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        arquivo_nome = _build_txt_filename(source_dir, cliente_cnpj, uid)
        out = out_dir / arquivo_nome

        stats = gerar_txt(
            notas=notas,
            rules_engine=engine,
            output_path=str(out),
            encoding=encoding,
            incluir_cabecalho=True,
            verbose=False,
        )

        audit = _build_audit_report(
            uid,
            notas,
            engine,
            acumulador_padrao,
            cliente_cnpj=cliente_cnpj,
            cliente_razao_social=cliente_razao,
        )

        item_result = {
            "ok": True,
            "uid": uid,
            "cliente_cnpj": cliente_cnpj,
            "cliente_razao_social": cliente_razao,
            "arquivo": arquivo_nome,
            "arquivo_path": str(out),
            "notas": stats["notas_processadas"],
            "itens": stats["itens_gerados"],
            "canceladas": stats["notas_canceladas"],
            "alertas": stats["alertas"],
            "erros": erros,
            "auditoria": audit["arquivo"],
            "auditoria_path": audit["path"],
            "auditoria_total": audit["total"],
            "auditoria_pendentes": audit["pendentes"],
            "ajustes_forcados_itens": int(ajustes_forcados),
        }
        resultados.append(item_result)

        _recent.append(item_result)
        if len(_recent) > 20:
            _recent.pop(0)

        total_notas += int(stats["notas_processadas"])
        total_itens += int(stats["itens_gerados"])
        total_canceladas += int(stats["notas_canceladas"])

    clientes_ok = sum(1 for r in resultados if r.get("ok"))
    summary = {
        "ok": True,
        "lote": True,
        "mes_ano": str(payload.get("mes_ano", "")).strip(),
        "clientes_processados": clientes_ok,
        "clientes_total": len(entries),
        "notas": total_notas,
        "itens": total_itens,
        "canceladas": total_canceladas,
        "alertas": [],
        "erros": erros_globais,
        "resultados": resultados,
        "ajustes_recebidos": len(ajustes_list),
        "ajustes_aplicados": int(ajustes_aplicados),
        "rotas_transferencia_aplicadas": int(rotas_transferencia_aplicadas),
        "ajustes_forcados_itens": int(total_forcados),
    }

    _recent.append({
        "ok": True,
        "lote": True,
        "timestamp": datetime.now().isoformat(),
        "clientes_processados": clientes_ok,
        "clientes_total": len(entries),
        "notas": total_notas,
        "itens": total_itens,
        "canceladas": total_canceladas,
    })
    if len(_recent) > 20:
        _recent.pop(0)

    return summary


def _finalize_processing_from_files(
    xml_files: list,
    encoding: str,
    cliente_cnpj: str = "",
    source_dir: str = "",
    ajustes: list | None = None,
    usuario: str = "",
) -> dict:
    notas, erros = _parse_xml_notes(xml_files, cliente_cnpj=cliente_cnpj)
    if not notas:
        raise ValueError("Nenhuma NF-e de entrada encontrada para o cliente selecionado.")

    regras = _load_rules()
    cliente = None
    perfil = ""
    if cliente_cnpj:
        cliente = next((c for c in _load_clients() if _only_digits(c.get("cnpj", "")) == _only_digits(cliente_cnpj)), None)
        if cliente:
            perfil = _infer_profile_from_cnaes(cliente).get("perfil", "")

    ajustes_list = ajustes if isinstance(ajustes, list) else []
    ajustes_recebidos = len(ajustes_list)

    engine_pre_validacao = RulesEngine(str(RULES_PATH))
    engine_pre_validacao.set_context(cliente_cnpj=cliente_cnpj, perfil_atividade=perfil)
    ajustes_list = _validar_ajustes_da_revisao(
        notas, ajustes_list, cliente_cnpj, engine_pre_validacao
    )

    rotas_transferencia_aplicadas = _aplicar_rotas_transferencia_confirmadas(
        ajustes_list,
        empresa_cnpj=cliente_cnpj,
        usuario=usuario,
    )
    adicionadas = 0
    if ajustes_list:
        adicionadas = _aplicar_ajustes_manuais(regras, ajustes_list, cliente_cnpj=cliente_cnpj, perfil_atividade=perfil)
        if adicionadas > 0:
            _save_rules(regras)

    ajustes_forcados_itens = _aplicar_ajustes_validos_como_overrides(notas, ajustes_list) if ajustes_list else 0

    engine = RulesEngine(str(RULES_PATH))
    engine.set_context(cliente_cnpj=cliente_cnpj, perfil_atividade=perfil)
    _validate_export_ready(notas, engine, cliente_cnpj)

    uid = uuid.uuid4().hex[:10]
    out_dir = _resolve_txt_output_dir(source_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    arquivo_nome = _build_txt_filename(source_dir, cliente_cnpj, uid)
    out = out_dir / arquivo_nome

    stats = gerar_txt(
        notas=notas,
        rules_engine=engine,
        output_path=str(out),
        encoding=encoding,
        incluir_cabecalho=True,
        verbose=False,
    )

    _rules_after = _load_rules()
    _padrao = int(_rules_after.get("acumulador_padrao", 0))
    audit = _build_audit_report(
        uid,
        notas,
        engine,
        _padrao,
        cliente_cnpj=cliente_cnpj,
        cliente_razao_social=(cliente.get("razao_social", "") if cliente else ""),
    )

    result = {
        "ok": True,
        "uid": uid,
        "arquivo": arquivo_nome,
        "notas": stats["notas_processadas"],
        "itens": stats["itens_gerados"],
        "canceladas": stats["notas_canceladas"],
        "alertas": stats["alertas"],
        "erros": erros,
        "arquivo_path": str(out),
        "auditoria": audit["arquivo"],
        "auditoria_path": audit["path"],
        "auditoria_total": audit["total"],
        "auditoria_pendentes": audit["pendentes"],
        "ajustes_recebidos": int(ajustes_recebidos),
        "ajustes_aplicados": int(adicionadas),
        "rotas_transferencia_aplicadas": int(rotas_transferencia_aplicadas),
        "ajustes_forcados_itens": int(ajustes_forcados_itens),
    }
    _recent.append(result)
    if len(_recent) > 20:
        _recent.pop(0)
    return result


# ── routes ───────────────────────────────────────────────────────────────────

@app.get("/")
def index():
    response = make_response(render_template("index.html"))
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.post("/api/auth/login")
def api_auth_login():
    data = request.get_json(force=True) or {}
    username = str(data.get("username", "")).strip()
    senha = str(data.get("password", ""))
    if not username or not senha:
        return jsonify({"ok": False, "erro": "Informe usuario e senha."}), 400

    for user in _load_users():
        if user.get("username") == username and user.get("ativo", True):
            if check_password_hash(str(user.get("senha_hash", "")), senha):
                session["user_id"] = user.get("id")
                return jsonify({
                    "ok": True,
                    "user": {
                        "id": user.get("id"),
                        "username": user.get("username"),
                        "role": user.get("role", "consulta"),
                        "permissions": sorted(_permissions_of(user)),
                    }
                })
    return jsonify({"ok": False, "erro": "Usuario ou senha invalidos."}), 401


@app.post("/api/auth/logout")
def api_auth_logout():
    session.clear()
    return jsonify({"ok": True})


@app.get("/api/auth/me")
def api_auth_me():
    user = _current_user()
    if not user:
        return jsonify({"ok": False, "erro": "Nao autenticado."}), 401
    return jsonify({
        "ok": True,
        "user": {
            "id": user.get("id"),
            "username": user.get("username"),
            "role": user.get("role", "consulta"),
            "permissions": sorted(_permissions_of(user)),
        }
    })


@app.get("/api/usuarios")
@require_permission("usuarios.manage")
def api_users_list():
    users = []
    for u in _load_users():
        users.append({
            "id": u.get("id"),
            "username": u.get("username"),
            "role": u.get("role", "consulta"),
            "ativo": bool(u.get("ativo", True)),
            "permissions": _normalize_permissions(u.get("permissions", [])),
            "effective_permissions": sorted(_permissions_of(u)),
        })
    return jsonify({
        "ok": True,
        "usuarios": users,
        "roles": [
            {"key": key, "label": ROLE_LABELS.get(key, key.title())}
            for key in ROLE_PERMISSIONS.keys()
        ],
        "role_permissions": ROLE_PERMISSIONS,
        "permission_catalog": PERMISSION_CATALOG,
    })


@app.post("/api/usuarios")
@require_permission("usuarios.manage")
def api_users_create():
    data = request.get_json(force=True) or {}
    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))
    role = str(data.get("role", "consulta")).strip().lower() or "consulta"
    permissions = _normalize_permissions(data.get("permissions", []))
    if not username or not password:
        return jsonify({"ok": False, "erro": "Informe username e password."}), 400
    if role not in ROLE_PERMISSIONS:
        return jsonify({"ok": False, "erro": "Role invalida."}), 400

    users = _load_users()
    if any(u.get("username") == username for u in users):
        return jsonify({"ok": False, "erro": "Usuario ja existe."}), 409

    novo = {
        "id": str(uuid.uuid4()),
        "username": username,
        "senha_hash": generate_password_hash(password),
        "role": role,
        "permissions": permissions,
        "ativo": bool(data.get("ativo", True)),
    }
    users.append(novo)
    _save_users(users)
    return jsonify({"ok": True, "id": novo["id"]}), 201


@app.put("/api/usuarios/<user_id>")
@require_permission("usuarios.manage")
def api_users_update(user_id: str):
    data = request.get_json(force=True) or {}
    users = _load_users()
    auth_user = _current_user()
    idx = next((i for i, u in enumerate(users) if u.get("id") == user_id), None)
    if idx is None:
        return jsonify({"ok": False, "erro": "Usuario nao encontrado."}), 404

    is_self = bool(auth_user and auth_user.get("id") == user_id)

    username = data.get("username")
    if username is not None:
        username = str(username).strip()
        if not username:
            return jsonify({"ok": False, "erro": "Username invalido."}), 400
        if any(u.get("username") == username and u.get("id") != user_id for u in users):
            return jsonify({"ok": False, "erro": "Usuario ja existe."}), 409
        users[idx]["username"] = username

    role = data.get("role")
    if role is not None:
        role = str(role).strip().lower()
        if role not in ROLE_PERMISSIONS:
            return jsonify({"ok": False, "erro": "Role invalida."}), 400
        if is_self and role != users[idx].get("role", "consulta"):
            return jsonify({"ok": False, "erro": "Nao e permitido alterar o proprio perfil de acesso."}), 400
        users[idx]["role"] = role

    if "permissions" in data:
        if is_self:
            return jsonify({"ok": False, "erro": "Nao e permitido alterar as proprias permissoes."}), 400
        users[idx]["permissions"] = _normalize_permissions(data.get("permissions"))
    if "ativo" in data:
        if is_self and not bool(data.get("ativo")):
            return jsonify({"ok": False, "erro": "Nao e permitido desativar o usuario logado."}), 400
        users[idx]["ativo"] = bool(data.get("ativo"))
    if data.get("password"):
        users[idx]["senha_hash"] = generate_password_hash(str(data.get("password")))

    _save_users(users)
    return jsonify({"ok": True})


@app.delete("/api/usuarios/<user_id>")
@require_permission("usuarios.manage")
def api_users_delete(user_id: str):
    users = _load_users()
    auth_user = _current_user()
    alvo = next((u for u in users if u.get("id") == user_id), None)
    if alvo is None:
        return jsonify({"ok": False, "erro": "Usuario nao encontrado."}), 404
    if auth_user and auth_user.get("id") == user_id:
        return jsonify({"ok": False, "erro": "Nao e permitido remover o usuario logado."}), 400

    users = [u for u in users if u.get("id") != user_id]
    _save_users(users)
    return jsonify({"ok": True})


@app.get("/api/stats")
@require_permission("dashboard.view")
def api_stats():
    r = _load_rules()

    def _count_active_rules(key: str) -> int:
        regras = r.get(key, [])
        if not isinstance(regras, list):
            return 0
        return sum(1 for regra in regras if regra.get("_ativo", True) and not regra.get("_exemplo"))

    forn = sum(
        _count_active_rules(k)
        for k in ("regras_por_fornecedor", "regras_por_fornecedor_cfop", "regras_por_fornecedor_ncm")
    )
    return jsonify({
        "cfop":   _count_active_rules("regras_por_cfop"),
        "forn":   forn,
        "esp":    _count_active_rules("regras_especificas"),
        "padrao": r.get("acumulador_padrao", 0),
    })


@app.get("/api/recent")
@require_permission("dashboard.view")
def api_recent():
    return jsonify(_recent[-10:][::-1])


@app.get("/api/regras")
@require_permission("regras.read")
def api_regras_get():
    return jsonify(_load_rules())


@app.post("/api/regras")
@require_permission("regras.write")
def api_regras_post():
    data = request.get_json(force=True)
    try:
        _save_rules(data)
        return jsonify({"ok": True, "message": "Regras salvas com sucesso!"})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500


@app.post("/api/testar")
@require_permission("processar.execute")
def api_testar():
    """Simula qual acumulador seria atribuído a um CNPJ/CFOP/NCM."""
    data = request.get_json(force=True)
    cnpj = _only_digits(data.get("cnpj", ""))
    cfop = str(data.get("cfop", "")).strip()
    cfop_entrada = str(data.get("cfop_entrada", "")).strip()
    ncm  = str(data.get("ncm", "")).strip()

    dummy_nf = NotaFiscal(
        cnpj_emit=cnpj, razao_social_emit="SIMULAÇÃO", uf_emit="SP",
        municipio_emit="", endereco_emit="", n_nf="0", serie="1",
        data_emissao=datetime.now(), situacao=0, chave_acesso="", itens=[],
    )
    dummy_item = ItemNFe(
        n_item=1, c_prod="", x_prod="", ncm=ncm, cfop=cfop,
        u_com="UN", q_com=1, v_un_com=0, v_prod=0, v_desc=0,
        cst_icms="", v_bc_icms=0, p_icms=0, v_icms=0,
        v_outras_icms=0, v_isentas_icms=0,
        cst_ipi="", v_bc_ipi=0, p_ipi=0, v_ipi=0,
        v_outras_ipi=0, v_isentas_ipi=0,
        cst_pis_cofins="", v_bc_pis_cofins=0,
        p_pis=0, v_pis=0, p_cofins=0, v_cofins=0,
    )

    engine = RulesEngine(str(RULES_PATH))
    acc, motivo = engine.explain_accumulator(dummy_nf, dummy_item)
    return jsonify({"acumulador": acc, "motivo": motivo})


@app.post("/api/processar")
@require_permission("processar.execute")
def api_processar():
    data = request.get_json(force=True)
    pasta = (data.get("pasta_xml") or "").strip()
    encoding = data.get("encoding", "cp1252")
    cliente_cnpj = _only_digits(data.get("cliente_cnpj", ""))
    auto_ai_rules = bool(data.get("auto_ai_rules", False))

    try:
        _require_processing_client(cliente_cnpj)
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400

    return jsonify({
        "ok": False,
        "message": "A geração direta foi desativada. Gere a prévia e confirme a revisão antes do TXT.",
    }), 409

    if not pasta:
        return jsonify({"ok": False, "message": "Informe o caminho da pasta."}), 400
    if not os.path.isdir(pasta):
        return jsonify({"ok": False, "message": f"Pasta não encontrada: {pasta}"}), 400

    xml_files = sorted(set(
        list(Path(pasta).rglob("*.xml")) + list(Path(pasta).rglob("*.XML"))
    ))
    if not xml_files:
        return jsonify({"ok": False, "message": "Nenhum XML encontrado na pasta."}), 400

    try:
        result = _run_processing(
            xml_files,
            encoding,
            cliente_cnpj=cliente_cnpj,
            auto_ai_rules=auto_ai_rules,
            source_dir=pasta,
        )
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "message": f"Erro interno: {exc}"}), 500

    _recent.append(result)
    if len(_recent) > 20:
        _recent.pop(0)
    return jsonify(result)


@app.post("/api/processar/previa")
@require_permission("processar.execute")
def api_processar_previa():
    data = request.get_json(force=True) or {}
    pasta = (data.get("pasta_xml") or "").strip()
    encoding = data.get("encoding", "cp1252")
    cliente_cnpj = _only_digits(data.get("cliente_cnpj", ""))

    try:
        _require_processing_client(cliente_cnpj)
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400

    if not pasta:
        return jsonify({"ok": False, "message": "Informe o caminho da pasta."}), 400
    if not os.path.isdir(pasta):
        return jsonify({"ok": False, "message": f"Pasta não encontrada: {pasta}"}), 400

    xml_files = sorted(set(
        list(Path(pasta).rglob("*.xml")) + list(Path(pasta).rglob("*.XML"))
    ))
    if not xml_files:
        return jsonify({"ok": False, "message": "Nenhum XML encontrado na pasta."}), 400

    try:
        result = _build_processing_preview(
            xml_files,
            encoding,
            cliente_cnpj=cliente_cnpj,
            source_dir=pasta,
        )
        result["source_kind"] = "pasta"
        result["source_ref"] = pasta
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "message": f"Erro interno: {exc}"}), 500

    return jsonify(result)


def _lote_preview_result_file(token: str) -> Path:
    safe = _sanitize_preview_token(token)
    return LOTE_PREVIEW_DIR / f"result_{safe}.json"


def _store_lote_preview_result(payload: dict) -> str:
    token = uuid.uuid4().hex[:12]
    _lote_preview_result_file(token).write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    return token


def _load_lote_preview_result(token: str) -> dict | None:
    safe = _sanitize_preview_token(token)
    if not safe:
        return None
    f = _lote_preview_result_file(safe)
    if not f.exists():
        return None
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _run_lote_preview_job(
    job_id: str,
    mes_ano: str,
    encoding: str,
    clientes_cnpj: list[str],
) -> None:
    """Executa a prévia do lote em segundo plano, reportando progresso."""

    def _patch(info: dict) -> None:
        patch = dict(info)
        patch["updated_at"] = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"
        _lote_job_set(job_id, patch)

    try:
        _patch({"status": "running", "etapa": "varrendo_pastas", "percentual": 1})
        result = _build_processing_preview_lote(
            mes_ano=mes_ano,
            encoding=encoding,
            clientes_cnpj=clientes_cnpj,
            progress_cb=_patch,
        )
        result_token = _store_lote_preview_result(result)
        _patch({
            "status": "done",
            "ok": True,
            "percentual": 100,
            "etapa": "concluido",
            "result_token": result_token,
            "message": "",
        })
    except ValueError as exc:
        _lote_log(f"erro_previa mes={mes_ano} erro={exc}", "warning")
        _patch({"status": "done", "ok": False, "etapa": "erro", "erro": str(exc), "message": str(exc)})
    except Exception as exc:
        _lote_log(f"erro_interno_previa mes={mes_ano} erro={exc}", "error")
        _patch({
            "status": "done",
            "ok": False,
            "etapa": "erro",
            "erro": str(exc),
            "message": f"Erro interno: {exc}",
        })
    finally:
        _lote_job_set(job_id, {
            "finished_at": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
        })


@app.post("/api/processar/lote/previa/iniciar")
@require_permission("processar.execute")
def api_processar_lote_previa_iniciar():
    """Inicia a prévia do lote em segundo plano (evita timeout do gunicorn)."""
    data = request.get_json(force=True) or {}
    mes_ano = str(data.get("mes_ano", "")).strip()
    encoding = str(data.get("encoding", "cp1252"))
    clientes_cnpj = data.get("clientes_cnpj") or []
    if not isinstance(clientes_cnpj, list):
        clientes_cnpj = []

    job_id = uuid.uuid4().hex
    job = {
        "id": job_id,
        "status": "running",
        "ok": False,
        "erro": "",
        "message": "",
        "etapa": "iniciando",
        "percentual": 0,
        "result_token": "",
        "started_at": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
        "finished_at": "",
        "updated_at": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
    }
    with _lote_jobs_lock:
        _lote_jobs[job_id] = job
        _lote_job_write(job_id, job)

    threading.Thread(
        target=_run_lote_preview_job,
        args=(job_id, mes_ano, encoding, [_only_digits(c) for c in clientes_cnpj]),
        daemon=True,
    ).start()

    return jsonify({"ok": True, "job_id": job_id})


@app.get("/api/processar/lote/previa/status/<job_id>")
@require_permission("processar.execute")
def api_processar_lote_previa_status(job_id: str):
    job = _lote_job_get(job_id)
    if not job:
        return jsonify({"ok": False, "message": "Prévia não encontrada."}), 404

    result = None
    if job.get("status") == "done" and job.get("ok") and job.get("result_token"):
        result = _load_lote_preview_result(str(job.get("result_token")))

    return jsonify({"ok": True, "job": job, "result": result})


@app.post("/api/processar/lote/previa")
@require_permission("processar.execute")
def api_processar_lote_previa():
    data = request.get_json(force=True) or {}
    mes_ano = str(data.get("mes_ano", "")).strip()
    encoding = str(data.get("encoding", "cp1252"))
    clientes_cnpj = data.get("clientes_cnpj") or []
    if not isinstance(clientes_cnpj, list):
        clientes_cnpj = []

    try:
        result = _build_processing_preview_lote(
            mes_ano=mes_ano,
            encoding=encoding,
            clientes_cnpj=[_only_digits(c) for c in clientes_cnpj],
        )
    except ValueError as exc:
        _lote_log(f"erro_previa mes={mes_ano} erro={exc}", "warning")
        return jsonify({"ok": False, "message": str(exc)}), 400
    except Exception as exc:
        _lote_log(f"erro_interno_previa mes={mes_ano} erro={exc}", "error")
        return jsonify({"ok": False, "message": f"Erro interno: {exc}"}), 500

    return jsonify(result)


@app.post("/api/processar/upload/previa")
@require_permission("processar.execute")
def api_processar_upload_previa():
    encoding = request.form.get("encoding", "cp1252")
    cliente_cnpj = _only_digits(request.form.get("cliente_cnpj", ""))
    files = request.files.getlist("xmls")

    try:
        _require_processing_client(cliente_cnpj)
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400

    if not files or all(not f.filename for f in files):
        return jsonify({"ok": False, "message": "Nenhum arquivo enviado."}), 400

    token, upload_dir, xml_files = _store_uploaded_xml_files(files)
    if not xml_files:
        shutil.rmtree(str(upload_dir), ignore_errors=True)
        return jsonify({"ok": False, "message": "Nenhum XML nos arquivos enviados."}), 400

    try:
        result = _build_processing_preview(
            xml_files,
            encoding,
            cliente_cnpj=cliente_cnpj,
            source_dir=str(upload_dir),
        )
        result["source_kind"] = "upload"
        result["source_ref"] = token
    except ValueError as exc:
        shutil.rmtree(str(upload_dir), ignore_errors=True)
        return jsonify({"ok": False, "message": str(exc)}), 400
    except Exception as exc:
        shutil.rmtree(str(upload_dir), ignore_errors=True)
        return jsonify({"ok": False, "message": f"Erro interno: {exc}"}), 500

    return jsonify(result)


@app.post("/api/processar/sugerir-ajuste")
@require_permission("processar.execute")
def api_processar_sugerir_ajuste():
    data = request.get_json(force=True) or {}
    cliente_cnpj = _only_digits(data.get("cliente_cnpj", ""))
    cnpj = _only_digits(data.get("cnpj", ""))
    razao_social = str(data.get("razao_social", "")).strip()
    cfop = str(data.get("cfop", "")).strip()
    cfop_entrada = str(data.get("cfop_entrada", "")).strip() or cfop_para_entrada(cfop, None)
    ncm = str(data.get("ncm", "")).strip()
    codigo_item = str(data.get("codigo_item", "")).strip()
    produto = str(data.get("produto", "")).strip()

    if not cfop:
        return jsonify({"ok": False, "message": "Informe o CFOP da linha para sugerir o acumulador."}), 400

    try:
        regras = _load_rules()
        perfil = ""
        cliente = next((c for c in _load_clients() if _only_digits(c.get("cnpj", "")) == cliente_cnpj), None)
        if cliente:
            perfil = _infer_profile_from_cnaes(cliente).get("perfil", "")
        result = _sugerir_ajuste_revisao(
            cliente_cnpj, cnpj, razao_social, cfop, ncm, codigo_item, produto,
            cfop_entrada=cfop_entrada,
            regras=regras,
            clientes=[cliente] if cliente else [],
        )
        candidato = int(result.get("acumulador_sugerido") or 0)
        if candidato:
            natureza = classificar_natureza(cfop_entrada)
            if natureza == _NATUREZA_TRANSFERENCIA:
                compat = _validar_compatibilidade(
                    cfop_entrada,
                    candidato,
                    natureza=natureza,
                )
                sugestao_valida = (
                    acumuladores_catalog.tipo_de(candidato) == "transferencia"
                    and compat.ok
                )
                motivo_rejeicao = (
                    compat.mensagem
                    if acumuladores_catalog.tipo_de(candidato) == "transferencia"
                    else "Transferência exige um acumulador do tipo transferência."
                )
            else:
                nf = SimpleNamespace(
                    cnpj_emit=cnpj, cnpj_dest=cliente_cnpj, razao_social_emit=razao_social,
                    data_emissao=None, n_nf="", serie="", situacao=0,
                )
                item = SimpleNamespace(
                    cfop=cfop, ncm=ncm, c_prod=codigo_item, x_prod=produto, n_item=1,
                )
                engine = RulesEngine(str(RULES_PATH))
                engine.set_context(cliente_cnpj=cliente_cnpj, perfil_atividade=perfil)
                avaliado = _avaliar_item_fiscal(
                    nf, item, engine, cliente_cnpj,
                    acumulador_sugerido=candidato,
                    motivo_sugerido=str(result.get("motivo_sugerido", "")),
                )
                sugestao_valida = avaliado.status == "ok"
                motivo_rejeicao = avaliado.mensagem or avaliado.motivo
            if not sugestao_valida:
                result["acumulador_sugerido"] = 0
                result["motivo_sugerido"] = f"Sugestão descartada: {motivo_rejeicao}"
                result["aviso"] = result.get("aviso", "")
    except Exception as exc:
        return jsonify({"ok": False, "message": f"Erro interno: {exc}"}), 500

    result["cfop_entrada_sugerido"] = cfop_para_entrada(
        cfop,
        result.get("acumulador_sugerido"),
    )
    return jsonify({"ok": True, **result})


@app.post("/api/processar/revisar")
@require_permission("processar.execute")
def api_processar_revisar():
    data = request.get_json(force=True) or {}
    usuario = str((_current_user() or {}).get("username", "")).strip()
    source_kind = str(data.get("source_kind", "pasta")).strip().lower() or "pasta"
    source_ref = str(data.get("source_ref", "")).strip()
    pasta = (data.get("pasta_xml") or source_ref or "").strip()
    encoding = data.get("encoding", "cp1252")
    cliente_cnpj = _only_digits(data.get("cliente_cnpj", ""))
    ajustes = data.get("ajustes") or []
    upload_dir = None

    if not bool(data.get("revisao_confirmada", False)):
        return jsonify({
            "ok": False,
            "message": "Confirme explicitamente a revisão antes de gerar o TXT.",
        }), 400

    if source_kind == "lote":
        token = _sanitize_preview_token(source_ref)
        if not token:
            return jsonify({"ok": False, "message": "Referência de lote inválida."}), 400
        try:
            result = _finalize_processing_lote_from_preview(
                token=token,
                encoding=encoding,
                ajustes=ajustes,
                usuario=usuario,
            )
            return jsonify(result)
        except ValueError as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400
        except Exception as exc:
            return jsonify({"ok": False, "message": f"Erro interno: {exc}"}), 500
        finally:
            _discard_lote_preview(token)

    try:
        _require_processing_client(cliente_cnpj)
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400

    if source_kind == "upload":
        token = "".join(c for c in source_ref if c.isalnum())[:10]
        if not token:
            return jsonify({"ok": False, "message": "Referência de upload inválida."}), 400
        upload_dir = TMP_DIR / f"up_preview_{token}"
        if not upload_dir.exists() or not upload_dir.is_dir():
            return jsonify({"ok": False, "message": "Upload não encontrado. Refaça a prévia."}), 400
        xml_files = sorted(set(list(upload_dir.rglob("*.xml")) + list(upload_dir.rglob("*.XML"))))
        if not xml_files:
            return jsonify({"ok": False, "message": "Nenhum XML encontrado no upload da prévia."}), 400
        source_dir = ""
    else:
        if not pasta:
            return jsonify({"ok": False, "message": "Informe o caminho da pasta."}), 400
        if not os.path.isdir(pasta):
            return jsonify({"ok": False, "message": f"Pasta não encontrada: {pasta}"}), 400
        xml_files = sorted(set(list(Path(pasta).rglob("*.xml")) + list(Path(pasta).rglob("*.XML"))))
        if not xml_files:
            return jsonify({"ok": False, "message": "Nenhum XML encontrado na pasta."}), 400
        source_dir = pasta

    try:
        result = _finalize_processing_from_files(
            xml_files,
            encoding,
            cliente_cnpj=cliente_cnpj,
            source_dir=source_dir,
            ajustes=ajustes,
            usuario=usuario,
        )
        return jsonify(result)
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "message": f"Erro interno: {exc}"}), 500
    finally:
        if upload_dir is not None:
            shutil.rmtree(str(upload_dir), ignore_errors=True)


# ── Revisão ampliada: export/import em Excel ────────────────────────────────

# Colunas da planilha exportada: (campo da linha de revisão, título da coluna).
_REVISAO_EXPORT_COLUNAS: tuple[tuple[str, str], ...] = (
    ("chave_linha", "Chave"),
    ("process_cliente_cnpj", "Cliente Proc. CNPJ"),
    ("process_cliente_razao", "Cliente Proc. Razão Social"),
    ("cliente_cnpj", "Fornecedor CNPJ"),
    ("razao_social", "Fornecedor"),
    ("data", "Emissão"),
    ("n_nf", "NF"),
    ("serie", "Série"),
    ("item_indice", "Item"),
    ("codigo_item", "Código"),
    ("produto", "Produto"),
    ("cfop_xml", "CFOP XML"),
    ("cfop_entrada", "CFOP Entrada"),
    ("ncm", "NCM"),
    ("natureza_fiscal", "Natureza Fiscal"),
    ("status_validacao", "Status"),
    ("acumulador_atual", "Acumulador Atual"),
    ("acumulador_novo", "Acumulador Novo"),
    ("acumulador_sugerido", "Sugestão IA"),
    ("motivo_atual", "Motivo Atual"),
    ("motivo_ajuste", "Motivo do Ajuste"),
    ("motivo_pendencia", "Pendência"),
)

# Colunas que o usuário deve editar na planilha (destacadas na exportação).
_REVISAO_COLUNAS_EDITAVEIS = {"Acumulador Novo", "Motivo do Ajuste"}


def _revisao_celula_texto(valor) -> str:
    """Texto da célula sem espaços sobrando (e sem 1151.0 quando for inteiro)."""
    if valor is None:
        return ""
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    return str(valor).strip()


def _revisao_para_inteiro(valor):
    """Converte célula em inteiro; retorna None quando não for inteiro limpo."""
    if valor is None or isinstance(valor, bool):
        return None
    if isinstance(valor, int):
        return valor
    if isinstance(valor, float):
        return int(valor) if valor.is_integer() else None
    texto = str(valor).strip()
    if not texto:
        return None
    if re.fullmatch(r"[+-]?\d+", texto):
        return int(texto)
    return None


def _revisao_header_normalizado(titulo) -> str:
    base = unicodedata.normalize("NFD", str(titulo or ""))
    base = "".join(ch for ch in base if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", base).strip().lower()


def _revisao_rows_to_xlsx(rows: list[dict]) -> bytes:
    """Gera a planilha da Revisão ampliada (colunas de identificação + edição)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Revisão ampliada"

    cabecalho = [titulo for _, titulo in _REVISAO_EXPORT_COLUNAS]
    ws.append(cabecalho)

    fill_cabecalho = PatternFill("solid", fgColor="D9E1F2")
    fill_edicao = PatternFill("solid", fgColor="FFF2CC")
    for col, titulo in enumerate(cabecalho, start=1):
        cell = ws.cell(row=1, column=col)
        cell.font = Font(bold=True)
        cell.fill = fill_edicao if titulo in _REVISAO_COLUNAS_EDITAVEIS else fill_cabecalho
        cell.alignment = Alignment(vertical="center", wrap_text=True)

    for row in rows:
        linha = []
        for campo, titulo in _REVISAO_EXPORT_COLUNAS:
            valor = row.get(campo, "")
            if titulo == "Chave":
                # Recalculada no servidor: idêntica à usada na importação.
                valor = _review_row_key(row)
            if isinstance(valor, (dict, list)):
                valor = json.dumps(valor, ensure_ascii=False)
            elif isinstance(valor, bool):
                valor = "Sim" if valor else "Não"
            elif isinstance(valor, float) and valor.is_integer():
                valor = int(valor)
            valor = "" if valor is None else str(valor)
            if valor.startswith("="):
                # Impede que a planilha interprete o texto como fórmula.
                valor = "'" + valor
            linha.append(valor)
        ws.append(linha)

    ws.freeze_panes = "A2"
    if cabecalho:
        ws.auto_filter.ref = ws.dimensions

    larguras = {
        "Chave": 34,
        "Cliente Proc. Razão Social": 30,
        "Fornecedor": 30,
        "Produto": 42,
        "Motivo Atual": 46,
        "Motivo do Ajuste": 46,
        "Pendência": 46,
        "Natureza Fiscal": 20,
        "Status": 12,
        "Emissão": 12,
    }
    for col, titulo in enumerate(cabecalho, start=1):
        ws.column_dimensions[get_column_letter(col)].width = larguras.get(titulo, 16)

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _revisao_rows_from_xlsx(arquivo) -> tuple[list[dict], list[dict]]:
    """
    Lê a planilha corrigida e devolve (linhas_válidas, erros_por_linha).

    Linhas válidas trazem `chave_linha`, `acumulador_novo`, `motivo_ajuste` e
    `alterada`, prontas para serem aplicadas na prévia pelo frontend. Toda
    recusa é reportada com o número da linha na planilha, para correção pontual
    sem perder o restante do arquivo.
    """
    from openpyxl import load_workbook

    wb = load_workbook(arquivo, data_only=True, read_only=True)
    try:
        if not wb.worksheets:
            raise ValueError("A planilha está vazia.")
        ws = wb.worksheets[0]

        iterador = ws.iter_rows(values_only=True)
        cabecalho = None
        for linha in iterador:
            if any(valor is not None and str(valor).strip() for valor in linha):
                cabecalho = linha
                break
        if not cabecalho:
            raise ValueError("A planilha não contém cabeçalho.")

        colunas: dict[str, int] = {}
        for idx, titulo in enumerate(cabecalho):
            normalizado = _revisao_header_normalizado(titulo)
            if normalizado and normalizado not in colunas:
                colunas[normalizado] = idx

        def _coluna(*aliases) -> int | None:
            for alias in aliases:
                if alias in colunas:
                    return colunas[alias]
            return None

        idx_chave = _coluna("chave", "chave linha")
        idx_novo = _coluna("acumulador novo")
        idx_atual = _coluna("acumulador atual")
        idx_motivo = _coluna("motivo do ajuste", "motivo ajuste", "motivo")
        idx_proc = _coluna("cliente proc. cnpj")
        idx_forn = _coluna("fornecedor cnpj")
        idx_nf = _coluna("nf")
        idx_serie = _coluna("serie")
        idx_item = _coluna("item")

        if idx_novo is None:
            raise ValueError(
                'A planilha não tem a coluna "Acumulador Novo". '
                "Exporte a revisão pelo sistema e edite apenas "
                '"Acumulador Novo" e "Motivo do Ajuste".'
            )
        if idx_chave is None and None in (idx_proc, idx_forn, idx_nf, idx_serie, idx_item):
            raise ValueError(
                'A planilha não tem a coluna "Chave" (nem as colunas de identificação: '
                "Cliente Proc. CNPJ, Fornecedor CNPJ, NF, Série e Item)."
            )

        linhas: list[dict] = []
        erros: list[dict] = []
        chaves_vistas: set[str] = set()

        for numero, linha in enumerate(iterador, start=2):
            if not any(valor is not None and str(valor).strip() for valor in linha):
                continue

            def _valor(idx: int | None):
                if idx is None or idx >= len(linha):
                    return None
                return linha[idx]

            chave = _revisao_celula_texto(_valor(idx_chave)) if idx_chave is not None else ""
            if not chave:
                chave = _review_row_key({
                    "process_cliente_cnpj": _revisao_celula_texto(_valor(idx_proc)),
                    "cliente_cnpj": _revisao_celula_texto(_valor(idx_forn)),
                    "n_nf": _revisao_celula_texto(_valor(idx_nf)),
                    "serie": _revisao_celula_texto(_valor(idx_serie)),
                    "item_indice": _revisao_celula_texto(_valor(idx_item)),
                })

            if not chave.strip("|"):
                erros.append({"linha": numero, "erro": "Linha sem identificação: a coluna Chave está vazia."})
                continue
            if chave in chaves_vistas:
                erros.append({"linha": numero, "erro": f"Chave duplicada ({chave}); a linha foi ignorada."})
                continue
            chaves_vistas.add(chave)

            acumulador_novo = _revisao_para_inteiro(_valor(idx_novo))
            if acumulador_novo is None or acumulador_novo <= 0:
                bruto = _revisao_celula_texto(_valor(idx_novo)) or "vazio"
                erros.append({
                    "linha": numero,
                    "erro": f"Acumulador Novo inválido ({bruto}): informe um número inteiro maior que zero.",
                })
                continue

            ok_cat, _codigo_cat, msg_cat = acumuladores_catalog.validar_acumulador(acumulador_novo)
            if not ok_cat:
                erros.append({"linha": numero, "erro": msg_cat})
                continue

            atual_bruto = _valor(idx_atual)
            acumulador_atual = None if atual_bruto is None else _revisao_para_inteiro(atual_bruto)
            alterada = acumulador_atual is not None and acumulador_novo != acumulador_atual

            motivo = _revisao_celula_texto(_valor(idx_motivo)) if idx_motivo is not None else ""
            if alterada and not motivo:
                if idx_motivo is None:
                    erro_motivo = 'A coluna "Motivo do Ajuste" não foi encontrada na planilha.'
                else:
                    erro_motivo = "Linha alterada sem motivo: preencha a coluna “Motivo do Ajuste”."
                erros.append({"linha": numero, "erro": erro_motivo})
                continue

            linhas.append({
                "chave_linha": chave,
                "acumulador_atual": acumulador_atual,
                "acumulador_novo": acumulador_novo,
                "motivo_ajuste": motivo,
                "alterada": alterada,
            })

        return linhas, erros
    finally:
        wb.close()


@app.post("/api/revisao/exportar")
@require_permission("processar.execute")
def api_revisao_exportar():
    """Exporta as linhas da Revisão ampliada para Excel (.xlsx)."""
    data = request.get_json(force=True, silent=True) or {}
    rows = data.get("rows")
    if not isinstance(rows, list) or not rows:
        return jsonify({"ok": False, "message": "Nenhuma linha de revisão para exportar."}), 400

    linhas = [row for row in rows if isinstance(row, dict)]
    if not linhas:
        return jsonify({"ok": False, "message": "Nenhuma linha válida para exportar."}), 400

    try:
        payload = _revisao_rows_to_xlsx(linhas)
    except Exception as exc:
        return jsonify({"ok": False, "message": f"Erro ao gerar a planilha: {exc}"}), 500

    return send_file(
        io.BytesIO(payload),
        as_attachment=True,
        download_name=f"revisao_ampliada_{time.strftime('%Y%m%d_%H%M%S')}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.post("/api/revisao/importar")
@require_permission("processar.execute")
def api_revisao_importar():
    """Importa a Revisão ampliada corrigida em Excel (.xlsx)."""
    arquivo = request.files.get("planilha")
    if arquivo is None or not arquivo.filename:
        return jsonify({"ok": False, "message": "Envie a planilha .xlsx corrigida."}), 400
    if not str(arquivo.filename).lower().endswith(".xlsx"):
        return jsonify({"ok": False, "message": "Formato inválido: use o arquivo .xlsx exportado pelo sistema."}), 400

    try:
        linhas, erros = _revisao_rows_from_xlsx(arquivo.stream)
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc), "linhas": [], "erros": []}), 400
    except Exception as exc:
        return jsonify({"ok": False, "message": f"Erro ao ler a planilha: {exc}", "linhas": [], "erros": []}), 400

    if not linhas:
        return jsonify({
            "ok": False,
            "message": "Nenhuma linha válida para aplicar na prévia.",
            "linhas": [],
            "erros": erros,
        }), 400

    return jsonify({
        "ok": True,
        "message": "",
        "linhas": linhas,
        "erros": erros,
        "aplicadas": len(linhas),
    })


@app.post("/api/processar/upload")
@require_permission("processar.execute")
def api_processar_upload():
    encoding = request.form.get("encoding", "cp1252")
    cliente_cnpj = _only_digits(request.form.get("cliente_cnpj", ""))
    auto_ai_rules = str(request.form.get("auto_ai_rules", "false")).strip().lower() not in {"0", "false", "no", "off"}
    files = request.files.getlist("xmls")

    try:
        _require_processing_client(cliente_cnpj)
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400

    return jsonify({
        "ok": False,
        "message": "A geração direta foi desativada. Envie os XMLs para a prévia e confirme a revisão.",
    }), 409

    if not files or all(not f.filename for f in files):
        return jsonify({"ok": False, "message": "Nenhum arquivo enviado."}), 400

    upload_dir = TMP_DIR / f"up_{uuid.uuid4().hex[:8]}"
    upload_dir.mkdir()

    try:
        for f in files:
            if f.filename and f.filename.lower().endswith(".xml"):
                f.save(str(upload_dir / Path(f.filename).name))

        xml_files = list(upload_dir.glob("*.xml")) + list(upload_dir.glob("*.XML"))
        if not xml_files:
            return jsonify({"ok": False, "message": "Nenhum XML nos arquivos enviados."}), 400

        try:
            result = _run_processing(
                xml_files,
                encoding,
                cliente_cnpj=cliente_cnpj,
                auto_ai_rules=auto_ai_rules,
                source_dir=upload_dir,
            )
        except ValueError as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400

        _recent.append(result)
        if len(_recent) > 20:
            _recent.pop(0)
        return jsonify(result)
    finally:
        shutil.rmtree(str(upload_dir), ignore_errors=True)


@app.get("/api/download/<uid>")
@require_permission("processar.execute")
def api_download(uid):
    uid = "".join(c for c in uid if c.isalnum())[:10]
    filepath = _find_output_file_by_uid(uid)
    if filepath is None or not filepath.exists():
        return "Arquivo não encontrado ou expirado. Gere o TXT novamente.", 404
    return send_file(
        str(filepath),
        as_attachment=True,
        download_name=filepath.name,
        mimetype="application/octet-stream",
    )


@app.get("/api/auditoria/<uid>")
@require_permission("processar.execute")
def api_auditoria_download(uid):
    uid = "".join(c for c in uid if c.isalnum())[:10]
    filepath = TMP_DIR / "auditoria" / f"auditoria_{uid}.csv"
    if not filepath.exists():
        return "Arquivo de auditoria não encontrado. Gere o TXT novamente.", 404
    return send_file(
        str(filepath),
        as_attachment=True,
        download_name=f"auditoria_{uid}.csv",
        mimetype="text/csv",
    )


# ── Ollama / IA ─────────────────────────────────────────────────────────────

def _ollama_models() -> list[str]:
    req = urllib.request.Request(f"{OLLAMA_BASE}/api/tags")
    with urllib.request.urlopen(req, timeout=5) as r:
        return [m["name"] for m in json.loads(r.read()).get("models", [])]


def _ollama_generate(prompt: str, model: str) -> str:
    payload = json.dumps({"model": model, "prompt": prompt,
                          "stream": False, "options": {"temperature": 0.1}}).encode()
    req = urllib.request.Request(
        f"{OLLAMA_BASE}/api/generate",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode())["response"]


# ── OpenRouter ─────────────────────────────────────────────────────────────

def _openrouter_available() -> bool:
    return bool(OR_TOKEN)


def _openrouter_model_for(model: str = "") -> str:
    """Usa o modelo pedido apenas se seguir o padrão OpenRouter (org/modelo)."""
    modelo = str(model or "").strip()
    return modelo if "/" in modelo else OR_MODEL


def _openrouter_generate(prompt: str, model: str = "", timeout: float | None = None, deadline: float | None = None) -> str:
    """Chama a API do OpenRouter (compatível com OpenAI).

    Modelos free sofrem rate-limit e sobrecarga do provedor (o OpenRouter
    pode devolver HTTP 200 com corpo {"error": ...}). Por isso há uma
    cadeia de tentativas: modelo preferencial e, em seguida, o de
    contingência, até duas tentativas cada.

    `timeout` limita cada requisição (a prévia do lote usa um valor curto) e
    `deadline` (time.monotonic) aborta a cadeia inteira quando o orçamento
    de tempo da prévia acaba. Modelo inexistente (HTTP 404) não é repetido.
    """
    if not OR_TOKEN:
        raise RuntimeError("OPENROUTER_API_KEY não configurada")

    timeout_s = float(timeout if timeout and timeout > 0 else OR_TIMEOUT)
    principal = str(model or "").strip()
    if "/" not in principal:
        principal = OR_MODEL
    modelos: list[str] = []
    for candidato in (principal, OR_MODEL, OR_MODEL_FB):
        if candidato and candidato not in modelos:
            modelos.append(candidato)

    ultimo_erro = "OpenRouter não retornou conteúdo na mensagem"
    primeira_tentativa = True
    for modelo_atual in modelos:
        for tentativa in range(2):
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("Tempo esgotado para consultar a IA")
            if not primeira_tentativa:
                time.sleep(1.5)
            primeira_tentativa = False

            payload = json.dumps({
                "model":       modelo_atual,
                "messages":    [{"role": "user", "content": prompt}],
                "temperature": 0.1,
            }).encode()
            req = urllib.request.Request(
                f"{OR_URL}/chat/completions",
                data=payload,
                headers={
                    "Content-Type":  "application/json",
                    "Authorization": f"Bearer {OR_TOKEN}",
                    "HTTP-Referer":  "https://automatic.saojudascontabilidade.com.br",
                    "X-Title":       "NF-e Dominio",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout_s) as r:
                    data = json.loads(r.read().decode())
            except urllib.error.HTTPError as exc:
                detalhe = exc.read().decode("utf-8", "replace")[:400]
                ultimo_erro = f"OpenRouter HTTP {exc.code}: {detalhe}"
                if exc.code in (401, 403):
                    # Chave inválida/sem permissão: não adianta insistir.
                    raise RuntimeError(ultimo_erro) from exc
                if exc.code == 404:
                    # Modelo indisponível: passa direto ao próximo slug.
                    break
                continue
            except TimeoutError:
                raise
            except Exception as exc:
                ultimo_erro = f"OpenRouter falhou: {exc}"
                if tentativa == 1:
                    break
                continue

            erro = data.get("error")
            if erro:
                codigo = erro.get("code")
                ultimo_erro = f"OpenRouter: {erro.get('message', 'erro')} (código {codigo})"
                if int(codigo or 0) in (401, 403):
                    raise RuntimeError(ultimo_erro)
                if int(codigo or 0) == 404:
                    break
                continue

            message = ((data.get("choices") or [{}])[0]).get("message") or {}
            content = str(message.get("content") or "").strip()
            if not content:
                # Modelos com raciocínio podem devolver o texto em reasoning_content.
                content = str(message.get("reasoning_content") or message.get("reasoning") or "").strip()
            if content:
                return content
            ultimo_erro = "OpenRouter não retornou conteúdo na mensagem"
            break
    raise RuntimeError(ultimo_erro)


def _ollama_model_for(model: str = "") -> str:
    """Escolhe um modelo local válido, ignorando nomes de modelos de nuvem."""
    modelo = str(model or "").strip()
    if modelo and "/" not in modelo:
        return modelo
    try:
        return (_ollama_models() or ["llama3.1:8b"])[0]
    except Exception:
        return "llama3.1:8b"


def _load_acumuladores() -> dict:
    """Carrega acumuladores.json; retorna dict vazio se ausente/ilegível.

    O arquivo tem dois formatos históricos:
    * legado: ``{"grupos": {...}}`` (descrições agrupadas por bloco);
    * atual: lista de registros ``{"CFOP", "TIPO_OPERACAO", "ACUMULADOR"}``
      exportada da planilha oficial.

    A lista é normalizada para ``{"matriz": [...]}`` de modo que os consumidores
    continuem tratando o retorno como dict.
    """
    try:
        with open(ACUM_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return {}
    if isinstance(data, dict):
        return data
    if isinstance(data, list):
        return {"matriz": data}
    return {}


def _acumuladores_descricoes() -> dict[int, str]:
    """codigo -> descrição do acumulador, usada no contexto enviado à IA.

    Combina a tabela oficial (acumuladores_oficiais.json) com o formato legado
    de acumuladores.json (``{"grupos": {...}}``). A tabela oficial prevalece.
    """
    descricoes: dict[int, str] = {}

    # 1) Formato legado de acumuladores.json, se ainda existir.
    grupos = _load_acumuladores().get("grupos", {}) or {}
    if isinstance(grupos, dict):
        for grupo in grupos.values():
            if not isinstance(grupo, dict):
                continue
            titulo = str(grupo.get("titulo", "") or "").strip()
            for entry in grupo.get("acumuladores", []) or []:
                if not isinstance(entry, dict):
                    continue
                try:
                    cod = int(entry.get("codigo"))
                except (TypeError, ValueError):
                    continue
                desc = str(entry.get("descricao", "") or "").strip()
                if desc:
                    descricoes[cod] = f"{desc}  [{titulo}]" if titulo else desc

    # 2) Tabela oficial (fonte primária de descrição).
    for cod, entry in acumuladores_catalog.carregar_catalogo().items():
        if not entry.get("ativo", True):
            continue
        desc = str(entry.get("descricao", "") or "").strip()
        contextos = entry.get("contextos") or []
        titulo = ""
        if isinstance(contextos, list) and contextos and isinstance(contextos[0], dict):
            titulo = str(contextos[0].get("titulo_grupo", "") or "").strip()
        descricoes[cod] = f"{desc}  [{titulo}]" if desc and titulo else (
            desc or f"Acumulador {cod}"
        )

    return descricoes


def _valid_accumulators_set(regras: dict | None = None) -> set[int]:
    """Retorna os códigos de acumulador válidos a partir da tabela configurada."""
    valid: set[int] = set()

    # Tabela oficial (acumuladores_oficiais.json): códigos ativos.
    for cod, entry in acumuladores_catalog.carregar_catalogo().items():
        if entry.get("ativo", True):
            valid.add(cod)

    acum_data = _load_acumuladores()

    # Matriz da planilha (lista de registros CFOP x acumulador).
    for registro in acum_data.get("matriz", []) or []:
        if not isinstance(registro, dict):
            continue
        try:
            valid.add(int(registro.get("ACUMULADOR")))
        except Exception:
            continue

    # Formato legado {"grupos": {...}}.
    grupos = acum_data.get("grupos", {}) or {}
    if isinstance(grupos, dict):
        for grupo in grupos.values():
            if not isinstance(grupo, dict):
                continue
            for entry in grupo.get("acumuladores", []) or []:
                if not isinstance(entry, dict):
                    continue
                try:
                    valid.add(int(entry.get("codigo")))
                except Exception:
                    continue

    # Compatibilidade: se a tabela estiver vazia, usa os acumuladores das regras.
    if not valid and isinstance(regras, dict):
        for bucket in (
            "regras_por_cfop",
            "regras_por_cfop_ncm",
            "regras_por_fornecedor",
            "regras_por_fornecedor_cfop",
            "regras_por_fornecedor_ncm",
            "regras_especificas",
        ):
            for rule in (regras.get(bucket, []) or []):
                try:
                    valid.add(int(rule.get("acumulador")))
                except Exception:
                    continue

    return valid


def _load_natureza_acumulador() -> dict:
    """Mapeamento opcional natureza fiscal -> acumulador (config).

    Opt-in: enquanto o arquivo estiver ausente ou com `mapa` vazio, a prévia
    mantém o comportamento estrito (item pendente). É usado para mitigar itens
    sem regra contextual, como industrialização/bonificação/remessa-retorno.
    """
    data = _read_json_cached(NATUREZA_ACUM_PATH, {})
    if not isinstance(data, dict):
        return {}
    mapa = data.get("mapa", {})
    if not isinstance(mapa, dict):
        return {}
    limpo: dict[str, int] = {}
    for natureza, codigo in mapa.items():
        try:
            limpo[str(natureza).strip()] = int(codigo)
        except (TypeError, ValueError):
            continue
    return limpo


def _sugestao_por_natureza(natureza: str, cfop: str, cfop_entrada: str = "") -> dict | None:
    """Sugestão de acumulador baseada no mapeamento natureza->acumulador.

    Retorna None quando não há mapeamento, o código é inválido/inativo ou é
    incompatível com o CFOP. Transferências são ignoradas de propósito (devem
    ser resolvidas por rotas).
    """
    nat = str(natureza or "").strip()
    if not nat or nat == _NATUREZA_TRANSFERENCIA:
        return None
    codigo = _load_natureza_acumulador().get(nat)
    if not codigo:
        return None

    ok, codigo_erro, _ = acumuladores_catalog.validar_acumulador(codigo)
    if not ok:
        return None

    cfop_ref = str(cfop_entrada or "").strip() or cfop_para_entrada(cfop, None)
    compat = _validar_compatibilidade(cfop_ref, codigo, natureza=nat)
    if not compat.ok:
        return None

    return {
        "acumulador_sugerido": codigo,
        "motivo_sugerido": f"[Natureza/{nat}] Acumulador configurado para a natureza {nat}.",
        "modo": "natureza",
    }


def _normalize_ai_accumulator(acumulador_raw: int, regras: dict, cfop_contexto: str = "") -> tuple[int, str]:
    """Normaliza sugestão da IA para aceitar apenas acumuladores válidos da tabela.

    Se a IA devolver um valor com cara de CFOP (ex.: 1102), converte para o
    acumulador associado em regras_por_cfop.
    """
    try:
        candidato = int(acumulador_raw)
    except Exception:
        candidato = 0

    valid = _valid_accumulators_set(regras)
    if candidato in valid:
        return candidato, ""

    cfop_guess = str(candidato).zfill(4) if candidato else ""
    if re.fullmatch(r"\d{4}", cfop_guess):
        for rule in (regras.get("regras_por_cfop", []) or []):
            cfops = {str(c).strip() for c in (rule.get("cfop", []) or [])}
            if cfop_guess in cfops:
                try:
                    mapped = int(rule.get("acumulador", 0))
                except Exception:
                    mapped = 0
                if mapped in valid or not valid:
                    return mapped, f"IA retornou CFOP {cfop_guess}; convertido para acumulador {mapped}."

    cfop_norm = str(cfop_contexto or "").strip()
    if cfop_norm:
        for rule in (regras.get("regras_por_cfop", []) or []):
            cfops = {str(c).strip() for c in (rule.get("cfop", []) or [])}
            if cfop_norm in cfops:
                try:
                    mapped = int(rule.get("acumulador", 0))
                except Exception:
                    mapped = 0
                if mapped in valid or not valid:
                    return mapped, f"Sugestão IA inválida para tabela; aplicado acumulador padrão do CFOP {cfop_norm}: {mapped}."

    return candidato if (candidato in valid or not valid) else 0, "Sugestão IA fora da tabela de acumuladores; aplicado fallback seguro."


def _acum_context(regras: dict) -> str:
    """Describe configured accumulators (for the LLM prompt), using the official table as primary source."""
    acums_from_table = _acumuladores_descricoes()

    # 2) Complementa com os acumuladores das regras configuradas
    for rule in regras.get("regras_por_cfop", []):
        a = rule.get("acumulador")
        desc = rule.get("descricao", "")
        if a is not None and desc and int(a) not in acums_from_table:
            acums_from_table[int(a)] = desc

    if not acums_from_table:
        return "(Nenhum acumulador configurado — use o julgamento fiscal)"

    lines = [f"  {a}: {d}" for a, d in sorted(acums_from_table.items())]
    return "\n".join(lines)


def _infer_profile_from_cnaes(cliente: dict) -> dict:
    """Inferência robusta de perfil considerando CNAE principal + secundários com peso adequado."""
    principal_cod = str(cliente.get("cnae_principal_codigo", "")).strip()
    principal_desc = _normalizar_keyword_texto(
        cliente.get("cnae_principal_descricao", "")
    ).lower()
    secundarios = cliente.get("cnaes_secundarios", []) or []

    # Keywords expandidas para cobrir maior variedade de negócios
    kws_revenda = [
        # Comércio geral
        "comercio", "varej", "atacad", "revenda", "loja", "mercadoria",
        "supermerc", "distribui", "autopec", "papelaria", "e-commerce", "ecommerce",
        # Alimentação & bebidas
        "bar", "lanchonete", "restaurante", "bebida", "alimento", "padaria",
        "confeitaria", "acougue", "peixaria", "hortifruti", "frutaria",
        # Drogaria & farmácia
        "drogaria", "farmacia", "medicamento",
        # Combustível & combustíveis
        "posto", "combustivel", "gasolina",
    ]
    kws_consumo = [
        # Serviços gerais
        "servico", "prestacao", "consultoria", "contabil", "escritorio", "advoc",
        # Tecnologia & TI
        "tecnologia", "informatica", "software", "desenvolvimento",
        # Profissionais & técnicos
        "manutenc", "engenharia", "construcao", "obr", "reparac",
        # Saúde & bem-estar
        "clinica", "hospital", "estetica", "salao", "beleza", "academica", "academia",
        # Educação
        "educacao", "ensino", "treinam", "curso",
        # Transporte & logística
        "transporte", "logistica", "armazen", "frete", "agencia",
        # Produção & manufatura
        "producao", "manufactur", "industria", "fabrica",
    ]

    # Score para CNAE principal
    score_revenda_principal = sum(1 for k in kws_revenda if k in principal_desc)
    score_consumo_principal = sum(1 for k in kws_consumo if k in principal_desc)

    # Score para CNAEs secundários (com peso amplificado)
    score_revenda_secundarios = 0
    score_consumo_secundarios = 0
    secundarios_com_match = 0
    
    for s in secundarios:
        if isinstance(s, dict):
            desc_sec = _normalizar_keyword_texto(s.get("descricao", "")).lower()
            if any(k in desc_sec for k in kws_revenda):
                score_revenda_secundarios += 3  # Peso maior para secundários revenda
                secundarios_com_match += 1
            if any(k in desc_sec for k in kws_consumo):
                score_consumo_secundarios += 2  # Peso moderado para secundários consumo

    # Scores totais
    score_revenda = score_revenda_principal + score_revenda_secundarios
    score_consumo = score_consumo_principal + score_consumo_secundarios

    # Bônus de código CNAE se disponível
    if principal_cod.startswith(("46", "47", "45")):
        score_revenda += 2
    if principal_cod.startswith(("50", "51", "52", "53", "55", "56")):  # Comércio & hospedagem
        score_revenda += 2
    if principal_cod.startswith(("62", "63", "69", "70", "71", "74", "82", "86", "85", "80", "84")):  # Serviços
        score_consumo += 2

    # Lógica de classificação final com preferência por secundários
    if secundarios_com_match > 0:
        # Se há secundários com match em revenda, favorece revenda
        if score_revenda > score_consumo:
            perfil = "revenda"
        elif score_consumo > score_revenda:
            perfil = "uso_consumo"
        else:
            # Empate: se secundários indicam revenda, favorece revenda
            perfil = "revenda" if score_revenda_secundarios > 0 else "uso_consumo"
    else:
        # Sem secundários com match: usa principal
        if score_revenda >= score_consumo + 2:
            perfil = "revenda"
        elif score_consumo >= score_revenda + 2:
            perfil = "uso_consumo"
        elif score_revenda > 0 or score_consumo > 0:
            perfil = "misto"
        else:
            perfil = "indefinido"

    # Parte dos clientes ainda não possui CNAE carregado na VPS. Nesses casos,
    # usa apenas termos empresariais fortes da razão social; nomes industriais
    # ou mistos continuam pendentes para não confundir insumo com revenda.
    if perfil == "indefinido":
        razao_norm = _normalizar_keyword_texto(cliente.get("razao_social", ""))
        termos_industria = ("INDUSTRIA", "FABRICA", "SERIGRAFIA", "CONFECCOES")
        termos_revenda = (
            "ATACADO", "VAREJO", "PAPELARIA", "MERCEARIA", "MERCADO",
            "RESTAURANTE", "LANCHONETE", "PET STORE", "AUTOPECAS", "MADEIREIRA",
        )
        termos_uso_consumo = (
            "TRANSPORTE", "CLINICA", "ODONTO", "ADVOCACIA", "CONSULTORIA",
            "ENGENHARIA", "INSTITUTO EDUCACIONAL", "ESCOLA",
        )
        if any(termo in razao_norm for termo in termos_industria):
            perfil = "misto"
        elif any(termo in razao_norm for termo in termos_revenda):
            perfil = "revenda"
        elif any(termo in razao_norm for termo in termos_uso_consumo):
            perfil = "uso_consumo"

    return {
        "perfil": perfil,
        "score_revenda": score_revenda,
        "score_uso_consumo": score_consumo,
        "cnae_principal_codigo": principal_cod,
        "cnae_principal_descricao": principal_desc,
    }


def _infer_item_usage(item: dict) -> str:
    """
    Inferência inteligente de uso do item baseado em descrição, NCM e CFOP.
    Retorna: producao, revenda, consumo, servico, indefinido
    """
    desc = str(item.get("x_prod", "")).strip().lower()
    ncm = str(item.get("ncm", "")).strip()
    cfop = str(item.get("cfop", "")).strip()

    # Keywords para classificação
    kws_materia_prima = [
        "aço", "aco", "ferro", "metal", "vidro", "plástico", "plastico", "resina",
        "aluminio", "cobre", "zinco", "latao", "bronze", "pvc", "polietileno",
        "poliester", "borracha", "tecido", "papel", "papelao", "madeira", "madeirite",
        "concreto", "cimento", "cal", "areia", "brita", "telha", "tijolos",
        "rolo", "bobina", "chapas", "lingotes", "vergalhão", "fio", "tubo",
        "cilindro", "cilindros", "nervurado", "ondulado", "corrugado",
    ]
    
    kws_componentes_producao = [
        "parafuso", "porca", "rebite", "pino", "dobradiça", "dobradi", "bucha",
        "mola", "corrente", "correia", "engrenagem", "rolamento", "bola",
        "manípulo", "maçaneta", "puxador", "suporte", "braçadeira", "fixador",
        "eixo", "haste", "vareta", "montado", "flange", "adaptador", "acoplamento",
    ]
    
    kws_bebidas_alimentos = [
        "bebida", "refrigerante", "suco", "agua", "café", "cha", "leite",
        "powerade", "gatorade", "isotonico", "bebida energetica", "alcool",
        "vinho", "cerveja", "champagne", "whisky", "vodka", "cachaça",
        "alimento", "comida", "alim", "ração", "óleos", "azeite",
    ]
    
    kws_consumo_escritorio = [
        "limpeza", "detergente", "desinfetante", "sabão", "papel",
        "caneta", "lapis", "caderno", "folha", "toner", "tinta",
        "epi", "luva", "mascara", "touca", "avental", "bota",
        "higiene", "sabonete", "desodorante", "perfume", "xampu",
        "expediente", "escritorio", "copa", "cozinha",
    ]
    
    kws_consumo_producao = [
        "combustivel", "gasolina", "diesel", "oleo", "graxa", "lubrificante",
        "soldadura", "solda", "eletrodo", "gas", "oxigenio", "acetileno",
        "tinta", "verniz", "solvente", "desengordurante", "detergente industrial",
    ]

    # CFOP com significado direto. O item carrega o CFOP do emitente (5xxx/6xxx),
    # então a comparação é feita sempre na forma de entrada equivalente (1xxx/2xxx).
    cfop_entrada = cfop_para_entrada(cfop, None)
    cfop_producao = {"1102", "2102", "1113", "2113"}  # Compra p/ produção
    cfop_revenda = {"1102", "2102", "1113", "2113"}  # (sem dif clara)
    cfop_consumo = {"1556", "2556", "1403", "2403"}  # Consumo/uso
    # Demais CFOPs de uso/consumo da tabela oficial (ver src/natureza_fiscal.py).
    cfop_consumo_prod = {"1407", "2407", "1409", "2409"}
    cfop_servico = {"1358", "2358"}  # Serviço

    # Análise de descrição
    matches_materia_prima = sum(1 for k in kws_materia_prima if k in desc)
    matches_componentes = sum(1 for k in kws_componentes_producao if k in desc)
    matches_bebidas = sum(1 for k in kws_bebidas_alimentos if k in desc)
    matches_consumo_esc = sum(1 for k in kws_consumo_escritorio if k in desc)
    matches_consumo_prod = sum(1 for k in kws_consumo_producao if k in desc)

    # Análise de NCM (faixa aproximada)
    ncm_prefix = ncm[:2] if len(ncm) >= 2 else ""
    
    # NCMs conhecidos para produção/indústria
    ncm_producao = ["72", "73", "74", "75", "76", "82"]  # Metais, máquinas
    
    # NCMs conhecidos para alimentos/bebidas
    ncm_alimentos = ["02", "04", "05", "06", "07", "08", "09", "10", "11", "12", "19", "21", "22"]

    # Decisão baseada em scores
    score_producao = matches_materia_prima + matches_componentes
    score_revenda = matches_bebidas  # Bebidas tipicamente p/ revenda
    score_consumo = matches_consumo_esc + matches_consumo_prod

    # Bônus por NCM
    if ncm_prefix in ncm_producao:
        score_producao += 2
    if ncm_prefix in ncm_alimentos:
        score_revenda += 1

    # Classificação final
    if score_producao >= score_revenda and score_producao >= score_consumo and score_producao > 0:
        return "producao"
    elif score_revenda > score_producao and score_revenda > score_consumo and score_revenda > 0:
        return "revenda"
    elif score_consumo > score_producao and score_consumo > score_revenda and score_consumo > 0:
        return "consumo"
    elif cfop_entrada in cfop_consumo:
        return "consumo"
    elif cfop_entrada in cfop_consumo_prod:
        return "consumo"
    else:
        return "indefinido"


def _perfil_hint_for_item(item: dict, perfil: str) -> str:
    cfop = str(item.get("cfop", ""))
    desc = str(item.get("x_prod", "")).lower()

    if cfop in {"1102", "2102", "1113", "2113", "1118", "2118"}:
        return "revenda"
    if cfop in {"1556", "2556", "1403", "2403"}:
        return "uso_consumo"

    kws_uso = ["limpeza", "escritorio", "consumo", "copa", "epi", "higiene", "material de expediente"]
    kws_rev = ["revenda", "mercadoria", "estoque", "produto para venda", "venda"]

    if any(k in desc for k in kws_uso):
        return "uso_consumo"
    if any(k in desc for k in kws_rev):
        return "revenda"
    return perfil or "indefinido"


def _limpar_xmls_saida(xml_dir: str, cnpj_cliente: str) -> dict:
    """
    Remove XMLs de SAÍDA (onde cliente é emitente) do diretório.
    Mantém apenas XMLs de ENTRADA (cliente = destinatário).
    
    Retorna: {"removidos": int, "mantidos": int, "erros": [str]}
    """
    from pathlib import Path
    import xml.etree.ElementTree as ET
    
    NFE_NS = "http://www.portalfiscal.inf.br/nfe"
    cnpj_digits = _only_digits(cnpj_cliente)
    result = {"removidos": 0, "mantidos": 0, "erros": []}
    
    xml_path = Path(xml_dir) / "nfe"
    if not xml_path.exists():
        return result
    
    for xml_file in xml_path.glob("*.xml"):
        try:
            tree = ET.parse(xml_file)
            root = tree.getroot()
            _t = f"{{{NFE_NS}}}"
            
            # Extrai CNPJ do emitente e destinatário
            emit = root.find(f".//{_t}emit")
            dest = root.find(f".//{_t}dest")
            
            if emit is None or dest is None:
                # XML malformado, deixa como está
                result["mantidos"] += 1
                continue
            
            cnpj_emit_el = emit.find(f"{_t}CNPJ")
            if cnpj_emit_el is None:
                cnpj_emit_el = emit.find(f"{_t}CPF")
            cnpj_emit = _only_digits(cnpj_emit_el.text) if cnpj_emit_el is not None else ""
            
            cnpj_dest_el = dest.find(f"{_t}CNPJ")
            if cnpj_dest_el is None:
                cnpj_dest_el = dest.find(f"{_t}CPF")
            cnpj_dest = _only_digits(cnpj_dest_el.text) if cnpj_dest_el is not None else ""
            
            # Valida se é entrada: cliente = destinatário E cliente ≠ emitente
            eh_entrada = (cnpj_dest == cnpj_digits) and (cnpj_emit != cnpj_digits)
            
            if not eh_entrada:
                # É saída - deleta
                xml_file.unlink()
                result["removidos"] += 1
            else:
                result["mantidos"] += 1
                
        except Exception as e:
            result["erros"].append(f"{xml_file.name}: {str(e)}")
            result["mantidos"] += 1  # Conservador: deixa em caso de erro
    
    return result


def _prompt_sugerir(
    itens: list,
    acum_ctx: str,
    prompt_usuario: str = "",
    contexto_usuario: str = "",
    clientes_ctx: str = "",
    contexto_cliente_auto: str = "",
) -> str:
    linhas = [
        f'{i}. CFOP={it.get("cfop","?")}  NCM={it.get("ncm","?")}  '
        f'Produto="{it.get("x_prod","")}"  Fornecedor="{it.get("razao_social","")}"'
        for i, it in enumerate(itens, 1)
    ]
    bloco_contexto = ""
    if contexto_usuario.strip():
        bloco_contexto += f"CONTEXTO INFORMADO PELO USUARIO:\n{contexto_usuario.strip()}\n\n"
    if clientes_ctx.strip():
        bloco_contexto += f"CLIENTES SELECIONADOS PARA TREINAMENTO:\n{clientes_ctx.strip()}\n\n"
    if contexto_cliente_auto.strip():
        bloco_contexto += f"CONTEXTO AUTOMATICO DO CLIENTE (CADASTRO + ARQUIVOS XML):\n{contexto_cliente_auto.strip()}\n\n"
    bloco_prompt = ""
    if prompt_usuario.strip():
        bloco_prompt = f"INSTRUCOES ADICIONAIS DO USUARIO:\n{prompt_usuario.strip()}\n\n"

    return (
        "Você é especialista em escrita fiscal brasileira. Determine o acumulador correto "
        "do Domínio Contábil para cada item de NF-e abaixo.\n\n"
        f"{bloco_contexto}"
        f"ACUMULADORES CONFIGURADOS:\n{acum_ctx}\n\n"
        "GUIA DE CFOPs: 1102/2102=mercadoria revenda, 1101/2101=matéria-prima, "
        "1551/2551=ativo imobilizado, 1556/2556/1403/2403=uso e consumo, "
        "1201/2201=devolução, 3xxx=importação.\n\n"
        "Use OBRIGATORIAMENTE estes sinais para decidir:"
        " perfil do cliente (CNAE), CFOP do item, NCM do item e fornecedor (CNPJ/razao social).\n"
        "Prefira regras mais específicas quando possível. Tipos permitidos para tipo_regra:"
        " fornecedor_cfop_ncm, fornecedor_cfop, fornecedor_ncm, fornecedor, cfop_ncm, cfop.\n\n"
        f"{bloco_prompt}"
        "ITENS A CLASSIFICAR:\n" + "\n".join(linhas) + "\n\n"
        "Responda SOMENTE com JSON array válido (sem texto adicional):\n"
        '[{"item":1,"acumulador":1,"motivo":"explicação",'
        '"tipo_regra":"fornecedor_cfop_ncm","cfops":["1102"],"ncms":["33049990"],"cnpj":"12345678000199"}]'
    )


def _sugestoes_heuristicas(itens: list, regras: dict, perfis_por_cnpj: dict[str, str] | None = None) -> list:
    """Rule-based fallback when Ollama is unavailable."""
    CFOP_HINT = {
        "1102": "mercadoria para revenda",  "2102": "mercadoria para revenda",
        "1113": "mercadoria para revenda",  "2113": "mercadoria para revenda",
        "1118": "mercadoria para revenda",  "2118": "mercadoria para revenda",
        "1101": "matéria-prima",            "2101": "matéria-prima",
        "1111": "matéria-prima",            "2111": "matéria-prima",
        "1551": "ativo imobilizado",        "2551": "ativo imobilizado",
        "1406": "ativo imobilizado",        "2406": "ativo imobilizado",
        "1556": "material uso/consumo",     "2556": "material uso/consumo",
        "1403": "uso e consumo",            "2403": "uso e consumo",
        "1201": "devolução",               "2201": "devolução",
        "1411": "devolução",               "2411": "devolução",
    }
    cfop_acum = {c: r["acumulador"] for r in regras.get("regras_por_cfop", []) for c in r.get("cfop", [])}

    def _revenda_fallback_acc() -> int:
        """Obtém acumulador de revenda configurado (com fallback seguro)."""
        for cfop_rev in ("1102", "2102", "1113", "2113", "1118", "2118"):
            if cfop_rev in cfop_acum:
                try:
                    return int(cfop_acum[cfop_rev])
                except Exception:
                    continue
        return 2115

    def _resolve_cfop_acc(cfop: str) -> tuple[int, str]:
        """Resolve acumulador por CFOP com equivalência de CFOP do fornecedor."""
        c = str(cfop or "").strip()
        if c in cfop_acum:
            return int(cfop_acum[c]), "regra_cfop"

        # Equivalência comum em XML de entrada: fornecedor usa 5xxx/6xxx.
        if len(c) == 4 and c[0] in {"5", "6"} and c[1:].isdigit():
            equivalente = ("1" if c[0] == "5" else "2") + c[1:]
            if equivalente in cfop_acum:
                return int(cfop_acum[equivalente]), f"equivalencia_{equivalente}"

        # Fallback para vendas do fornecedor normalmente ligadas a revenda no destinatário.
        if c in {"5101", "5102", "6101", "6102", "5405", "6405"}:
            return _revenda_fallback_acc(), "fallback_revenda"

        return int(padrao), "padrao"

    padrao    = regras.get("acumulador_padrao", 0)
    result    = []
    for i, it in enumerate(itens, 1):
        cfop = it.get("cfop", "")
        acum, origem = _resolve_cfop_acc(cfop)
        hint = CFOP_HINT.get(cfop, "sem classificação conhecida")
        cnpj_item = _only_digits(it.get("cnpj", ""))
        perfil_base = (perfis_por_cnpj or {}).get(cnpj_item, "indefinido")
        perfil_item = _perfil_hint_for_item(it, perfil_base)
        if origem.startswith("equivalencia_"):
            hint = f"{hint} (equivalente de entrada {origem.replace('equivalencia_', '')})"
        elif origem == "fallback_revenda":
            hint = f"{hint} (fallback revenda para CFOP de venda do fornecedor)"

        result.append({
            "item":       i,
            "acumulador": acum,
            "motivo":     f"Heurística | CFOP {cfop}: {hint} | perfil sugerido: {perfil_item}",
            "tipo_regra": "cfop",
            "cfops":      [cfop] if cfop else [],
            "ncms":       [it.get("ncm", "")] if it.get("ncm") else [],
            "cnpj":       "",
            "confianca":  "media" if cfop in cfop_acum else "baixa",
        })
    return result


def _build_cliente_ia_context(cliente: dict, max_files: int = 60, max_samples: int = 12) -> dict:
    perfil_info = _infer_profile_from_cnaes(cliente)
    pasta = str(cliente.get("pasta_destino", "")).strip()
    if not pasta or not Path(pasta).is_dir():
        return {
            "ok": False,
            "erro": "Pasta destino do cliente nao configurada ou inexistente.",
            "arquivos_xml": [],
            "amostras_itens": [],
            "perfil": perfil_info,
            "contexto": "",
        }

    xml_files = sorted(set(list(Path(pasta).rglob("*.xml")) + list(Path(pasta).rglob("*.XML"))))
    rel_files = [str(p.relative_to(Path(pasta))) for p in xml_files[:max_files]]

    samples = []
    for p in xml_files[:max_samples]:
        try:
            nf = parse_nfe_xml(str(p))
            if nf.itens:
                it = nf.itens[0]
                samples.append({
                    "arquivo": str(p.name),
                    "cnpj_fornecedor": nf.cnpj_emit,
                    "razao_fornecedor": nf.razao_social_emit,
                    "cfop": it.cfop,
                    "ncm": it.ncm,
                    "produto": it.x_prod,
                })
        except Exception:
            continue

    contexto_linhas = [
        f"Cliente: {cliente.get('cnpj','')} | {cliente.get('razao_social','')}",
        f"UF: {cliente.get('uf','')} | Municipio: {cliente.get('municipio','')}",
        (
            f"CNAE principal: {cliente.get('cnae_principal_codigo','')}"
            f" - {cliente.get('cnae_principal_descricao','')}"
        ),
    ]
    # Lista completa dos CNAEs secundários no contexto (usados pelo LLM para classificação)
    cnaes_sec = cliente.get("cnaes_secundarios") or []
    if cnaes_sec:
        contexto_linhas.append(f"CNAEs secundarios ({len(cnaes_sec)}):")
        for cs in cnaes_sec:
            contexto_linhas.append(
                f"  {cs.get('codigo', '')} - {cs.get('descricao', '')}"
            )
    else:
        contexto_linhas.append("CNAEs secundarios: nao cadastrados")
    contexto_linhas += [
        (
            f"Perfil sugerido (por CNAE): {perfil_info.get('perfil')} "
            f"(revenda={perfil_info.get('score_revenda')}, uso/consumo={perfil_info.get('score_uso_consumo')})"
        ),
        f"Ambiente: {cliente.get('tp_amb','1')} | Pasta XML: {pasta}",
        f"Total XML encontrado: {len(xml_files)}",
        "Arquivos (amostra):",
    ]
    contexto_linhas.extend([f"- {x}" for x in rel_files[:20]])
    if samples:
        contexto_linhas.append("Amostras de classificacao detectadas nos XMLs:")
        for s in samples:
            contexto_linhas.append(
                f"- {s['arquivo']} | CFOP {s['cfop']} | NCM {s['ncm']} | Forn {s['razao_fornecedor']}"
            )

    return {
        "ok": True,
        "erro": "",
        "arquivos_xml": rel_files,
        "amostras_itens": samples,
        "perfil": perfil_info,
        "contexto": "\n".join(contexto_linhas),
    }


def _get_rules_scope(
    regras: dict,
    cliente_cnpj: str = "",
    perfil_atividade: str = "",
) -> tuple[dict, str]:
    """
    Retorna o escopo onde novas regras devem ser gravadas.
    - Sem CNPJ: escopo global
    - Com CNPJ: escopo cliente em regras_por_cliente[CNPJ]
    """
    cnpj = _only_digits(cliente_cnpj)
    perfil = str(perfil_atividade or "").strip().lower()
    if not cnpj and not perfil:
        return regras, "global"

    if perfil:
        por_atividade = regras.setdefault("regras_por_atividade", {})
        if not isinstance(por_atividade, dict):
            regras["regras_por_atividade"] = {}
            por_atividade = regras["regras_por_atividade"]

        scope = por_atividade.setdefault(perfil, {})
        if not isinstance(scope, dict):
            por_atividade[perfil] = {}
            scope = por_atividade[perfil]

        for key in (
            "regras_especificas",
            "regras_por_fornecedor_cfop",
            "regras_por_fornecedor_ncm",
            "regras_por_fornecedor",
            "regras_por_cfop_ncm",
            "regras_por_descricao",
            "regras_por_cfop",
        ):
            if key not in scope or not isinstance(scope.get(key), list):
                scope[key] = []

        if not cnpj:
            return scope, f"atividade:{perfil}"

    por_cliente = regras.setdefault("regras_por_cliente", {})
    if not isinstance(por_cliente, dict):
        regras["regras_por_cliente"] = {}
        por_cliente = regras["regras_por_cliente"]

    scope = por_cliente.setdefault(cnpj, {})
    for key in (
        "regras_especificas",
        "regras_por_fornecedor_cfop",
        "regras_por_fornecedor_ncm",
        "regras_por_fornecedor",
        "regras_por_cfop_ncm",
        "regras_por_descricao",
        "regras_por_cfop",
    ):
        if key not in scope or not isinstance(scope.get(key), list):
            scope[key] = []

    return scope, cnpj


def _effective_rules_for_client(regras: dict, cliente_cnpj: str = "", perfil_atividade: str = "") -> dict:
    """Monta visão efetiva das regras para um cliente (cliente + atividade + global).

    Perfis compostos (`perfis_compostos`, ex.: misto/indefinido → revenda +
    uso_consumo) são expandidos aqui também, mantendo a mesma visão usada pelo
    motor de regras em `RulesEngine._effective_config`.
    """
    cnpj = _only_digits(cliente_cnpj)
    perfil = str(perfil_atividade or "").strip().lower()

    por_atividade = regras.get("regras_por_atividade", {})
    cfgs_act: list[dict] = []
    if isinstance(por_atividade, dict) and perfil:
        for nome_perfil in perfis_efetivos(regras, perfil):
            bloco = por_atividade.get(nome_perfil)
            if isinstance(bloco, dict) and bloco:
                cfgs_act.append(bloco)

    por_cliente = regras.get("regras_por_cliente", {})
    cfg_cli = por_cliente.get(cnpj) if isinstance(por_cliente, dict) and cnpj else None
    if not isinstance(cfg_cli, dict):
        cfg_cli = {}

    if not cfgs_act and not cfg_cli:
        return regras

    regras_ctx = copy.deepcopy(regras)
    for key in (
        "regras_especificas",
        "regras_por_fornecedor_cfop",
        "regras_por_fornecedor_ncm",
        "regras_por_fornecedor",
        "regras_por_cfop_ncm",
        "regras_por_descricao",
        "regras_por_cfop",
    ):
        base = regras.get(key, []) if isinstance(regras.get(key, []), list) else []
        cli = cfg_cli.get(key, []) if isinstance(cfg_cli.get(key, []), list) else []
        act: list = []
        for bloco in cfgs_act:
            valor = bloco.get(key, [])
            if isinstance(valor, list):
                act.extend(valor)
        regras_ctx[key] = cli + act + base

    for bloco in cfgs_act:
        if "acumulador_padrao" in bloco:
            regras_ctx["acumulador_padrao"] = bloco.get("acumulador_padrao", regras.get("acumulador_padrao", 0))
            break

    if "acumulador_padrao" in cfg_cli:
        regras_ctx["acumulador_padrao"] = cfg_cli.get("acumulador_padrao", regras.get("acumulador_padrao", 0))

    return regras_ctx


def _normalize_ia_feedback_decisao(value: str) -> str:
    v = str(value or "").strip().lower()
    if v in ("aceito", "accepted", "accept", "aprovado"):
        return "aceito"
    if v in ("rejeitado", "rejected", "reject"):
        return "rejeitado"
    return "pendente"


def _build_feedback_records(
    cnpj: str,
    origem: str,
    decisoes: list,
    user: dict | None,
    contexto: dict | None,
) -> list[dict]:
    records: list[dict] = []
    user = user or {}
    contexto = contexto or {}

    for d in decisoes:
        if not isinstance(d, dict):
            continue

        item_idx = d.get("item")
        try:
            item_idx = int(item_idx) if item_idx is not None else None
        except Exception:
            item_idx = None

        acumulador = d.get("acumulador")
        try:
            acumulador = int(acumulador) if acumulador is not None else None
        except Exception:
            acumulador = None

        cfop = ""
        if isinstance(d.get("cfops"), list) and d.get("cfops"):
            cfop = str(d.get("cfops")[0]).strip()
        elif d.get("cfop"):
            cfop = str(d.get("cfop")).strip()

        ncm = ""
        if isinstance(d.get("ncms"), list) and d.get("ncms"):
            ncm = str(d.get("ncms")[0]).strip()
        elif d.get("ncm"):
            ncm = str(d.get("ncm")).strip()

        records.append({
            "id": str(uuid.uuid4()),
            "created_at": datetime.utcnow().isoformat() + "Z",
            "cliente_cnpj": _only_digits(cnpj),
            "origem": str(origem or "ui")[:40],
            "decisao": _normalize_ia_feedback_decisao(d.get("decisao", "")),
            "usuario_id": str(user.get("id", ""))[:64] or None,
            "usuario_nome": str(user.get("username", ""))[:255] or None,
            "item_indice": item_idx,
            "acumulador_sugerido": acumulador,
            "tipo_regra": str(d.get("tipo_regra", ""))[:40] or None,
            "confianca": str(d.get("confianca", ""))[:20] or None,
            "cfop": cfop[:10] or None,
            "ncm": ncm[:20] or None,
            "codigo_item": str(d.get("codigo_item", ""))[:80] or None,
            "fornecedor_cnpj": _only_digits(d.get("cnpj", ""))[:14] or None,
            "fornecedor_razao": str(d.get("razao_social", ""))[:500] or None,
            "produto": str(d.get("x_prod", ""))[:1500] or None,
            "motivo": str(d.get("motivo", ""))[:2000] or None,
            "payload": {
                "suggestion": d,
                "contexto": contexto,
            },
        })

    return records


def _decisoes_aceitas_para_sugestoes(decisoes: list) -> list[dict]:
    sugestoes: list[dict] = []
    if not isinstance(decisoes, list):
        return sugestoes

    for d in decisoes:
        if not isinstance(d, dict):
            continue
        if _normalize_ia_feedback_decisao(d.get("decisao", "")) != "aceito":
            continue

        try:
            acumulador = int(d.get("acumulador"))
        except Exception:
            continue

        tipo = str(d.get("tipo_regra", "cfop")).strip().lower() or "cfop"
        cfops = d.get("cfops") if isinstance(d.get("cfops"), list) else []
        if not cfops and d.get("cfop"):
            cfops = [d.get("cfop")]
        cfops = [str(c).strip() for c in cfops if str(c).strip()]

        ncms = d.get("ncms") if isinstance(d.get("ncms"), list) else []
        if not ncms and d.get("ncm"):
            ncms = [d.get("ncm")]
        ncms = [str(n).strip() for n in ncms if str(n).strip()]

        cnpj = _only_digits(d.get("cnpj", ""))
        codigo_item = str(d.get("codigo_item", "")).strip()

        sugestao = {
            "tipo_regra": tipo,
            "acumulador": acumulador,
            "motivo": str(d.get("motivo", "Regra aprendida por feedback humano")).strip()[:500],
            "cfops": cfops,
            "ncms": ncms,
            "cnpj": cnpj,
            "razao_social": str(d.get("razao_social", "")).strip()[:500],
            "x_prod": str(d.get("produto", "")).strip()[:1500],
        }
        if codigo_item:
            sugestao["codigo_item"] = codigo_item

        if not cnpj and tipo.startswith("fornecedor"):
            continue
        if tipo == "cfop" and not cfops:
            continue
        if tipo == "cfop_ncm" and (not cfops or not ncms):
            continue
        if tipo == "fornecedor_cfop" and (not cnpj or not cfops):
            continue
        if tipo == "fornecedor_ncm" and (not cnpj or not ncms):
            continue
        if tipo in ("fornecedor_cfop_ncm", "especifica", "especifica_forn") and (not cnpj or not cfops):
            continue

        sugestoes.append(sugestao)

    return sugestoes


def _parse_feedback_dt(value: str) -> datetime | None:
    s = str(value or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s)
    except Exception:
        return None


def _feedback_metrics(rows: list[dict], days: int = 30, cnpj: str = "") -> dict:
    days = max(1, min(int(days or 30), 365))
    cnpj = _only_digits(cnpj)
    cutoff = datetime.utcnow() - timedelta(days=days)

    aceitos = 0
    rejeitados = 0
    pendentes = 0
    total = 0
    por_cfop: dict[str, dict] = {}
    por_cliente: dict[str, dict] = {}
    serie_dias: dict[str, dict] = {}

    for row in rows:
        rc = _only_digits(row.get("cliente_cnpj", ""))
        if cnpj and rc != cnpj:
            continue

        dt = _parse_feedback_dt(row.get("created_at", ""))
        if dt is None:
            continue
        dt_utc = dt.replace(tzinfo=None) if dt.tzinfo is None else dt.astimezone().replace(tzinfo=None)
        if dt_utc < cutoff:
            continue

        decisao = _normalize_ia_feedback_decisao(row.get("decisao", ""))
        total += 1
        if decisao == "aceito":
            aceitos += 1
        elif decisao == "rejeitado":
            rejeitados += 1
        else:
            pendentes += 1

        cfop = str(row.get("cfop", "")).strip()
        if cfop:
            stat = por_cfop.setdefault(cfop, {"cfop": cfop, "total": 0, "aceitos": 0, "rejeitados": 0})
            stat["total"] += 1
            if decisao == "aceito":
                stat["aceitos"] += 1
            elif decisao == "rejeitado":
                stat["rejeitados"] += 1

        if rc:
            cl = por_cliente.setdefault(rc, {"cnpj": rc, "total": 0, "aceitos": 0, "rejeitados": 0})
            cl["total"] += 1
            if decisao == "aceito":
                cl["aceitos"] += 1
            elif decisao == "rejeitado":
                cl["rejeitados"] += 1

        dia = dt_utc.strftime("%Y-%m-%d")
        sd = serie_dias.setdefault(dia, {"dia": dia, "aceitos": 0, "rejeitados": 0, "pendentes": 0, "total": 0})
        sd["total"] += 1
        if decisao == "aceito":
            sd["aceitos"] += 1
        elif decisao == "rejeitado":
            sd["rejeitados"] += 1
        else:
            sd["pendentes"] += 1

    decididas = aceitos + rejeitados
    taxa_aceite = round((aceitos / decididas) * 100.0, 2) if decididas else 0.0

    top_cfop = sorted(por_cfop.values(), key=lambda x: x["total"], reverse=True)[:10]
    for item in top_cfop:
        d = item["aceitos"] + item["rejeitados"]
        item["taxa_aceite"] = round((item["aceitos"] / d) * 100.0, 2) if d else 0.0

    top_clientes = sorted(por_cliente.values(), key=lambda x: x["total"], reverse=True)[:10]
    for item in top_clientes:
        d = item["aceitos"] + item["rejeitados"]
        item["taxa_aceite"] = round((item["aceitos"] / d) * 100.0, 2) if d else 0.0

    serie = sorted(serie_dias.values(), key=lambda x: x["dia"])

    return {
        "periodo_dias": days,
        "cliente_cnpj": cnpj,
        "total": total,
        "aceitos": aceitos,
        "rejeitados": rejeitados,
        "pendentes": pendentes,
        "decididas": decididas,
        "taxa_aceite": taxa_aceite,
        "top_cfop": top_cfop,
        "top_clientes": top_clientes,
        "serie": serie,
    }


def _apply_ai_suggestions_to_rules(
    regras: dict,
    sugestoes: list,
    cliente_cnpj: str = "",
    perfil_atividade: str = "",
    overwrite_existing: bool = False,
) -> int:
    adicionadas = 0
    if not isinstance(sugestoes, list):
        return adicionadas

    scope, _ = _get_rules_scope(regras, cliente_cnpj=cliente_cnpj, perfil_atividade=perfil_atividade)

    for s in sugestoes:
        if not isinstance(s, dict):
            continue
        tipo = str(s.get("tipo_regra", "cfop"))
        try:
            acum = int(s.get("acumulador"))
        except Exception:
            continue

        if tipo == "cfop" and s.get("cfops"):
            cfops = [str(c).strip() for c in s.get("cfops", []) if str(c).strip()]
            if not cfops:
                continue
            cfops_novos = [
                c for c in cfops
                if not any(c in r.get("cfop", []) for r in scope.get("regras_por_cfop", []))
            ]
            if not cfops_novos and overwrite_existing:
                atualizada = False
                for r in scope.get("regras_por_cfop", []):
                    rule_cfops = [str(c).strip() for c in r.get("cfop", []) if str(c).strip()]
                    if any(c in rule_cfops for c in cfops):
                        if int(r.get("acumulador", 0)) != acum:
                            r["acumulador"] = acum
                            r["descricao"] = s.get("motivo", "Regra ajustada manualmente")
                            adicionadas += 1
                        atualizada = True
                        break
                if atualizada:
                    continue
            if cfops_novos:
                scope["regras_por_cfop"].append({
                    "descricao": s.get("motivo", "Regra sugerida pela IA"),
                    "cfop": cfops_novos,
                    "acumulador": acum,
                })
                adicionadas += 1

        elif tipo == "cfop_ncm" and s.get("cfops") and s.get("ncms"):
            cfops = [str(c).strip() for c in s.get("cfops", []) if str(c).strip()]
            ncms = [str(n).strip() for n in s.get("ncms", []) if str(n).strip()]
            if not cfops or not ncms:
                continue
            match_rule = next((
                r for r in scope.get("regras_por_cfop_ncm", [])
                if sorted([str(c) for c in r.get("cfop", [])]) == sorted(cfops)
                and sorted([str(n) for n in r.get("ncm", [])]) == sorted(ncms)
            ), None)
            if match_rule is not None:
                if overwrite_existing and int(match_rule.get("acumulador", 0)) != acum:
                    match_rule["acumulador"] = acum
                    match_rule["descricao"] = s.get("motivo", "Regra ajustada manualmente")
                    adicionadas += 1
                continue
            scope["regras_por_cfop_ncm"].append({
                "descricao": s.get("motivo", "Regra sugerida pela IA"),
                "cfop": cfops,
                "ncm": ncms,
                "acumulador": acum,
            })
            adicionadas += 1

        elif tipo in ("fornecedor_cfop", "forn_cfop") and s.get("cnpj") and s.get("cfops"):
            cnpj = _only_digits(s.get("cnpj", ""))
            cfops = [str(c).strip() for c in s.get("cfops", []) if str(c).strip()]
            if not cnpj:
                continue
            if not cfops:
                continue
            match_rule = next((
                r for r in scope.get("regras_por_fornecedor_cfop", [])
                if _only_digits(r.get("cnpj", "")) == cnpj
                and sorted([str(c) for c in r.get("cfop", [])]) == sorted(cfops)
            ), None)
            if match_rule is not None:
                if overwrite_existing and int(match_rule.get("acumulador", 0)) != acum:
                    match_rule["acumulador"] = acum
                    match_rule["descricao"] = s.get("motivo", "Regra ajustada manualmente")
                    adicionadas += 1
                continue
            scope["regras_por_fornecedor_cfop"].append({
                "descricao": s.get("motivo", "Regra sugerida pela IA"),
                "cnpj": cnpj,
                "cfop": cfops,
                "acumulador": acum,
            })
            adicionadas += 1

        elif tipo in ("fornecedor_ncm", "forn_ncm") and s.get("cnpj") and s.get("ncms"):
            cnpj = _only_digits(s.get("cnpj", ""))
            ncms = [str(n).strip() for n in s.get("ncms", []) if str(n).strip()]
            if not cnpj or not ncms:
                continue
            match_rule = next((
                r for r in scope.get("regras_por_fornecedor_ncm", [])
                if _only_digits(r.get("cnpj", "")) == cnpj
                and sorted([str(n) for n in r.get("ncm", [])]) == sorted(ncms)
            ), None)
            if match_rule is not None:
                if overwrite_existing and int(match_rule.get("acumulador", 0)) != acum:
                    match_rule["acumulador"] = acum
                    match_rule["descricao"] = s.get("motivo", "Regra ajustada manualmente")
                    adicionadas += 1
                continue
            scope["regras_por_fornecedor_ncm"].append({
                "descricao": s.get("motivo", "Regra sugerida pela IA"),
                "cnpj": cnpj,
                "ncm": ncms,
                "acumulador": acum,
            })
            adicionadas += 1

        elif tipo in ("fornecedor", "forn") and s.get("cnpj"):
            cnpj = _only_digits(s.get("cnpj", ""))
            if not cnpj:
                continue
            match_rule = next((
                r for r in scope.get("regras_por_fornecedor", [])
                if _only_digits(r.get("cnpj", "")) == cnpj
            ), None)
            if match_rule is not None:
                if overwrite_existing and int(match_rule.get("acumulador", 0)) != acum:
                    match_rule["acumulador"] = acum
                    match_rule["descricao"] = s.get("motivo", "Regra ajustada manualmente")
                    adicionadas += 1
                continue
            scope["regras_por_fornecedor"].append({
                "descricao": s.get("motivo", "Regra sugerida pela IA"),
                "cnpj": cnpj,
                "acumulador": acum,
            })
            adicionadas += 1

        elif tipo in ("descricao", "produto_descricao") and s.get("cfops") and s.get("palavras_chave"):
            cfops = [str(c).strip() for c in s.get("cfops", []) if str(c).strip()]
            palavras = [str(p).strip().upper() for p in s.get("palavras_chave", []) if str(p).strip()]
            if not cfops or not palavras:
                continue
            match_rule = next((
                r for r in scope.get("regras_por_descricao", [])
                if sorted([str(c) for c in r.get("cfop", [])]) == sorted(cfops)
                and sorted([str(p).strip().upper() for p in r.get("palavras_chave", [])]) == sorted(palavras)
            ), None)
            if match_rule is not None:
                if overwrite_existing and int(match_rule.get("acumulador", 0)) != acum:
                    match_rule["acumulador"] = acum
                    match_rule["descricao"] = s.get("motivo", "Regra ajustada manualmente")
                    adicionadas += 1
                continue
            scope["regras_por_descricao"].append({
                "descricao": s.get("motivo", "Regra sugerida pela IA"),
                "cfop": cfops,
                "palavras_chave": palavras,
                "acumulador": acum,
            })
            adicionadas += 1

        elif tipo in ("fornecedor_cfop_ncm", "especifica", "especifica_forn") and s.get("cnpj") and s.get("cfops") and s.get("ncms"):
            cnpj = _only_digits(s.get("cnpj", ""))
            cfops = [str(c).strip() for c in s.get("cfops", []) if str(c).strip()]
            ncms = [str(n).strip() for n in s.get("ncms", []) if str(n).strip()]
            codigo_item = [str(s.get("codigo_item", "")).strip()] if str(s.get("codigo_item", "")).strip() else []
            if not cnpj or not cfops or not ncms:
                continue
            match_rule = next((
                r for r in scope.get("regras_especificas", [])
                if _only_digits(r.get("cnpj", "")) == cnpj
                and sorted([str(c) for c in r.get("cfop", [])]) == sorted(cfops)
                and sorted([str(n) for n in r.get("ncm", [])]) == sorted(ncms)
                and sorted([str(ci) for ci in r.get("codigo_item", [])]) == sorted(codigo_item)
            ), None)
            if match_rule is not None:
                if overwrite_existing and int(match_rule.get("acumulador", 0)) != acum:
                    match_rule["acumulador"] = acum
                    match_rule["descricao"] = s.get("motivo", "Regra ajustada manualmente")
                    adicionadas += 1
                continue
            regra = {
                "descricao": s.get("motivo", "Regra sugerida pela IA"),
                "cnpj": cnpj,
                "cfop": cfops,
                "ncm": ncms,
                "acumulador": acum,
            }
            if codigo_item:
                regra["codigo_item"] = codigo_item
            scope["regras_especificas"].append(regra)
            adicionadas += 1

    return adicionadas


def _normalizar_sugestoes_ia(sugestoes: list, itens: list) -> list:
    """Normaliza e enriquece sugestões de IA para aplicação de regras."""
    if not isinstance(sugestoes, list):
        return []

    itens_idx = {i + 1: it for i, it in enumerate(itens if isinstance(itens, list) else [])}
    saida: list = []
    tipo_map = {
        "cfop": "cfop",
        "cfop_ncm": "cfop_ncm",
        "fornecedor_cfop": "fornecedor_cfop",
        "forn_cfop": "fornecedor_cfop",
        "fornecedor_ncm": "fornecedor_ncm",
        "forn_ncm": "fornecedor_ncm",
        "fornecedor": "fornecedor",
        "forn": "fornecedor",
        "fornecedor_cfop_ncm": "fornecedor_cfop_ncm",
        "especifica": "fornecedor_cfop_ncm",
        "especifica_forn": "fornecedor_cfop_ncm",
    }

    for raw in sugestoes:
        if not isinstance(raw, dict):
            continue

        item_idx = raw.get("item")
        try:
            item_idx = int(item_idx) if item_idx is not None else None
        except Exception:
            item_idx = None
        item_ref = itens_idx.get(item_idx) if item_idx is not None else None

        try:
            acumulador = int(raw.get("acumulador"))
        except Exception:
            continue

        tipo = tipo_map.get(str(raw.get("tipo_regra", "cfop")).strip().lower(), "cfop")

        cfops = raw.get("cfops") if isinstance(raw.get("cfops"), list) else []
        if not cfops and raw.get("cfop"):
            cfops = [raw.get("cfop")]
        if not cfops and item_ref and item_ref.get("cfop"):
            cfops = [item_ref.get("cfop")]
        cfops = [str(c).strip() for c in cfops if str(c).strip()]

        ncms = raw.get("ncms") if isinstance(raw.get("ncms"), list) else []
        if not ncms and raw.get("ncm"):
            ncms = [raw.get("ncm")]
        if not ncms and item_ref and item_ref.get("ncm"):
            ncms = [item_ref.get("ncm")]
        ncms = [str(n).strip() for n in ncms if str(n).strip()]

        cnpj = _only_digits(raw.get("cnpj", ""))
        if not cnpj and item_ref:
            cnpj = _only_digits(item_ref.get("cnpj", ""))

        codigo_item = str(raw.get("codigo_item", "")).strip()
        if not codigo_item and item_ref:
            codigo_item = str(item_ref.get("codigo_item", "")).strip()

        sugestao = {
            "item": item_idx,
            "acumulador": acumulador,
            "motivo": str(raw.get("motivo", "Regra sugerida pela IA")).strip()[:500],
            "tipo_regra": tipo,
            "cfops": cfops,
            "ncms": ncms,
            "cnpj": cnpj,
            "codigo_item": codigo_item,
            "confianca": str(raw.get("confianca", "")).strip().lower(),
        }

        # Validação mínima por tipo para evitar regras inválidas.
        if tipo == "cfop" and not sugestao["cfops"]:
            continue
        if tipo == "cfop_ncm" and (not sugestao["cfops"] or not sugestao["ncms"]):
            continue
        if tipo == "fornecedor" and not sugestao["cnpj"]:
            continue
        if tipo == "fornecedor_cfop" and (not sugestao["cnpj"] or not sugestao["cfops"]):
            continue
        if tipo == "fornecedor_ncm" and (not sugestao["cnpj"] or not sugestao["ncms"]):
            continue
        if tipo == "fornecedor_cfop_ncm" and (not sugestao["cnpj"] or not sugestao["cfops"] or not sugestao["ncms"]):
            continue

        saida.append(sugestao)

    return saida


def _sugerir_regras_ia_para_itens(cliente: dict, itens_sem_regra: list, model: str = "") -> tuple[list, str, str]:
    """Gera sugestões de regras (IA/OpenRouter/Ollama/heurística) para itens sem regra."""
    cnpj_cliente = _only_digits(cliente.get("cnpj", ""))
    perfil_info = _infer_profile_from_cnaes(cliente)
    perfil = perfil_info.get("perfil", "")
    regras = _effective_rules_for_client(_load_rules(), cnpj_cliente, perfil)
    acum_ctx = _acum_context(regras)
    cnaes_sec = cliente.get("cnaes_secundarios") or []
    cnaes_sec_linhas = []
    for cs in cnaes_sec:
        if isinstance(cs, dict):
            cnaes_sec_linhas.append(f"{cs.get('codigo', '')} - {cs.get('descricao', '')}")

    contexto_cliente_auto = "\n".join([
        f"Cliente: {cliente.get('cnpj', '')} | {cliente.get('razao_social', '')}",
        f"CNAE principal: {cliente.get('cnae_principal_codigo', '')} - {cliente.get('cnae_principal_descricao', '')}",
        f"CNAEs secundarios: {'; '.join(cnaes_sec_linhas) if cnaes_sec_linhas else 'nao informados'}",
        f"Perfil inferido por CNAE: {perfil_info.get('perfil', 'indefinido')}",
        "Objetivo: criar regras para reduzir acumulador_padrao (0) com seguranca.",
    ])
    clientes_ctx = (
        f"- {cnpj_cliente} | {cliente.get('razao_social', '')} | UF {cliente.get('uf', '')}\n"
        f"  Perfil CNAE: {perfil_info.get('perfil', 'indefinido')} | CNAE {cliente.get('cnae_principal_codigo', '')}"
    )

    prompt = _prompt_sugerir(
        itens_sem_regra,
        acum_ctx,
        prompt_usuario="Prefira regras específicas por fornecedor+CFOP+NCM quando os itens apontarem padrao recorrente.",
        contexto_usuario="Resposta estritamente em JSON, sem comentários.",
        clientes_ctx=clientes_ctx,
        contexto_cliente_auto=contexto_cliente_auto,
    )

    # 1) OpenRouter preferencial
    if _openrouter_available():
        try:
            raw = _openrouter_generate(prompt, _openrouter_model_for(model))
            match = re.search(r"\[.*\]", raw, re.DOTALL)
            if match:
                sugestoes = json.loads(match.group())
                return _normalizar_sugestoes_ia(sugestoes, itens_sem_regra), "openrouter", ""
        except Exception as exc:
            openrouter_error = str(exc)
        else:
            openrouter_error = "OpenRouter nao retornou JSON array valido"
    else:
        openrouter_error = ""

    # 2) Ollama fallback
    try:
        raw = _ollama_generate(prompt, _ollama_model_for(model))
        match = re.search(r"\[.*\]", raw, re.DOTALL)
        if not match:
            raise ValueError("Ollama nao retornou JSON array valido")
        sugestoes = json.loads(match.group())
        return _normalizar_sugestoes_ia(sugestoes, itens_sem_regra), "ollama", openrouter_error
    except Exception as exc:
        # 3) Heurística final
        perfis = {cnpj_cliente: perfil_info.get("perfil", "indefinido")}
        regras_base = _load_rules()
        sugestoes = _sugestoes_heuristicas(itens_sem_regra, regras_base, perfis_por_cnpj=perfis)
        aviso = str(exc) if str(exc) else openrouter_error
        return _normalizar_sugestoes_ia(sugestoes, itens_sem_regra), "heuristica", aviso


def _aplicar_regras_ia_automatico(cliente_cnpj: str, itens_sem_regra: list, model: str = "") -> dict:
    """Aplica regras sugeridas por IA para itens sem regra e retorna resumo da operação."""
    cnpj = _only_digits(cliente_cnpj)
    if not _validate_cnpj(cnpj):
        return {"ok": False, "erro": "CNPJ invalido para automacao IA."}

    cliente = next((c for c in _load_clients() if _only_digits(c.get("cnpj", "")) == cnpj), None)
    if not cliente:
        return {"ok": False, "erro": "Cliente nao encontrado para automacao IA."}

    sugestoes, modo, aviso = _sugerir_regras_ia_para_itens(cliente, itens_sem_regra, model=model)
    if not sugestoes:
        return {
            "ok": True,
            "modo": modo,
            "aviso": aviso,
            "sugestoes_total": 0,
            "regras_adicionadas": 0,
        }

    regras = _load_rules()
    perfil = _infer_profile_from_cnaes(cliente).get("perfil", "")
    adicionadas = _apply_ai_suggestions_to_rules(
        regras,
        sugestoes,
        cliente_cnpj=cnpj,
        perfil_atividade=perfil,
    )
    if adicionadas > 0:
        _save_rules(regras)

    return {
        "ok": True,
        "modo": modo,
        "aviso": aviso,
        "sugestoes_total": len(sugestoes),
        "regras_adicionadas": adicionadas,
    }


@app.get("/api/ia/contexto-cliente/<cnpj>")
@require_permission("ia.use")
def ia_contexto_cliente(cnpj: str):
    cnpj = _only_digits(cnpj)
    if not _validate_cnpj(cnpj):
        return jsonify({"ok": False, "erro": "CNPJ invalido."}), 400

    cliente = next((c for c in _load_clients() if c.get("cnpj") == cnpj), None)
    if not cliente:
        return jsonify({"ok": False, "erro": "Cliente nao encontrado."}), 404

    ctx = _build_cliente_ia_context(cliente)
    return jsonify({
        "ok": ctx.get("ok", False),
        "erro": ctx.get("erro", ""),
        "cliente": {
            "cnpj": cliente.get("cnpj"),
            "razao_social": cliente.get("razao_social", ""),
            "uf": cliente.get("uf", ""),
            "municipio": cliente.get("municipio", ""),
            "tp_amb": cliente.get("tp_amb", "1"),
            "pasta_destino": cliente.get("pasta_destino", ""),
            "cnae_principal_codigo": cliente.get("cnae_principal_codigo", ""),
            "cnae_principal_descricao": cliente.get("cnae_principal_descricao", ""),
        },
        "perfil": ctx.get("perfil", {}),
        "contexto": ctx.get("contexto", ""),
        "arquivos_xml": ctx.get("arquivos_xml", []),
        "amostras_itens": ctx.get("amostras_itens", []),
    })


@app.get("/api/ia/status")
@require_permission("ia.use")
def ia_status():
    openrouter_ok = _openrouter_available()
    ollama_models: list = []
    ollama_ok = False
    try:
        ollama_models = _ollama_models()
        ollama_ok = True
    except Exception:
        pass

    modelos: list = []
    if openrouter_ok:
        modelos.append(OR_MODEL)
    modelos.extend(ollama_models)

    return jsonify({
        "disponivel": openrouter_ok or ollama_ok,
        "modelos":    modelos,
        "provedor":   "openrouter" if openrouter_ok else ("ollama" if ollama_ok else "nenhum"),
        "url":        OR_URL if openrouter_ok else OLLAMA_BASE,
        "openrouter": {"disponivel": openrouter_ok, "modelo": OR_MODEL, "fallback": OR_MODEL_FB, "url": OR_URL},
        "ollama":     {"disponivel": ollama_ok, "modelos": ollama_models, "url": OLLAMA_BASE},
    })


@app.post("/api/ia/sugerir")
@require_permission("ia.use")
def ia_sugerir():
    data  = request.get_json(force=True) or {}
    itens = data.get("itens", [])
    model = data.get("model", OR_MODEL)
    prompt_usuario = str(data.get("prompt_usuario", ""))
    contexto_usuario = str(data.get("contexto_usuario", ""))
    contexto_cliente_auto = str(data.get("contexto_cliente_auto", ""))
    clientes_cnpj = data.get("clientes_cnpj", [])
    clientes_cnpj = [_only_digits(c) for c in clientes_cnpj if _only_digits(c)] if isinstance(clientes_cnpj, list) else []

    if not itens:
        return jsonify({"ok": False, "message": "Nenhum item para analisar."}), 400

    if clientes_cnpj:
        permitidos = set(clientes_cnpj)
        itens = [it for it in itens if _only_digits(it.get("cnpj", "")) in permitidos]
        if not itens:
            return jsonify({"ok": False, "message": "Nenhum item corresponde aos clientes selecionados."}), 400

    regras = _load_rules()
    perfil_ctx = ""
    if len(clientes_cnpj) == 1:
        c = next((cli for cli in _load_clients() if _only_digits(cli.get("cnpj", "")) == clientes_cnpj[0]), None)
        if c:
            perfil_ctx = _infer_profile_from_cnaes(c).get("perfil", "")
    regras_ctx = _effective_rules_for_client(regras, clientes_cnpj[0] if len(clientes_cnpj) == 1 else "", perfil_ctx)

    ctx = _acum_context(regras_ctx)
    clientes_all = _load_clients()
    clientes_map = {c.get("cnpj"): c for c in clientes_all}
    perfis_por_cnpj = {
        cnpj: _infer_profile_from_cnaes(c).get("perfil", "indefinido")
        for cnpj, c in clientes_map.items() if cnpj
    }
    clientes_ctx = ""
    if clientes_cnpj:
        linhas_clientes = []
        for cnpj in clientes_cnpj:
            c = clientes_map.get(cnpj)
            if c:
                perfil = _infer_profile_from_cnaes(c).get("perfil", "indefinido")
                linhas_clientes.append(f"- {cnpj} | {c.get('razao_social', '')} | UF {c.get('uf', '')}")
                linhas_clientes.append(f"  Perfil CNAE: {perfil} | CNAE {c.get('cnae_principal_codigo', '')}")
            else:
                linhas_clientes.append(f"- {cnpj}")
        clientes_ctx = "\n".join(linhas_clientes)

    prompt = _prompt_sugerir(
        itens,
        ctx,
        prompt_usuario=prompt_usuario,
        contexto_usuario=contexto_usuario,
        clientes_ctx=clientes_ctx,
        contexto_cliente_auto=contexto_cliente_auto,
    )

    # 1. OpenRouter (preferencial quando API key configurada)
    if _openrouter_available():
        try:
            raw   = _openrouter_generate(prompt, _openrouter_model_for(model))
            match = re.search(r"\[.*\]", raw, re.DOTALL)
            if not match:
                raise ValueError("OpenRouter não retornou JSON array válido")
            sugestoes = json.loads(match.group())
            return jsonify({"ok": True, "sugestoes": sugestoes, "modo": "openrouter", "itens_analisados": len(itens)})
        except Exception as exc:
            pass  # cai para Ollama ou heurística

    # 2. Ollama (fallback local)
    try:
        raw   = _ollama_generate(prompt, _ollama_model_for(model))
        match = re.search(r"\[.*\]", raw, re.DOTALL)
        if not match:
            raise ValueError("Ollama não retornou JSON array válido")
        sugestoes = json.loads(match.group())
        return jsonify({"ok": True, "sugestoes": sugestoes, "modo": "ollama", "itens_analisados": len(itens)})
    except Exception as exc:
        # 3. Heurística pura
        sugestoes = _sugestoes_heuristicas(itens, regras, perfis_por_cnpj=perfis_por_cnpj)
        return jsonify({"ok": True, "sugestoes": sugestoes,
                        "modo": "heuristica", "aviso": str(exc), "itens_analisados": len(itens)})


@app.post("/api/ia/aplicar-gerar")
@require_permission("ia.use")
def ia_aplicar_gerar_txt():
    data = request.get_json(force=True) or {}
    cnpj = _only_digits(data.get("cnpj", ""))
    sugestoes = data.get("sugestoes", [])
    encoding = str(data.get("encoding", "cp1252"))

    if not _validate_cnpj(cnpj):
        return jsonify({"ok": False, "erro": "CNPJ invalido."}), 400

    clientes = _load_clients()
    cliente = next((c for c in clientes if c.get("cnpj") == cnpj), None)
    if not cliente:
        return jsonify({"ok": False, "erro": "Cliente nao encontrado."}), 404

    pasta = str(cliente.get("pasta_destino", "")).strip()
    if not pasta or not Path(pasta).is_dir():
        return jsonify({"ok": False, "erro": "Pasta de XML do cliente nao configurada ou inexistente."}), 400

    regras = _load_rules()
    perfil = _infer_profile_from_cnaes(cliente).get("perfil", "")
    adicionadas = _apply_ai_suggestions_to_rules(
        regras,
        sugestoes,
        cliente_cnpj=cnpj,
        perfil_atividade=perfil,
    )
    if adicionadas > 0:
        _save_rules(regras)

    xml_files = sorted(set(list(Path(pasta).rglob("*.xml")) + list(Path(pasta).rglob("*.XML"))))
    if not xml_files:
        return jsonify({"ok": False, "erro": "Nenhum XML encontrado na pasta do cliente."}), 400

    try:
        result = _build_processing_preview(xml_files, encoding, cliente_cnpj=cnpj, source_dir=pasta)
        result["source_kind"] = "pasta"
        result["source_ref"] = pasta
    except ValueError as exc:
        return jsonify({"ok": False, "erro": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "erro": f"Erro interno: {exc}"}), 500

    return jsonify({
        "ok": True,
        "regras_adicionadas": adicionadas,
        "resultado": result,
    })


@app.post("/api/ia/gerar-prompt-classificacao")
@require_permission("ia.use")
def ia_gerar_prompt_classificacao():
    data = request.get_json(force=True) or {}
    cnpj = _only_digits(data.get("cnpj", ""))
    contexto_usuario = str(data.get("contexto_usuario", "")).strip()
    instrucoes_usuario = str(data.get("instrucoes_usuario", "")).strip()

    if not _validate_cnpj(cnpj):
        return jsonify({"ok": False, "erro": "CNPJ invalido."}), 400

    clientes = _load_clients()
    cliente = next((c for c in clientes if c.get("cnpj") == cnpj), None)
    if not cliente:
        return jsonify({"ok": False, "erro": "Cliente nao encontrado."}), 404

    regras = _load_rules()
    razao_social = str(cliente.get("razao_social", "")).strip()
    uf = str(cliente.get("uf", "SP"))
    municipio = str(cliente.get("municipio", ""))
    cnpj_fmt = f"{cnpj[:2]}.{cnpj[2:5]}.{cnpj[5:8]}/{cnpj[8:12]}-{cnpj[12:]}"

    cnae_pri_cod = str(cliente.get("cnae_principal_codigo", "")).strip()
    cnae_pri_desc = str(cliente.get("cnae_principal_descricao", "")).strip()
    cnaes_sec = cliente.get("cnaes_secundarios") or []
    perfil = _infer_profile_from_cnaes(cliente)

    # ── seção CNAEs ──
    cnae_linhas = [
        f"- CNAE Principal: {cnae_pri_cod} - {cnae_pri_desc}" if cnae_pri_cod
        else "- CNAE Principal: não cadastrado"
    ]
    if cnaes_sec:
        cnae_linhas.append(f"- CNAEs Secundários ({len(cnaes_sec)}):")
        for cs in cnaes_sec:
            cnae_linhas.append(f"  - {cs.get('codigo','')} - {cs.get('descricao','')}")
    else:
        cnae_linhas.append("- CNAEs Secundários: não cadastrados")

    # ── tabelas de regras ──
    linhas_cfop = []
    for r in regras.get("regras_por_cfop", []):
        cfops = ", ".join(str(c) for c in r.get("cfop", []))
        linhas_cfop.append(f"| {cfops} | **{r.get('acumulador','')}** | {r.get('descricao','')} |")

    linhas_ncm = []
    for r in regras.get("regras_por_cfop_ncm", []):
        cfops = ", ".join(str(c) for c in r.get("cfop", []))
        ncms  = ", ".join(str(n) for n in r.get("ncm", []))
        linhas_ncm.append(f"| {cfops} | {ncms} | **{r.get('acumulador','')}** | {r.get('descricao','')} |")

    linhas_forn = []
    for r in regras.get("regras_por_fornecedor_cfop", []):
        cfops = ", ".join(str(c) for c in r.get("cfop", []))
        linhas_forn.append(
            f"| {r.get('cnpj','')} | {cfops} | **{r.get('acumulador','')}** | {r.get('descricao','')} |"
        )

    tabela_cfop = ""
    if linhas_cfop:
        tabela_cfop = (
            "### Regras por CFOP\n\n"
            "| CFOPs | Acumulador | Descrição |\n"
            "|-------|------------|-----------|\n"
            + "\n".join(linhas_cfop)
        )

    tabela_ncm = ""
    if linhas_ncm:
        tabela_ncm = (
            "### Regras por CFOP + NCM\n\n"
            "| CFOPs | NCMs | Acumulador | Descrição |\n"
            "|-------|------|------------|-----------|\n"
            + "\n".join(linhas_ncm)
        )

    tabela_forn = ""
    if linhas_forn:
        tabela_forn = (
            "### Regras por Fornecedor + CFOP\n\n"
            "| CNPJ Fornecedor | CFOPs | Acumulador | Descrição |\n"
            "|-----------------|-------|------------|-----------|\n"
            + "\n".join(linhas_forn)
        )

    secoes_regras = "\n\n".join(s for s in [tabela_cfop, tabela_ncm, tabela_forn] if s)
    if not secoes_regras:
        secoes_regras = "(Nenhuma regra configurada no sistema ainda — as regras serão criadas conforme as NF-es forem processadas.)"

    perfil_map = {
        "revenda": "A empresa realiza revenda de mercadorias. As NF-e de entrada são predominantemente aquisições para estoque/revenda.",
        "uso_consumo": "A empresa é prestadora de serviços / uso e consumo. As NF-e de entrada são predominantemente materiais, serviços e despesas operacionais.",
        "misto": "A empresa possui perfil misto (revenda + prestação de serviços). Avaliar cada NF-e caso a caso.",
        "indefinido": "Perfil não determinado pelos CNAEs cadastrados. Classificar pelo CFOP e descrição do produto.",
    }
    perfil_desc = perfil_map.get(perfil.get("perfil", "indefinido"), "Perfil indefinido.")

    # ── monta o prompt ──
    partes = [
        f"Você é um assistente especialista em contabilidade fiscal brasileira, treinado para classificar automaticamente as Notas Fiscais de Entrada (NF-e) da empresa **{razao_social}** com os acumuladores contábeis corretos no sistema Domínio.",
        "",
        "**Dados cadastrais:**",
        f"- Razão Social: {razao_social}",
        f"- CNPJ: {cnpj_fmt}",
        f"- UF / Município: {uf} / {municipio}",
        "",
        "**CNAEs da empresa:**",
        "\n".join(cnae_linhas),
        "",
        "**Perfil de atividade:**",
        perfil_desc,
    ]

    if contexto_usuario:
        partes += ["", "**Contexto adicional:**", contexto_usuario]

    partes += [
        "",
        "---",
        "",
        "### REGRAS DE CLASSIFICAÇÃO CONFIGURADAS NO SISTEMA",
        "",
        "A seguir estão as regras atualmente definidas no sistema para esta empresa.",
        "O acumulador (AC.) é atribuído com base em CFOP, NCM e/ou CNPJ do fornecedor.",
        "",
        secoes_regras,
        "",
        "---",
        "",
        "### LÓGICA DE CLASSIFICAÇÃO",
        "",
        "A classificação do acumulador (AC.) deve seguir a seguinte hierarquia de decisão:",
        "",
        "1. **Verificar regra por Fornecedor+CFOP** → se houver regra específica para o CNPJ do fornecedor com aquele CFOP, use-a.",
        "2. **Verificar regra por CFOP+NCM** → se houver regra por combinação de CFOP e NCM, use-a.",
        "3. **Verificar regra por CFOP** → aplique o acumulador configurado para o CFOP.",
        "4. **Acumulador padrão** → se nenhuma regra se aplicar, use o acumulador padrão do sistema (0).",
        "",
        "---",
        "",
        "### INSTRUÇÃO FINAL",
        "",
        f"Ao receber uma NF-e de entrada da empresa {razao_social} (CNPJ {cnpj_fmt}), você deve:",
        "",
        "1. Identificar o **CFOP** de cada item/linha da nota.",
        "2. Identificar a **razão social do fornecedor** e seu **ramo de atividade**.",
        "3. Analisar a **descrição dos produtos/serviços** na NF-e.",
        "4. Aplicar as regras acima para atribuir o **acumulador correto**.",
        "5. Retornar o resultado no formato: `CFOP XXXX → Acumulador YYYY — [Descrição]`",
        "",
        "**Nunca classificar pelo acumulador padrão (0) se houver um acumulador mais específico aplicável.**",
    ]

    if instrucoes_usuario:
        partes += ["", "**Instruções adicionais do escritório:**", instrucoes_usuario]

    prompt_texto = "\n".join(partes)

    slug = re.sub(r"[^a-z0-9]", "_", razao_social.lower())[:30].strip("_")
    nome_arquivo = f"prompt_classificacao_{slug}.txt"

    return jsonify({
        "ok": True,
        "prompt_texto": prompt_texto,
        "nome_arquivo": nome_arquivo,
        "cliente": razao_social,
        "total_regras_cfop": len(linhas_cfop),
        "total_regras_ncm": len(linhas_ncm),
        "total_regras_forn": len(linhas_forn),
    })


@app.post("/api/ia/gerar-regras-contexto")
@require_permission("ia.use")
def ia_gerar_regras_contexto():
    """Gera sugestões de regras de acumuladores a partir do contexto do cliente (XML + CNAE)."""
    data = request.get_json(force=True) or {}
    cnpj = _only_digits(data.get("cnpj", ""))
    model = str(data.get("model", OR_MODEL))
    contexto_usuario = str(data.get("contexto_usuario", "")).strip()
    instrucoes_usuario = str(data.get("instrucoes_usuario", "")).strip()

    if not _validate_cnpj(cnpj):
        return jsonify({"ok": False, "erro": "CNPJ inválido."}), 400

    clientes = _load_clients()
    cliente = next((c for c in clientes if c.get("cnpj") == cnpj), None)
    if not cliente:
        return jsonify({"ok": False, "erro": "Cliente não encontrado."}), 404

    ctx = _build_cliente_ia_context(cliente)
    amostras = ctx.get("amostras_itens", [])

    # Converte amostras de XML para o formato de itens esperado por _prompt_sugerir
    itens = [
        {
            "cfop": s.get("cfop", ""),
            "ncm": s.get("ncm", ""),
            "x_prod": s.get("produto", ""),
            "cnpj": s.get("cnpj_fornecedor", ""),
            "razao_social": s.get("razao_fornecedor", ""),
        }
        for s in amostras
        if s.get("cfop")
    ]

    aviso = ""
    if not itens:
        # Sem XMLs: gera itens sintéticos pelos CFOPs típicos do perfil CNAE
        aviso = ("Pasta de XML não configurada ou sem arquivos de amostra. "
                 "Sugestões baseadas no perfil CNAE do cliente.")
        perfil = _infer_profile_from_cnaes(cliente)
        cfops_por_perfil = {
            "revenda":     ["1102", "2102", "1556", "2556", "1407", "1653"],
            "uso_consumo": ["1556", "2556", "1407", "1303", "1933", "1652"],
            "misto":       ["1102", "1556", "1407", "1303", "1933", "1652", "1653"],
            "indefinido":  ["1556", "1407", "1303", "1933"],
        }
        cfops = cfops_por_perfil.get(perfil.get("perfil", "indefinido"), ["1556", "1407"])
        itens = [{"cfop": c, "ncm": "", "x_prod": "", "cnpj": "", "razao_social": ""} for c in cfops]

    regras = _effective_rules_for_client(_load_rules(), cnpj, _infer_profile_from_cnaes(cliente).get("perfil", ""))
    acum_ctx = _acum_context(regras)
    contexto_auto = ctx.get("contexto", "")
    perfil_info = _infer_profile_from_cnaes(cliente)
    clientes_ctx = (
        f"- {cnpj} | {cliente.get('razao_social', '')} | UF {cliente.get('uf', '')}\n"
        f"  Perfil CNAE: {perfil_info.get('perfil')} | CNAE {cliente.get('cnae_principal_codigo', '')}"
    )

    prompt = _prompt_sugerir(
        itens,
        acum_ctx,
        prompt_usuario=instrucoes_usuario,
        contexto_usuario=contexto_usuario,
        clientes_ctx=clientes_ctx,
        contexto_cliente_auto=contexto_auto,
    )

    # 1. OpenRouter
    if _openrouter_available():
        try:
            raw = _openrouter_generate(prompt, _openrouter_model_for(model))
            match = re.search(r"\[.*\]", raw, re.DOTALL)
            if not match:
                raise ValueError("OpenRouter não retornou JSON array válido")
            sugestoes = json.loads(match.group())
            return jsonify({"ok": True, "sugestoes": sugestoes, "modo": "openrouter",
                            "aviso": aviso, "itens_analisados": len(amostras)})
        except Exception:
            pass  # cai para Ollama ou heurística

    # 2. Ollama
    try:
        raw = _ollama_generate(prompt, _ollama_model_for(model))
        match = re.search(r"\[.*\]", raw, re.DOTALL)
        if not match:
            raise ValueError("Ollama não retornou JSON válido")
        sugestoes = json.loads(match.group())
        return jsonify({"ok": True, "sugestoes": sugestoes, "modo": "ollama",
                        "aviso": aviso, "itens_analisados": len(amostras)})
    except Exception as exc:
        # 3. Heurística
        sugestoes = _sugestoes_heuristicas(itens, regras)
        return jsonify({"ok": True, "sugestoes": sugestoes, "modo": "heuristica",
                        "aviso": aviso or str(exc), "itens_analisados": len(amostras)})


@app.post("/api/ia/feedback")
@require_permission("ia.use")
def ia_feedback():
    data = request.get_json(force=True) or {}
    cnpj = _only_digits(data.get("cnpj", ""))
    origem = str(data.get("origem", "ui"))
    decisoes = data.get("decisoes", [])
    contexto = data.get("contexto", {})
    aplicar_regras = bool(data.get("aplicar_regras", False))

    if not _validate_cnpj(cnpj):
        return jsonify({"ok": False, "erro": "CNPJ invalido."}), 400
    if not isinstance(decisoes, list) or not decisoes:
        return jsonify({"ok": False, "erro": "Nenhuma decisao informada."}), 400

    records = _build_feedback_records(
        cnpj=cnpj,
        origem=origem,
        decisoes=decisoes,
        user=getattr(g, "current_user", None),
        contexto=contexto if isinstance(contexto, dict) else {},
    )
    if not records:
        return jsonify({"ok": False, "erro": "Nenhum registro valido para salvar."}), 400

    result = _feedback_store.save_many(records)

    regras_aplicadas = 0
    if aplicar_regras:
        sugestoes = _decisoes_aceitas_para_sugestoes(decisoes)
        if sugestoes:
            regras = _load_rules()
            cliente = next((c for c in _load_clients() if _only_digits(c.get("cnpj", "")) == cnpj), None)
            perfil = _infer_profile_from_cnaes(cliente).get("perfil", "") if cliente else ""
            regras_aplicadas = _apply_ai_suggestions_to_rules(regras, sugestoes, cliente_cnpj=cnpj, perfil_atividade=perfil)
            if regras_aplicadas > 0:
                _save_rules(regras)

    status = 200 if result.get("ok") else 500
    return jsonify({
        "ok": bool(result.get("ok")),
        "salvos": int(result.get("saved", 0)),
        "backend": result.get("backend", "none"),
        "erros": result.get("errors", []),
        "regras_aplicadas": regras_aplicadas,
    }), status


@app.get("/api/ia/feedback/recent")
@require_permission("ia.use")
def ia_feedback_recent():
    cnpj = _only_digits(request.args.get("cnpj", ""))
    try:
        limit = int(request.args.get("limit", "100"))
    except Exception:
        limit = 100

    rows = _feedback_store.recent(limit=limit, cliente_cnpj=cnpj)
    return jsonify({"ok": True, "rows": rows})


@app.get("/api/ia/metricas")
@require_permission("dashboard.view")
def ia_metricas():
    cnpj = _only_digits(request.args.get("cnpj", ""))
    try:
        days = int(request.args.get("days", "30"))
    except Exception:
        days = 30

    # Busca janela ampla e filtra localmente para funcionar tanto com DB quanto JSONL.
    rows = _feedback_store.recent(limit=10000, cliente_cnpj=cnpj)
    metrics = _feedback_metrics(rows, days=days, cnpj=cnpj)
    return jsonify({"ok": True, "metricas": metrics})


# ── helpers clientes ─────────────────────────────────────────────────────────

def _load_clients() -> list:
    if not CLIENTS_PATH.exists():
        return []
    data = _read_json_cached(CLIENTS_PATH, None)
    if not isinstance(data, dict):
        try:
            return json.loads(CLIENTS_PATH.read_text(encoding="utf-8")).get("clientes", [])
        except Exception:
            return []
    clientes = data.get("clientes", [])
    return clientes if isinstance(clientes, list) else []


def _save_clients(clientes: list) -> None:
    _atomic_write_json(CLIENTS_PATH, {"clientes": clientes})


def _validate_cnpj(cnpj: str) -> bool:
    return bool(re.fullmatch(r"\d{14}", cnpj))


def _extract_first_valid_cnpj_from_text(text: str) -> str:
    raw = str(text or "")
    if not raw:
        return ""

    for m in re.finditer(r"\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b", raw):
        cnpj = _only_digits(m.group(0))
        if _validate_cnpj(cnpj):
            return cnpj

    for m in re.finditer(r"\d{14}", _only_digits(raw)):
        cnpj = m.group(0)
        if _validate_cnpj(cnpj):
            return cnpj

    return ""


def _bootstrap_cert_store() -> None:
    # Inicializa tabela de certificados quando DB estiver configurado.
    _ensure_cert_store_table()

    # Migra automaticamente certificados legados em disco para o banco.
    auto_migrate = str(os.environ.get("NFE_CERT_AUTO_MIGRATE_ON_START", "1")).strip().lower() in {"1", "true", "yes", "on"}
    if not auto_migrate:
        return
    try:
        result = _migrate_existing_valid_certs_to_db()
        print(
            "[CERT-MIGRATE] total={total} migrados={migrados} ignorados={ignorados} falhas={falhas}".format(
                total=int(result.get("total_clientes", 0)),
                migrados=int(result.get("migrados", 0)),
                ignorados=int(result.get("ignorados", 0)),
                falhas=len(result.get("falhas") or []),
            )
        )
    except Exception as exc:
        print(f"[CERT-MIGRATE] falha na migracao automatica: {exc}")


_bootstrap_cert_store()


def _norm_text(v: str) -> str:
    if not v:
        return ""
    s = unicodedata.normalize("NFKD", str(v))
    s = s.encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", s).strip().lower()


def _company_identity_key(value: str) -> str:
    """Chave para associar pasta e cliente sem depender do CNPJ no nome."""
    name = _norm_text(value)
    # Sufixos de cópia, por exemplo "Empresa (01)", não identifica outra empresa.
    name = re.sub(r"\([^)]*\)", " ", name)
    name = re.sub(r"[^a-z0-9]+", " ", name)
    return re.sub(r"\s+", " ", name).strip()


def _find_card_folder(company_dir: Path) -> Path | None:
    direct_candidates = [
        company_dir / "01 - Legalização" / "02 - CARTÃO CNPJ",
        company_dir / "01 - Legalizacao" / "02 - CARTAO CNPJ",
    ]
    for c in direct_candidates:
        if c.is_dir():
            return c

    for root, dirs, _ in os.walk(company_dir):
        for d in dirs:
            nd = _norm_text(d)
            if "cartao cnpj" in nd or "cartao do cnpj" in nd:
                return Path(root) / d
    return None


def _find_certificate_folders(company_dir: Path) -> list[Path]:
    """Localiza todas as variações de 01 - Legalização/13 - Certificado."""
    folders: list[Path] = []
    try:
        legalizacao_dirs = [
            p for p in company_dir.iterdir()
            if p.is_dir() and "01" in _norm_text(p.name) and "legalizacao" in _norm_text(p.name)
        ]
    except OSError:
        return folders

    for legalizacao_dir in legalizacao_dirs:
        try:
            for child in legalizacao_dir.iterdir():
                normalized = _norm_text(child.name)
                if child.is_dir() and "13" in normalized and "certificado digital" in normalized:
                    folders.append(child)
        except OSError:
            continue
    return sorted(set(folders), key=lambda path: str(path).casefold())


def _find_certificate_folder(company_dir: Path) -> Path | None:
    """Compatibilidade para chamadas que precisam somente da primeira pasta."""
    folders = _find_certificate_folders(company_dir)
    return folders[0] if folders else None


def _file_creation_ts(path: Path) -> float:
    st = path.stat()
    return float(getattr(st, "st_birthtime", 0.0) or st.st_mtime)


def _find_latest_certificate_file(company_dir: Path) -> tuple[Path | None, Path | None]:
    cert_dirs = _find_certificate_folders(company_dir)
    if not cert_dirs:
        return None, None

    cert_files: list[Path] = []
    for cert_dir in cert_dirs:
        cert_files.extend(cert_dir.rglob("*.pfx"))
        cert_files.extend(cert_dir.rglob("*.PFX"))
        cert_files.extend(cert_dir.rglob("*.p12"))
        cert_files.extend(cert_dir.rglob("*.P12"))

    if not cert_files:
        return cert_dirs[0], None

    latest = max(cert_files, key=_file_creation_ts)
    for cert_dir in cert_dirs:
        try:
            latest.relative_to(cert_dir)
            return cert_dir, latest
        except ValueError:
            continue
    return cert_dirs[0], latest


def _is_uploaded_cert_rel_path_allowed(parts: list[str]) -> bool:
    if not parts:
        return False

    filename = str(parts[-1] or "")
    ext = Path(filename).suffix.lower()
    if ext not in {".pfx", ".p12", ".txt", ".doc", ".docx"}:
        return False

    normalized_parts = [_norm_text(p) for p in parts]
    for idx in range(0, len(normalized_parts) - 1):
        current = normalized_parts[idx]
        nxt = normalized_parts[idx + 1]
        is_legalizacao = ("legalizacao" in current) and ("01" in current)
        is_cert_digital = ("certificado digital" in nxt) and ("13" in nxt)
        if is_legalizacao and is_cert_digital:
            return True

    return False


def _uploaded_cert_scan_dir(cert_src: str) -> Path | None:
    """Retorna a pasta temporária controlada que contém um certificado enviado."""
    try:
        source = Path(str(cert_src or "")).resolve()
        relative = source.relative_to(TMP_DIR.resolve())
    except (OSError, ValueError):
        return None

    if relative.parts and relative.parts[0].startswith("import_scan_"):
        return TMP_DIR / relative.parts[0]
    return None


def _cleanup_expired_cert_upload_scans(max_age_seconds: int = 3600) -> None:
    cutoff = time.time() - max_age_seconds
    for scan_dir in TMP_DIR.glob("import_scan_*"):
        try:
            if scan_dir.is_dir() and scan_dir.stat().st_mtime < cutoff:
                shutil.rmtree(scan_dir, ignore_errors=True)
        except OSError:
            continue


def _extract_password_from_cert_filename(cert_file: Path) -> str:
    """Extrai senha do final do nome do arquivo de certificado.

    Exemplos aceitos:
      empresa_certificado_senha123.pfx
      certificado - senha=Abc@123.p12
      cliente pass-123456.pfx
    """
    stem = cert_file.stem.strip()
    if not stem:
        return ""

    patterns = [
        r"(?i)(?:senha|pass|pwd)\b\s*[:=_-]?\s*([^\s]{1,128})$",
    ]
    blocked = {
        "cert", "certificado", "digital", "pfx", "p12", "arquivo", "novo", "latest",
    }

    for pat in patterns:
        m = re.search(pat, stem)
        if not m:
            continue
        pwd = _normalize_cert_password_candidate(m.group(1), blocked)
        if pwd:
            return pwd

    # Alguns escritórios salvam o arquivo como "EMPRESA-Senha123.pfx",
    # sem escrever literalmente "senha" no nome. Esse valor só é aceito
    # mais adiante se conseguir abrir o PFX, evitando falsos positivos.
    parts = [p for p in re.split(r"[\s_-]+", stem) if p]
    if parts:
        return _normalize_cert_password_candidate(parts[-1], blocked)
    return ""


def _normalize_cert_password_candidate(
    value: str,
    blocked: set[str] | None = None,
    allow_identifiers: bool = False,
) -> str:
    """Normaliza uma possível senha sem registrá-la em logs ou respostas."""
    pwd = str(value or "").strip(" .-_\t\r\n")
    # Senhas de certificado podem conter símbolos fora do conjunto mais comum.
    # Aceitamos somente um token sem espaços ou controles; a confirmação final
    # continua sendo feita pela abertura do próprio arquivo PFX.
    if not re.fullmatch(r"[^\s\x00-\x1f\x7f]{1,128}", pwd):
        return ""

    blocked = blocked or {
        "cert", "certificado", "digital", "pfx", "p12", "arquivo",
        "senha", "password", "pass", "pwd", "novo", "latest",
    }
    if pwd.lower() in blocked:
        return ""
    # Em usos normais, ano e CNPJ no fim do nome identificam o certificado,
    # não a senha. Na tentativa controlada, porém, eles também são enviados
    # ao verificador: alguns certificados usam exatamente esses valores.
    if not allow_identifiers and (
        re.fullmatch(r"(?:19|20)\d{2}", pwd) or re.fullmatch(r"\d{11}|\d{14}", pwd)
    ):
        return ""
    return pwd


def _extract_text_from_password_hint_file(path: Path) -> str:
    suffix = path.suffix.lower()

    if suffix == ".txt":
        raw = path.read_bytes()
        for enc in ("utf-8", "cp1252", "latin-1"):
            try:
                return raw.decode(enc, errors="ignore")
            except Exception:
                continue
        return raw.decode("latin-1", errors="ignore")

    if suffix == ".docx":
        try:
            with zipfile.ZipFile(path) as zf:
                xml = zf.read("word/document.xml").decode("utf-8", errors="ignore")
            text = re.sub(r"<[^>]+>", " ", xml)
            return re.sub(r"\s+", " ", text).strip()
        except Exception:
            return ""

    if suffix == ".doc":
        # Fallback simples para DOC legado: extrai trechos imprimiveis do binario.
        raw = path.read_bytes().decode("latin-1", errors="ignore")
        chunks = re.findall(r"[A-Za-z0-9@#$%&*!?+=._\-:\\/ ]{6,}", raw)
        return "\n".join(chunks)

    return ""


def _extract_password_candidates_from_text(text: str) -> list[str]:
    t = str(text or "")
    if not t:
        return []

    candidatos: list[str] = []
    vistos: set[str] = set()

    patterns = [
        r"(?i)(?:senha|pass(?:word)?|pwd)\b\s*(?:do\s*(?:certificado|pfx|arquivo))?\s*[:=\-]?\s*([^\s]{1,128})",
        r"(?i)([^\s]{1,128})\s*(?:<-|=>|=|:)\s*(?:senha|pass(?:word)?|pwd)\b",
    ]
    blocked = {
        "cert", "certificado", "digital", "pfx", "p12", "arquivo", "senha", "password", "pass", "pwd",
    }

    for pat in patterns:
        for m in re.finditer(pat, t):
            pwd = _normalize_cert_password_candidate(m.group(1), blocked, allow_identifiers=True)
            if not pwd:
                continue
            low = pwd.lower()
            if low in vistos:
                continue
            vistos.add(low)
            candidatos.append(pwd)

    # É comum o TXT conter somente a senha, sem o rótulo "Senha:".
    # Consideramos apenas linhas compostas por um único token e confirmamos
    # a candidatura abrindo o PFX antes de usá-la.
    for line in t.splitlines():
        pwd = _normalize_cert_password_candidate(line, blocked, allow_identifiers=True)
        if not pwd:
            continue
        low = pwd.lower()
        if low in vistos:
            continue
        vistos.add(low)
        candidatos.append(pwd)

    return candidatos


def _extract_password_candidates_from_cert_filename(cert_file: Path) -> list[str]:
    """Gera candidatos conservadores e ambíguos para validação contra o PFX."""
    stem = cert_file.stem.strip()
    if not stem:
        return []

    blocked = {
        "cert", "certificado", "digital", "pfx", "p12", "arquivo",
        "senha", "password", "pass", "pwd", "novo", "latest",
    }
    candidates: list[str] = []
    seen: set[str] = set()

    def add(value: str, allow_identifiers: bool = False) -> None:
        pwd = _normalize_cert_password_candidate(value, blocked, allow_identifiers=allow_identifiers)
        if pwd and pwd.casefold() not in seen:
            seen.add(pwd.casefold())
            candidates.append(pwd)

    # Preferimos a convenção explícita (senha=..., pass-...).
    explicit = _extract_password_from_cert_filename(cert_file)
    if explicit:
        add(explicit)

    # Em nomes livres, tentamos os trechos finais individualmente e também
    # segmentos como "04-2026". Todos são apenas candidatos; o PFX decide.
    hyphen_segments = [part.strip() for part in re.split(r"\s+-\s+", stem) if part.strip()]
    for segment in reversed(hyphen_segments[-4:]):
        add(segment, allow_identifiers=True)

    tokens = [part for part in re.split(r"[\s_-]+", stem) if part]
    for token in reversed(tokens[-6:]):
        add(token, allow_identifiers=True)

    return candidates


def _iter_password_candidates_from_cert_sources(cert_dir: Path, cert_file: Path):
    """Produz senhas candidatas, sem persistir nem expor os seus valores."""
    for pwd_nome in _extract_password_candidates_from_cert_filename(cert_file):
        yield pwd_nome, "nome_arquivo"

    hint_files: list[Path] = []
    for ext in ("*.txt", "*.TXT", "*.doc", "*.DOC", "*.docx", "*.DOCX"):
        hint_files.extend(cert_dir.rglob(ext))

    hint_files = sorted(set(hint_files), key=_file_creation_ts, reverse=True)
    for hint in hint_files:
        try:
            text = _extract_text_from_password_hint_file(hint)
            for cand in _extract_password_candidates_from_text(text):
                if cand:
                    yield cand, f"arquivo:{hint.name}"
        except Exception:
            continue



def _extract_password_from_cert_sources(cert_dir: Path, cert_file: Path) -> tuple[str, str]:
    """Mantém compatibilidade com o chamador que precisa da primeira opção."""
    for password, source in _iter_password_candidates_from_cert_sources(cert_dir, cert_file):
        return password, source
    return "", ""


def _find_valid_cert_password(cert_dir: Path, cert_file: Path) -> tuple[str, str, dict | None]:
    """Retorna somente uma senha que foi confirmada pelo próprio certificado."""
    seen: set[str] = set()
    for password, source in _iter_password_candidates_from_cert_sources(cert_dir, cert_file):
        key = password.casefold()
        if key in seen:
            continue
        seen.add(key)
        try:
            cert_info = verificar_certificado(str(cert_file), password)
        except Exception:
            continue
        if cert_info.get("ok"):
            return password, source, cert_info
    return "", "", None


def _extract_text_from_pdf(pdf_path: Path) -> str:
    """Extrai texto de um PDF.

    Tenta primeiro via pypdf (rápido, funciona para PDFs com camada de texto).
    Se o resultado for vazio, tenta OCR via pytesseract+pdf2image (PDFs escaneados).
    """
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError("Biblioteca 'pypdf' nao instalada.") from exc

    reader = PdfReader(str(pdf_path))
    chunks = []
    for page in reader.pages[:3]:
        chunks.append(page.extract_text() or "")
    text = "\n".join(chunks).strip()

    if text:
        return text

    # PDF sem camada de texto — tentar OCR
    try:
        from pdf2image import convert_from_path
        import pytesseract
    except ImportError:
        return ""  # dependências de OCR não instaladas

    try:
        images = convert_from_path(str(pdf_path), dpi=300, first_page=1, last_page=3)
    except Exception:
        return ""

    ocr_parts = []
    for img in images:
        part = pytesseract.image_to_string(img, lang="por", config="--psm 3")
        ocr_parts.append(part)
    return "\n".join(ocr_parts)


def _import_cert_file_for_cnpj(cnpj: str, cert_src: str) -> tuple[str | None, str | None]:
    src_path = Path(str(cert_src or "").strip())
    if not src_path.is_file():
        return None, "Arquivo de certificado nao encontrado"

    cert_dir = CERTS_DIR / cnpj
    cert_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(cert_dir, 0o700)
    except OSError:
        pass

    dest_path = cert_dir / "cert.pfx"
    try:
        shutil.copy2(str(src_path), str(dest_path))
        try:
            os.chmod(dest_path, 0o600)
        except OSError:
            pass
        return str(dest_path), None
    except Exception as exc:
        return None, str(exc)


_UF_VALIDAS = {
    "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA",
    "MT", "MS", "MG", "PA", "PB", "PR", "PE", "PI", "RJ", "RN",
    "RS", "RO", "RR", "SC", "SP", "SE", "TO",
}


def _format_cnae_codigo(cnae_raw: str) -> str:
    """Normaliza código CNAE para o formato XX.XX-X/XX (7 dígitos)."""
    digits = re.sub(r"\D", "", cnae_raw or "")
    if len(digits) == 7:
        return f"{digits[:2]}.{digits[2:4]}-{digits[4]}/{digits[5:]}"
    return re.sub(r"\s+", " ", str(cnae_raw or "")).strip()


def _parse_cnae_line(line: str) -> tuple[str, str] | None:
    """Extrai (codigo_formatado, descricao) de uma linha do cartão CNPJ.

    Formatos aceitos pelo Cartão CNPJ da Receita Federal:
      13.59-6-00 - Fabricação de outros produtos têxteis   (formato atual RF)
      47.11-3/01 - Comércio varejista de mercadorias em geral
      47113/01   Comércio varejista
      4711301 – COMERCIO VAREJISTA
    """
    clean = re.sub(r"\s+", " ", str(line or "")).strip(" \t")
    if not clean:
        return None
    # Padrão: código CNAE (7 dígitos com separadores opcionais)
    # O último separador pode ser / \ ou - (formato atual da RF usa hífen)
    m = re.search(
        r"(\d{2}\.?\d{2}[-.]?\d[-/\\]?\d{2})\s*[-–—:/]?\s*(.*)",
        clean,
    )
    if not m:
        return None
    raw_codigo = m.group(1)
    # Rejeitar se a "descrição" ficou vazia e o código parece número de NF ou outro
    codigo = _format_cnae_codigo(raw_codigo)
    descricao = re.sub(r"\s+", " ", m.group(2)).strip(" -–—:\t")
    return codigo, descricao


def _parse_cnpj_card_text(text: str, fallback_name: str = "") -> dict:
    """Extrai dados do Cartão CNPJ (PDF da Receita Federal) incluindo CNAEs.

    Cobre os formatos atuais e anteriores emitidos pelo portal da Receita Federal,
    incluindo variações de cabeçalho, acentuação e layout de página.
    """
    cnpj_match = re.search(r"\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b", text)
    cnpj = _only_digits(cnpj_match.group(0)) if cnpj_match else ""

    # ── Razão Social ────────────────────────────────────────────────────────
    razao = ""
    for p in (
        r"NOME EMPRESARIAL\s*[:\n]\s*([^\n]+)",
        r"RAZ[AÃ]O SOCIAL\s*[:\n]\s*([^\n]+)",
        r"NOME\s*[:\n]\s*([^\n]+)",
    ):
        m = re.search(p, text, flags=re.IGNORECASE)
        if m:
            razao = re.sub(r"\s+", " ", m.group(1)).strip(" -\t")
            break
    if not razao:
        razao = fallback_name.strip()

    # ── UF ──────────────────────────────────────────────────────────────────
    uf = "SP"
    # Preferência: linha com "UF" seguida por valor
    m_uf_label = re.search(r"(?:^|\s)UF\s*[:\n]\s*([A-Z]{2})\b", text, flags=re.IGNORECASE | re.MULTILINE)
    if m_uf_label and m_uf_label.group(1).upper() in _UF_VALIDAS:
        uf = m_uf_label.group(1).upper()
    else:
        # Fallback: último token de 2 letras maiúsculas em linha isolada
        for m_uf in re.finditer(r"^\s*([A-Z]{2})\s*$", text, flags=re.MULTILINE):
            candidate = m_uf.group(1).upper()
            if candidate in _UF_VALIDAS:
                uf = candidate
                break

    # ── Município ────────────────────────────────────────────────────────────
    municipio = ""
    for p in (
        r"MUNIC[IÍ]PIO\s*[:\n]\s*([^\n]+)",
        r"CIDADE\s*[:\n]\s*([^\n]+)",
    ):
        m = re.search(p, text, flags=re.IGNORECASE)
        if m:
            municipio = re.sub(r"\s+", " ", m.group(1)).strip()
            break

    # ── CNAE Principal ───────────────────────────────────────────────────────
    texto_norm = text.replace("\r\n", "\n").replace("\r", "\n")
    cnae_principal_codigo = ""
    cnae_principal_descricao = ""
    cnaes_secundarios: list[dict] = []

    # Variações de cabeçalho do Cartão CNPJ (layout antigo e atual)
    # Formato padrão RF:  "CÓDIGO E DESCRIÇÃO DA ATIVIDADE ECONÔMICA PRINCIPAL"
    # Formato dividido RF: "CÓDIGO E DESCRIÇÃO DA ATIVIDADE CNAE\nPRINCIPAL"
    # Formato antigo RF:  "ATIVIDADE ECONÔMICA PRINCIPAL"
    _PAD_PRINCIPAL = (
        r"C[OÓ]DIGO\s+E\s+DESCRI[CÇ][AÃ]O\s+DA\s+ATIVIDADE\s+ECON[OÔ]MICA\s+PRINCIPAL"
        r"|C[OÓ]DIGO\s+E\s+DESCRI[CÇ][AÃ]O\s+DA\s+ATIVIDADE\s+CNAE\s*\n\s*PRINCIPAL"
        r"|ATIVIDADE\s+ECON[OÔ]MICA\s+PRINCIPAL"
    )
    m_pri = re.search(
        rf"(?:{_PAD_PRINCIPAL})\s*\n\s*([^\n]+)",
        texto_norm,
        flags=re.IGNORECASE,
    )
    if m_pri:
        parsed = _parse_cnae_line(m_pri.group(1))
        if parsed:
            cnae_principal_codigo, cnae_principal_descricao = parsed

    # ── CNAEs Secundários ────────────────────────────────────────────────────
    # Formato padrão RF:   "CÓDIGO E DESCRIÇÃO DAS ATIVIDADES ECONÔMICAS SECUNDÁRIAS"
    # Formato dividido RF: "CÓDIGO E DESCRIÇÃO DAS ATIVIDADES CNAE\nSECUNDÁRIAS"
    # Formato antigo RF:   "ATIVIDADES ECONÔMICAS SECUNDÁRIAS"
    _PAD_SECUNDARIAS = (
        r"C[OÓ]DIGOS?\s+E\s+DESCRI[CÇ][AÃ]O\s+DAS\s+ATIVIDADES?\s+ECON[OÔ]MICAS?\s+SECUND[AÁ]RIAS?"
        r"|C[OÓ]DIGOS?\s+E\s+DESCRI[CÇ][AÃ]O\s+DAS\s+ATIVIDADES?\s+CNAE\s*\n\s*SECUND[AÁ]RIAS?"
        r"|ATIVIDADES?\s+ECON[OÔ]MICAS?\s+SECUND[AÁ]RIAS?"
    )
    # Marcadores que indicam fim da seção de secundários
    _PAD_FIM_SEC = (
        r"C[OÓ]DIGO\s+E\s+DESCRI[CÇ][AÃ]O\s+DA\s+NATUREZA"
        r"|NATUREZA\s+JUR[IÍ]DICA"
        r"|QUADRO\s*[DE]*\s*S[OÓ]CIOS"
        r"|LOGRADOURO|N[UÚ]MERO|COMPLEMENTO|CEP"
        r"|MUNIC[IÍ]PIO|ENDERE[CÇ]O\s+ELETR[OÔ]NICO|TELEFONE"
        r"|PORTE\s+DA\s+EMPRESA|CAPITAL\s+SOCIAL"
    )
    m_sec = re.search(
        rf"(?:{_PAD_SECUNDARIAS})\s*\n+(.*?)"
        rf"(?:\n\s*(?:{_PAD_FIM_SEC})\b|$)",
        texto_norm,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if m_sec:
        for raw_line in m_sec.group(1).splitlines():
            parsed = _parse_cnae_line(raw_line)
            if not parsed:
                continue
            codigo, descricao = parsed
            cnaes_secundarios.append({"codigo": codigo, "descricao": descricao})

    # ── Deduplicação dos secundários ─────────────────────────────────────────
    vistos_cnae: set[str] = set()
    cnaes_sec_final: list[dict] = []
    for c in cnaes_secundarios:
        key = f"{c.get('codigo', '')}|{c.get('descricao', '')}".strip()
        if key in vistos_cnae:
            continue
        vistos_cnae.add(key)
        cnaes_sec_final.append(c)

    return {
        "cnpj": cnpj,
        "razao_social": razao,
        "uf": uf,
        "municipio": municipio,
        "cnae_principal_codigo": cnae_principal_codigo,
        "cnae_principal_descricao": cnae_principal_descricao,
        "cnaes_secundarios": cnaes_sec_final,
    }


# ── rotas de transferência (configuração de rotas origem→destino) ───────────

@app.route("/fiscal/validar", methods=["POST"])
@app.route("/api/fiscal/validar", methods=["POST"])
def validar_fiscal():
    data = request.get_json(silent=True) or {}
    cfop = data.get("cfop", request.args.get("cfop", ""))
    tipo_operacao = data.get("tipo_operacao", request.args.get("tipo_operacao", ""))
    acumulador_informado = data.get("acumulador", request.args.get("acumulador"))
    ok, acumulador, msg = acumuladores_catalog.validar_acumulador(
        cfop,
        str(tipo_operacao),
        acumulador_informado,
    )
    if not ok:
        return jsonify({"detail": msg}), 400
    return jsonify({"acumulador": acumulador})


@app.route("/api/rotas-transferencia", methods=["GET"])
@require_permission("regras.read")
def list_rotas_transferencia():
    return jsonify({"ok": True, "rotas": transferencias.carregar_rotas()})


@app.route("/api/rotas-transferencia", methods=["POST"])
@require_permission("regras.write")
def upsert_rota_transferencia():
    data = request.get_json(force=True) or {}
    usuario = _current_user()
    usuario_nome = str((usuario or {}).get("username", "")).strip()
    try:
        rota = transferencias.registrar_rota(
            empresa_cnpj=str(data.get("empresa_cnpj", "")),
            cnpj_origem=str(data.get("cnpj_origem", "")),
            cnpj_destino=str(data.get("cnpj_destino", "")),
            cfop_entrada=str(data.get("cfop_entrada", "")),
            acumulador=data.get("acumulador"),
            usuario=str(data.get("usuario") or usuario_nome),
            motivo=str(data.get("motivo", "")),
            ativo=bool(data.get("ativo", True)),
        )
    except (ValueError, TypeError) as exc:
        return jsonify({"ok": False, "erro": str(exc)}), 400
    return jsonify({"ok": True, "rota": rota})


# ── rotas clientes ────────────────────────────────────────────────────────────

@app.route("/api/clientes", methods=["GET"])
@require_permission("clientes.read")
def list_clients():
    clientes = _load_clients()
    enriched: list[dict] = []
    for c in clientes:
        row = dict(c)
        cnpj = _only_digits(row.get("cnpj", ""))
        cert_status = _build_cert_status(cnpj, str(row.get("cert_password_enc", "")))
        cert_disponivel = bool(cert_status.get("tem_certificado"))
        row.update(cert_status)
        row["cert_disponivel"] = cert_disponivel
        # Compatibilidade com frontend legado: cert_path truthy quando cert esta no banco.
        row["cert_path"] = "db://certificado" if cert_disponivel else None
        enriched.append(row)
    return jsonify({"ok": True, "clientes": enriched})


@app.route("/api/clientes", methods=["POST"])
@require_permission("clientes.write")
def create_client():
    data = request.get_json(force=True)
    cnpj = re.sub(r"\D", "", str(data.get("cnpj", "")))
    if not _validate_cnpj(cnpj):
        return jsonify({"ok": False, "erro": "CNPJ inválido (deve ter 14 dígitos)."}), 400

    clientes = _load_clients()
    if any(c["cnpj"] == cnpj for c in clientes):
        return jsonify({"ok": False, "erro": "CNPJ já cadastrado."}), 409

    novo = {
        "id":            str(uuid.uuid4()),
        "cnpj":          cnpj,
        "razao_social":  data.get("razao_social", ""),
        "uf":            data.get("uf", "SP").upper(),
        "municipio":     data.get("municipio", ""),
        "cnae_principal_codigo": str(data.get("cnae_principal_codigo", "")).strip(),
        "cnae_principal_descricao": str(data.get("cnae_principal_descricao", "")).strip(),
        "cnaes_secundarios": data.get("cnaes_secundarios", []) if isinstance(data.get("cnaes_secundarios", []), list) else [],
        "cert_path":     None,
        "cert_password_enc": "",
        "sefaz_cooldown_until": "",
        "ult_nsu":       "0",
        "tp_amb":        data.get("tp_amb", "1"),
        "pasta_destino": data.get("pasta_destino", ""),
        "ativo":         True,
    }
    clientes.append(novo)
    _save_clients(clientes)
    return jsonify({"ok": True, "cliente": novo}), 201


@app.route("/api/clientes/<cnpj>", methods=["PUT"])
@require_permission("clientes.write")
def update_client(cnpj: str):
    cnpj = re.sub(r"\D", "", cnpj)
    if not _validate_cnpj(cnpj):
        return jsonify({"ok": False, "erro": "CNPJ inválido."}), 400

    clientes = _load_clients()
    idx = next((i for i, c in enumerate(clientes) if c["cnpj"] == cnpj), None)
    if idx is None:
        return jsonify({"ok": False, "erro": "Cliente não encontrado."}), 404

    data = request.get_json(force=True)
    allow = {
        "razao_social", "uf", "municipio", "tp_amb", "pasta_destino", "ativo",
        "cnae_principal_codigo", "cnae_principal_descricao", "cnaes_secundarios",
    }
    for k, v in data.items():
        if k in allow:
            if k == "cnaes_secundarios" and not isinstance(v, list):
                continue
            clientes[idx][k] = v
    _save_clients(clientes)
    return jsonify({"ok": True, "cliente": clientes[idx]})


@app.route("/api/clientes/<cnpj>", methods=["DELETE"])
@require_permission("clientes.delete")
def delete_client(cnpj: str):
    cnpj = re.sub(r"\D", "", cnpj)
    clientes = _load_clients()
    clientes = [c for c in clientes if c["cnpj"] != cnpj]
    _save_clients(clientes)
    return jsonify({"ok": True})


@app.route("/api/clientes/limpar", methods=["POST"])
@require_permission("clientes.delete")
def clear_clients():
    data = request.get_json(silent=True) or {}
    if data.get("confirmar") is not True:
        return jsonify({"ok": False, "erro": "Confirmação obrigatória para limpar clientes."}), 400

    _save_clients([])
    return jsonify({"ok": True, "message": "Todos os clientes foram removidos."})


@app.route("/api/clientes/importar/scan", methods=["POST"])
@require_permission("clientes.import")
def scan_clients_from_folders():
    data = request.get_json(force=True) or {}
    base_path = str(data.get("base_path", "")).strip()
    if not base_path:
        return jsonify({"ok": False, "erro": "Informe a pasta base para varredura."}), 400

    base_dir = _resolve_existing_path(base_path)
    if base_dir is None or not base_dir.is_dir():
        return jsonify({
            "ok": False,
            "erro": (
                f"Pasta nao encontrada: {base_path}. "
                "Dica: confirme acentos/caracteres especiais no caminho e se o volume esta montado."
            ),
        }), 400

    candidatos, avisos, empresas_root = _scan_clients_from_base_dir(base_dir)
    return jsonify({
        "ok": True,
        "clientes": candidatos,
        "avisos": avisos,
        "base_utilizada": str(empresas_root),
    })


def _scan_clients_from_base_dir(base_dir: Path) -> tuple[list[dict], list[str], Path]:
    empresas_root = base_dir / "03 - EMPRESAS ATIVAS"
    if not empresas_root.is_dir():
        empresas_root = base_dir

    clientes_cadastrados = _load_clients()
    existentes = {c.get("cnpj") for c in clientes_cadastrados}
    clientes_por_nome: dict[str, list[dict]] = {}
    for cliente in clientes_cadastrados:
        key = _company_identity_key(str(cliente.get("razao_social", "")))
        if key:
            clientes_por_nome.setdefault(key, []).append(cliente)
    candidatos = []
    cnpjs_varredura: set[str] = set()
    avisos = []

    for company_dir in sorted([p for p in empresas_root.iterdir() if p.is_dir()]):
        cert_dir, cert_file = _find_latest_certificate_file(company_dir)
        if cert_dir is not None and cert_file is None:
            avisos.append(f"{company_dir.name}: pasta de certificado encontrada, mas sem .pfx/.p12.")

        info = None
        fonte_pdf = ""
        card_dir = _find_card_folder(company_dir)
        if card_dir is not None:
            pdfs = sorted(card_dir.rglob("*.pdf")) + sorted(card_dir.rglob("*.PDF"))
            if pdfs:
                pdf_path = pdfs[0]
                fonte_pdf = str(pdf_path)
                try:
                    text = _extract_text_from_pdf(pdf_path)
                    parsed = _parse_cnpj_card_text(text, fallback_name=company_dir.name)
                    # Log de diagnóstico CNAE
                    cnae_dbg = parsed.get("cnae_principal_codigo", "") or "(não encontrado)"
                    n_sec = len(parsed.get("cnaes_secundarios", []))
                    txt_len = len(text.strip())
                    print(f"[SCAN] {company_dir.name[:40]}: texto={txt_len}chars | cnae_principal={cnae_dbg} | secundarios={n_sec}")
                    if txt_len == 0:
                        avisos.append(f"{company_dir.name}: PDF sem texto extraível (pode ser imagem escaneada).")
                    if _validate_cnpj(parsed.get("cnpj", "")):
                        info = parsed
                    else:
                        avisos.append(f"{company_dir.name}: CNPJ nao identificado no PDF {pdf_path.name}.")
                except Exception as exc:
                    avisos.append(f"{company_dir.name}: erro ao ler PDF ({exc}).")
            else:
                avisos.append(f"{company_dir.name}: nenhum PDF encontrado em {card_dir}.")
        else:
            avisos.append(f"{company_dir.name}: pasta de Cartao CNPJ nao encontrada.")

        if info is None:
            cnpj_inferido = ""
            for hint in (company_dir.name, cert_file.stem if cert_file is not None else ""):
                cnpj_inferido = _extract_first_valid_cnpj_from_text(hint)
                if _validate_cnpj(cnpj_inferido):
                    break

            if not _validate_cnpj(cnpj_inferido):
                matches = clientes_por_nome.get(_company_identity_key(company_dir.name), [])
                if len(matches) == 1 and _validate_cnpj(str(matches[0].get("cnpj", ""))):
                    cliente_match = matches[0]
                    info = {
                        "cnpj": str(cliente_match.get("cnpj", "")),
                        "razao_social": str(cliente_match.get("razao_social", "")) or company_dir.name,
                        "uf": str(cliente_match.get("uf", "SP")),
                        "municipio": str(cliente_match.get("municipio", "")),
                        "cnae_principal_codigo": str(cliente_match.get("cnae_principal_codigo", "")),
                        "cnae_principal_descricao": str(cliente_match.get("cnae_principal_descricao", "")),
                        "cnaes_secundarios": cliente_match.get("cnaes_secundarios", []),
                    }
                    avisos.append(
                        f"{company_dir.name}: CNPJ associado ao cliente já cadastrado pelo nome da empresa."
                    )
                else:
                    # Ainda pode ser uma matriz/filial cujo CNPJ só aparece
                    # dentro do PFX. Tentamos validá-lo antes de descartar.
                    info = {
                        "cnpj": "",
                        "razao_social": company_dir.name,
                        "uf": "SP",
                        "municipio": "",
                        "cnae_principal_codigo": "",
                        "cnae_principal_descricao": "",
                        "cnaes_secundarios": [],
                    }
            else:
                info = {
                    "cnpj": cnpj_inferido,
                    "razao_social": company_dir.name,
                    "uf": "SP",
                    "municipio": "",
                    "cnae_principal_codigo": "",
                    "cnae_principal_descricao": "",
                    "cnaes_secundarios": [],
                }
                avisos.append(
                    f"{company_dir.name}: cartão CNPJ ausente/ilegível; usando CNPJ inferido para atualização de certificado."
                )

        cert_senha = ""
        cert_senha_origem = ""
        cert_info = None
        if cert_file is not None and cert_dir is not None:
            cert_senha, cert_senha_origem, cert_info = _find_valid_cert_password(cert_dir, cert_file)

        if cert_info:
            cnpj_cert = _only_digits(cert_info.get("cnpj", ""))
            if _validate_cnpj(cnpj_cert):
                info["cnpj"] = cnpj_cert
                if not info.get("razao_social") or info.get("razao_social") == company_dir.name:
                    titular = str(cert_info.get("titular", "")).strip()
                    if titular:
                        info["razao_social"] = titular

        cnpj_final = _only_digits(info.get("cnpj", ""))
        if not _validate_cnpj(cnpj_final):
            avisos.append(
                f"{company_dir.name}: sem CNPJ identificável; certificado não pôde ser associado a um cliente."
            )
            continue
        info["cnpj"] = cnpj_final

        if cnpj_final in cnpjs_varredura:
            avisos.append(f"{company_dir.name}: CNPJ {cnpj_final} ja apareceu nesta varredura (pasta duplicada).")
            continue
        cnpjs_varredura.add(cnpj_final)

        candidatos.append({
            "selecionado": info["cnpj"] not in existentes,
            "ja_cadastrado": info["cnpj"] in existentes,
            "cnpj": info["cnpj"],
            "razao_social": info.get("razao_social", "") or company_dir.name,
            "uf": info.get("uf", "SP"),
            "municipio": info.get("municipio", ""),
            "cnae_principal_codigo": info.get("cnae_principal_codigo", ""),
            "cnae_principal_descricao": info.get("cnae_principal_descricao", ""),
            "cnaes_secundarios": info.get("cnaes_secundarios", []),
            "tp_amb": "1",
            "pasta_destino": str(company_dir),
            "fonte_pdf": fonte_pdf,
            "cert_encontrado": cert_file is not None,
            "cert_arquivo": str(cert_file) if cert_file else "",
            "cert_senha": cert_senha,
            "cert_senha_origem": cert_senha_origem,
        })

    return candidatos, avisos, empresas_root


@app.route("/api/clientes/importar/scan-upload", methods=["POST"])
@require_permission("clientes.import")
def scan_clients_from_uploaded_folder():
    files = request.files.getlist("files")
    rel_paths = request.form.getlist("rel_paths")

    if not files:
        return jsonify({"ok": False, "erro": "Nenhum arquivo enviado da pasta local."}), 400

    _cleanup_expired_cert_upload_scans()
    upload_dir = TMP_DIR / f"import_scan_{uuid.uuid4().hex[:12]}"
    upload_dir.mkdir(parents=True, exist_ok=True)

    saved_count = 0
    ignored_count = 0
    for idx, f in enumerate(files):
        rel_raw = rel_paths[idx] if idx < len(rel_paths) else (f.filename or "")
        rel_clean = str(rel_raw).replace("\\", "/")
        partes = [p for p in rel_clean.split("/") if p not in ("", ".", "..")]
        if not partes:
            ignored_count += 1
            continue

        if not _is_uploaded_cert_rel_path_allowed(partes):
            ignored_count += 1
            continue

        dest = upload_dir.joinpath(*partes)
        dest.parent.mkdir(parents=True, exist_ok=True)
        f.save(dest)
        saved_count += 1

    if saved_count == 0:
        shutil.rmtree(upload_dir, ignore_errors=True)
        return jsonify({
            "ok": False,
            "erro": "Nenhum arquivo válido recebido em 01 - Legalização/13 - CERTIFICADO DIGITAL.",
        }), 400

    candidatos, avisos, empresas_root = _scan_clients_from_base_dir(upload_dir)
    if ignored_count > 0:
        avisos.append(
            f"{ignored_count} arquivo(s) fora de 01 - Legalização/13 - CERTIFICADO DIGITAL foram ignorados."
        )
    return jsonify({
        "ok": True,
        "clientes": candidatos,
        "avisos": avisos,
        "base_utilizada": str(empresas_root),
        "origem": "local_upload",
    })


@app.route("/api/clientes/importar/aplicar", methods=["POST"])
@require_permission("clientes.import")
def apply_imported_clients():
    data = request.get_json(force=True) or {}
    itens = data.get("clientes", [])
    importar_certificados = bool(data.get("importar_certificados", True))
    atualizar_certificados_existentes = bool(data.get("atualizar_certificados_existentes", True))
    usar_subpasta = bool(data.get("usar_subpasta_destino", False))
    subpasta_destino = str(data.get("subpasta_destino", "")).strip()

    if usar_subpasta:
        # Normaliza para caminho relativo seguro (sem raiz e sem "..")
        partes = [p for p in re.split(r"[\\/]+", subpasta_destino) if p not in ("", ".", "..")]
        subpasta_destino = ("\\" if os.name == "nt" else "/").join(partes)

    if not isinstance(itens, list) or not itens:
        return jsonify({"ok": False, "erro": "Nenhum cliente informado para importacao."}), 400

    clientes = _load_clients()
    existentes = {c.get("cnpj") for c in clientes}
    vistos_lote: set[str] = set()
    criados = []
    ignorados = []
    cert_importados = 0
    cert_atualizados = 0
    cert_filiais_atualizadas = 0
    cert_falhas = []
    upload_scan_dirs: set[Path] = set()

    for item in itens:
        cnpj = _only_digits(item.get("cnpj", ""))
        scan_dir = _uploaded_cert_scan_dir(item.get("cert_arquivo", ""))
        if scan_dir is not None:
            upload_scan_dirs.add(scan_dir)
        if not _validate_cnpj(cnpj):
            ignorados.append({"cnpj": cnpj, "motivo": "CNPJ invalido"})
            continue
        if cnpj in vistos_lote:
            ignorados.append({"cnpj": cnpj, "motivo": "Duplicado no lote de importacao"})
            continue
        vistos_lote.add(cnpj)
        if cnpj in existentes:
            idx_exist = next((i for i, c in enumerate(clientes) if c.get("cnpj") == cnpj), None)
            if idx_exist is not None:
                clientes[idx_exist]["cnae_principal_codigo"] = str(item.get("cnae_principal_codigo", clientes[idx_exist].get("cnae_principal_codigo", ""))).strip()
                clientes[idx_exist]["cnae_principal_descricao"] = str(item.get("cnae_principal_descricao", clientes[idx_exist].get("cnae_principal_descricao", ""))).strip()
                cnaes_sec = item.get("cnaes_secundarios", clientes[idx_exist].get("cnaes_secundarios", []))
                clientes[idx_exist]["cnaes_secundarios"] = cnaes_sec if isinstance(cnaes_sec, list) else clientes[idx_exist].get("cnaes_secundarios", [])

            if atualizar_certificados_existentes and importar_certificados:
                cert_src = str(item.get("cert_arquivo", "")).strip()
                cert_senha_item = str(item.get("cert_senha", "")).strip()
                if cert_src:
                    if not cert_senha_item:
                        ignorados.append({"cnpj": cnpj, "motivo": "Certificado encontrado sem senha detectada"})
                        continue
                    cert_path_salvo, cert_erro = _import_cert_file_for_cnpj(cnpj, cert_src)
                    if cert_path_salvo:
                        info_cert = verificar_certificado(cert_path_salvo, cert_senha_item)
                        if not info_cert.get("ok"):
                            try:
                                Path(cert_path_salvo).unlink(missing_ok=True)
                            except OSError:
                                pass
                            cert_falhas.append({"cnpj": cnpj, "arquivo": cert_src, "erro": f"Senha inválida para o certificado: {info_cert.get('erro', 'erro desconhecido')}"})
                        else:
                            if idx_exist is not None:
                                try:
                                    cert_bytes = Path(cert_path_salvo).read_bytes()
                                except Exception as exc:
                                    cert_falhas.append({"cnpj": cnpj, "arquivo": cert_src, "erro": f"Falha ao ler certificado: {exc}"})
                                    cert_bytes = b""
                                if cert_bytes:
                                    ok_store, erro_store = _cert_store_save(cnpj, Path(cert_src).name, cert_bytes)
                                    if ok_store:
                                        clientes[idx_exist]["cert_path"] = None
                                        clientes[idx_exist]["cert_password_enc"] = _encrypt_cert_password(cert_senha_item)
                                        cert_atualizados += 1
                                        filiais, falhas_filiais = _propagate_certificate_to_branches(
                                            clientes=clientes,
                                            source_cnpj=cnpj,
                                            certificate_cnpj=str(info_cert.get("cnpj", "")),
                                            filename=Path(cert_src).name,
                                            cert_bytes=cert_bytes,
                                            password=cert_senha_item,
                                        )
                                        cert_filiais_atualizadas += filiais
                                        cert_atualizados += filiais
                                        cert_falhas.extend(falhas_filiais)
                                    else:
                                        cert_falhas.append({"cnpj": cnpj, "arquivo": cert_src, "erro": f"Falha ao gravar no banco: {erro_store}"})
                                try:
                                    Path(cert_path_salvo).unlink(missing_ok=True)
                                except OSError:
                                    pass
                    else:
                        cert_falhas.append({"cnpj": cnpj, "arquivo": cert_src, "erro": cert_erro or "Erro desconhecido"})
                else:
                    ignorados.append({"cnpj": cnpj, "motivo": "Ja cadastrado (sem certificado encontrado para atualizar)"})
            else:
                ignorados.append({"cnpj": cnpj, "motivo": "Ja cadastrado"})
            continue

        pasta_destino = str(item.get("pasta_destino", "")).strip()
        if usar_subpasta and subpasta_destino and pasta_destino:
            pasta_destino = str(Path(pasta_destino) / subpasta_destino)

        cert_path_salvo = None
        cert_password_enc = ""
        if importar_certificados:
            cert_src = str(item.get("cert_arquivo", "")).strip()
            cert_senha_item = str(item.get("cert_senha", "")).strip()
            if cert_src:
                if not cert_senha_item:
                    ignorados.append({"cnpj": cnpj, "motivo": "Certificado encontrado sem senha detectada"})
                    cert_src = ""
            if cert_src:
                cert_path_salvo, cert_erro = _import_cert_file_for_cnpj(cnpj, cert_src)
                if cert_path_salvo:
                    temp_cert_path = cert_path_salvo
                    info_cert = verificar_certificado(cert_path_salvo, cert_senha_item)
                    if not info_cert.get("ok"):
                        try:
                            Path(cert_path_salvo).unlink(missing_ok=True)
                        except OSError:
                            pass
                        cert_path_salvo = None
                        cert_falhas.append({"cnpj": cnpj, "arquivo": cert_src, "erro": f"Senha inválida para o certificado: {info_cert.get('erro', 'erro desconhecido')}"})
                    else:
                        try:
                            cert_bytes = Path(cert_path_salvo).read_bytes()
                        except Exception as exc:
                            cert_bytes = b""
                            cert_falhas.append({"cnpj": cnpj, "arquivo": cert_src, "erro": f"Falha ao ler certificado: {exc}"})
                        if cert_bytes:
                            ok_store, erro_store = _cert_store_save(cnpj, Path(cert_src).name, cert_bytes)
                            if ok_store:
                                cert_importados += 1
                                cert_password_enc = _encrypt_cert_password(cert_senha_item)
                                filiais, falhas_filiais = _propagate_certificate_to_branches(
                                    clientes=clientes,
                                    source_cnpj=cnpj,
                                    certificate_cnpj=str(info_cert.get("cnpj", "")),
                                    filename=Path(cert_src).name,
                                    cert_bytes=cert_bytes,
                                    password=cert_senha_item,
                                )
                                cert_filiais_atualizadas += filiais
                                cert_atualizados += filiais
                                cert_falhas.extend(falhas_filiais)
                                cert_path_salvo = None
                            else:
                                cert_falhas.append({"cnpj": cnpj, "arquivo": cert_src, "erro": f"Falha ao gravar no banco: {erro_store}"})
                        try:
                            Path(temp_cert_path).unlink(missing_ok=True)
                        except OSError:
                            pass
                        cert_path_salvo = None
                else:
                    cert_falhas.append({"cnpj": cnpj, "arquivo": cert_src, "erro": cert_erro or "Erro desconhecido"})

        novo = {
            "id": str(uuid.uuid4()),
            "cnpj": cnpj,
            "razao_social": str(item.get("razao_social", "")).strip(),
            "uf": str(item.get("uf", "SP")).upper()[:2] or "SP",
            "municipio": str(item.get("municipio", "")).strip(),
            "cnae_principal_codigo": str(item.get("cnae_principal_codigo", "")).strip(),
            "cnae_principal_descricao": str(item.get("cnae_principal_descricao", "")).strip(),
            "cnaes_secundarios": item.get("cnaes_secundarios", []) if isinstance(item.get("cnaes_secundarios", []), list) else [],
            "cert_path": None,
            "cert_password_enc": cert_password_enc,
            "sefaz_cooldown_until": "",
            "ult_nsu": "0",
            "tp_amb": str(item.get("tp_amb", "1")),
            "pasta_destino": pasta_destino,
            "ativo": True,
        }
        clientes.append(novo)
        existentes.add(cnpj)
        criados.append(novo)

    if criados or cert_atualizados > 0:
        _save_clients(clientes)

    for scan_dir in upload_scan_dirs:
        shutil.rmtree(scan_dir, ignore_errors=True)

    return jsonify({
        "ok": True,
        "criados": len(criados),
        "ignorados": ignorados,
        "cert_importados": cert_importados,
        "cert_atualizados": cert_atualizados,
        "cert_filiais_atualizadas": cert_filiais_atualizadas,
        "cert_falhas": cert_falhas,
        "cert_obs": "Certificados importados quando a senha foi detectada no nome do arquivo ou em arquivos TXT/DOC/DOCX na pasta do certificado; senha armazenada de forma criptografada.",
        "clientes": criados,
    })


# ── CNAEs do cliente ──────────────────────────────────────────────────────────

@app.route("/api/clientes/<cnpj>/cnaes", methods=["GET"])
@require_permission("clientes.read")
def get_client_cnaes(cnpj: str):
    """Retorna os CNAEs cadastrados para o cliente."""
    cnpj = _only_digits(cnpj)
    if not _validate_cnpj(cnpj):
        return jsonify({"ok": False, "erro": "CNPJ inválido."}), 400

    cliente = next((c for c in _load_clients() if c.get("cnpj") == cnpj), None)
    if not cliente:
        return jsonify({"ok": False, "erro": "Cliente não encontrado."}), 404

    return jsonify({
        "ok": True,
        "cnpj": cnpj,
        "razao_social": cliente.get("razao_social", ""),
        "cnae_principal_codigo": cliente.get("cnae_principal_codigo", ""),
        "cnae_principal_descricao": cliente.get("cnae_principal_descricao", ""),
        "cnaes_secundarios": cliente.get("cnaes_secundarios", []),
        "perfil": _infer_profile_from_cnaes(cliente),
    })


@app.route("/api/clientes/<cnpj>/cnaes", methods=["PUT"])
@require_permission("clientes.write")
def update_client_cnaes(cnpj: str):
    """Atualiza os CNAEs do cliente (manualmente ou via re-leitura do cartão CNPJ)."""
    cnpj = _only_digits(cnpj)
    if not _validate_cnpj(cnpj):
        return jsonify({"ok": False, "erro": "CNPJ inválido."}), 400

    clientes = _load_clients()
    idx = next((i for i, c in enumerate(clientes) if c.get("cnpj") == cnpj), None)
    if idx is None:
        return jsonify({"ok": False, "erro": "Cliente não encontrado."}), 404

    data = request.get_json(force=True) or {}

    # Atualização via payload JSON direto
    if "cnae_principal_codigo" in data or "cnae_principal_descricao" in data or "cnaes_secundarios" in data:
        if "cnae_principal_codigo" in data:
            clientes[idx]["cnae_principal_codigo"] = str(data["cnae_principal_codigo"]).strip()
        if "cnae_principal_descricao" in data:
            clientes[idx]["cnae_principal_descricao"] = str(data["cnae_principal_descricao"]).strip()
        if "cnaes_secundarios" in data and isinstance(data["cnaes_secundarios"], list):
            clientes[idx]["cnaes_secundarios"] = data["cnaes_secundarios"]
        _save_clients(clientes)
        return jsonify({"ok": True, "cliente": clientes[idx]})

    # Re-leitura a partir do PDF do cartão CNPJ informado no payload
    pdf_path_str = str(data.get("pdf_path", "")).strip()
    if pdf_path_str:
        pdf_path = Path(pdf_path_str)
        if not pdf_path.is_file():
            return jsonify({"ok": False, "erro": f"PDF não encontrado: {pdf_path_str}"}), 400
        try:
            text = _extract_text_from_pdf(pdf_path)
            info = _parse_cnpj_card_text(text, fallback_name=clientes[idx].get("razao_social", ""))
        except Exception as exc:
            return jsonify({"ok": False, "erro": f"Erro ao ler PDF: {exc}"}), 500

        if not info.get("cnae_principal_codigo") and not info.get("cnaes_secundarios"):
            return jsonify({
                "ok": False,
                "erro": "Nenhum CNAE encontrado no PDF. Verifique se é um Cartão CNPJ válido da Receita Federal.",
            }), 422

        clientes[idx]["cnae_principal_codigo"] = info.get("cnae_principal_codigo", "")
        clientes[idx]["cnae_principal_descricao"] = info.get("cnae_principal_descricao", "")
        clientes[idx]["cnaes_secundarios"] = info.get("cnaes_secundarios", [])
        _save_clients(clientes)
        return jsonify({
            "ok": True,
            "fonte": "pdf",
            "pdf_lido": str(pdf_path),
            "cliente": clientes[idx],
        })

    return jsonify({"ok": False, "erro": "Informe 'pdf_path' ou os campos de CNAE no payload."}), 400


@app.route("/api/clientes/<cnpj>/cnaes/scan-pasta", methods=["POST"])
@require_permission("clientes.import")
def scan_cnaes_from_pasta(cnpj: str):
    """Varre a pasta_destino do cliente buscando o cartão CNPJ em PDF e extrai os CNAEs."""
    cnpj = _only_digits(cnpj)
    if not _validate_cnpj(cnpj):
        return jsonify({"ok": False, "erro": "CNPJ inválido."}), 400

    clientes = _load_clients()
    idx = next((i for i, c in enumerate(clientes) if c.get("cnpj") == cnpj), None)
    if idx is None:
        return jsonify({"ok": False, "erro": "Cliente não encontrado."}), 404

    pasta = clientes[idx].get("pasta_destino", "")
    if not pasta or not Path(pasta).is_dir():
        return jsonify({"ok": False, "erro": "pasta_destino não configurada ou inexistente."}), 400

    company_dir = Path(pasta)
    card_dir = _find_card_folder(company_dir)
    if card_dir is None:
        return jsonify({"ok": False, "erro": "Pasta de Cartão CNPJ não encontrada dentro de pasta_destino."}), 404

    pdfs = sorted(card_dir.rglob("*.pdf")) + sorted(card_dir.rglob("*.PDF"))
    if not pdfs:
        return jsonify({"ok": False, "erro": f"Nenhum PDF encontrado em {card_dir}."}), 404

    try:
        text = _extract_text_from_pdf(pdfs[0])
        info = _parse_cnpj_card_text(text, fallback_name=clientes[idx].get("razao_social", ""))
    except Exception as exc:
        return jsonify({"ok": False, "erro": f"Erro ao ler PDF: {exc}"}), 500

    if not info.get("cnae_principal_codigo") and not info.get("cnaes_secundarios"):
        return jsonify({
            "ok": False,
            "erro": "Nenhum CNAE encontrado no PDF. Verifique se o arquivo é um Cartão CNPJ válido.",
        }), 422

    clientes[idx]["cnae_principal_codigo"] = info.get("cnae_principal_codigo", "")
    clientes[idx]["cnae_principal_descricao"] = info.get("cnae_principal_descricao", "")
    clientes[idx]["cnaes_secundarios"] = info.get("cnaes_secundarios", [])
    _save_clients(clientes)

    return jsonify({
        "ok": True,
        "fonte": "pdf",
        "pdf_lido": str(pdfs[0]),
        "cnae_principal_codigo": info.get("cnae_principal_codigo", ""),
        "cnae_principal_descricao": info.get("cnae_principal_descricao", ""),
        "cnaes_secundarios": info.get("cnaes_secundarios", []),
        "perfil": _infer_profile_from_cnaes(clientes[idx]),
    })


# ── diagnóstico de extração de PDF ───────────────────────────────────────────

@app.route("/api/debug/pdf-cnae", methods=["POST"])
@require_permission("clientes.read")
def debug_pdf_cnae():
    """Diagnóstico: extrai texto bruto e CNAEs de um PDF informado."""
    data = request.get_json(force=True) or {}
    pdf_path = str(data.get("pdf_path", "")).strip()
    if not pdf_path:
        return jsonify({"ok": False, "erro": "Informe pdf_path."}), 400

    p = Path(pdf_path)
    if not p.is_file():
        return jsonify({"ok": False, "erro": f"Arquivo não encontrado: {pdf_path}"}), 404

    try:
        text = _extract_text_from_pdf(p)
    except Exception as exc:
        return jsonify({"ok": False, "erro": str(exc)}), 500

    info = _parse_cnpj_card_text(text, fallback_name=p.stem)
    return jsonify({
        "ok": True,
        "texto_extraido": text[:3000],
        "texto_chars": len(text),
        "cnpj": info.get("cnpj", ""),
        "razao_social": info.get("razao_social", ""),
        "uf": info.get("uf", ""),
        "cnae_principal_codigo": info.get("cnae_principal_codigo", ""),
        "cnae_principal_descricao": info.get("cnae_principal_descricao", ""),
        "cnaes_secundarios": info.get("cnaes_secundarios", []),
    })


# ── listar status de certificados ─────────────────────────────────────────────

@app.route("/api/certificados/status", methods=["GET"])
@require_permission("certificados.manage")
def listar_status_certificados():
    """Lista todos os certificados com seu status"""
    clientes = _load_clients()
    
    resultado = []
    for c in clientes:
        cnpj = c.get("cnpj", "")
        if not _validate_cnpj(cnpj):
            continue

        cert_status = _build_cert_status(cnpj, str(c.get("cert_password_enc", "")))

        resultado.append({
            "cnpj": cnpj,
            "razao_social": c.get("razao_social", ""),
            "ativo": c.get("ativo", True),
            "tem_certificado": bool(cert_status.get("tem_certificado")),
            "tem_senha_enc": bool(cert_status.get("tem_senha_enc")),
            "cert_status": cert_status.get("cert_status", "sem_certificado"),
            "cert_expirado": bool(cert_status.get("cert_expirado")),
            "cert_senha_invalida": bool(cert_status.get("cert_senha_invalida")),
            "cert_valido_ate": cert_status.get("cert_valido_ate", ""),
            "cert_erro": cert_status.get("cert_erro", ""),
            "cert_path": c.get("cert_path"),
        })
    
    return jsonify({"ok": True, "certificados": resultado})


# ── upload de certificado ─────────────────────────────────────────────────────

@app.route("/api/clientes/<cnpj>/cert", methods=["POST"])
@require_permission("certificados.manage")
def upload_cert(cnpj: str):
    cnpj = re.sub(r"\D", "", cnpj)
    if not _validate_cnpj(cnpj):
        return jsonify({"ok": False, "erro": "CNPJ inválido."}), 400

    clientes = _load_clients()
    idx = next((i for i, c in enumerate(clientes) if c["cnpj"] == cnpj), None)
    if idx is None:
        return jsonify({"ok": False, "erro": "Cliente não encontrado."}), 404

    if "cert" not in request.files:
        return jsonify({"ok": False, "erro": "Arquivo de certificado não enviado."}), 400

    f = request.files["cert"]
    filename = f.filename or ""
    if not filename.lower().endswith((".pfx", ".p12")):
        return jsonify({"ok": False, "erro": "Apenas arquivos .pfx ou .p12 são aceitos."}), 400

    # Salva em certs/{cnpj}/cert.pfx (nome fixo por segurança)
    cert_dir = CERTS_DIR / cnpj
    cert_dir.mkdir(parents=True, exist_ok=True)
    # Permissões restritivas no diretório (somente dono lê/escreve/executa)
    try:
        os.chmod(cert_dir, 0o700)
    except OSError:
        pass

    cert_path = cert_dir / "cert.pfx"
    f.save(str(cert_path))
    # Permissões restritivas no arquivo (somente dono lê/escreve)
    try:
        os.chmod(cert_path, 0o600)
    except OSError:
        pass

    # Verificar certificado antes de aceitar
    senha = request.form.get("senha", "")
    info  = verificar_certificado(str(cert_path), senha)
    if not info["ok"]:
        cert_path.unlink(missing_ok=True)
        return jsonify({"ok": False, "erro": f"Certificado inválido: {info['erro']}"}), 400
    cnpj_cert = _only_digits(info.get("cnpj", ""))
    if cnpj_cert and cnpj_cert != cnpj:
        cert_path.unlink(missing_ok=True)
        return jsonify({
            "ok": False,
            "erro": "O CNPJ do certificado não corresponde ao cliente selecionado.",
        }), 400

    # Persiste o certificado no banco de dados (criptografado).
    try:
        cert_bytes = cert_path.read_bytes()
    except Exception as exc:
        cert_path.unlink(missing_ok=True)
        return jsonify({"ok": False, "erro": f"Falha ao ler certificado para persistencia: {exc}"}), 500

    ok_store, erro_store = _cert_store_save(cnpj, Path(filename).name, cert_bytes)
    if not ok_store:
        cert_path.unlink(missing_ok=True)
        return jsonify({"ok": False, "erro": f"Falha ao gravar certificado no banco: {erro_store}"}), 500

    # Mantemos apenas senha criptografada no JSON; caminho fisico deixa de ser usado.
    clientes[idx]["cert_path"] = None
    clientes[idx]["cert_password_enc"] = _encrypt_cert_password(str(senha))
    _save_clients(clientes)

    # Remove copia local para evitar dependencia de caminho no servidor.
    cert_path.unlink(missing_ok=True)

    return jsonify({
        "ok":      True,
        "titular": info.get("titular"),
        "cnpj_cert": info.get("cnpj"),
        "valido_ate": info.get("valido_ate"),
        "expirado":   info.get("expirado"),
    })


@app.route("/api/clientes/<cnpj>/cert", methods=["DELETE"])
@require_permission("certificados.manage")
def delete_cert(cnpj: str):
    cnpj = re.sub(r"\D", "", cnpj)
    clientes = _load_clients()
    idx = next((i for i, c in enumerate(clientes) if c["cnpj"] == cnpj), None)
    if idx is None:
        return jsonify({"ok": False, "erro": "Cliente não encontrado."}), 404

    cert_path = clientes[idx].get("cert_path")
    if cert_path:
        try:
            Path(cert_path).unlink(missing_ok=True)
        except OSError:
            pass
    _cert_store_delete(cnpj)
    clientes[idx]["cert_path"] = None
    clientes[idx]["cert_password_enc"] = ""
    _save_clients(clientes)
    return jsonify({"ok": True})


@app.route("/api/certificados/migrar-banco", methods=["POST"])
@require_permission("certificados.manage")
def migrate_certificados_para_banco():
    if not _ensure_cert_store_table():
        return jsonify({"ok": False, "erro": "Banco de dados nao configurado/disponivel para migracao."}), 500

    result = _migrate_existing_valid_certs_to_db()
    return jsonify(result)


# ── baixar NF-e do SEFAZ ──────────────────────────────────────────────────────

@app.route("/api/clientes/<cnpj>/baixar", methods=["POST"])
@require_permission("sefaz.download")
def baixar_xml(cnpj: str):
    cnpj = re.sub(r"\D", "", cnpj)
    if not _validate_cnpj(cnpj):
        return jsonify({"ok": False, "erro": "CNPJ inválido."}), 400

    clientes = _load_clients()
    idx = next((i for i, c in enumerate(clientes) if c["cnpj"] == cnpj), None)
    if idx is None:
        return jsonify({"ok": False, "erro": "Cliente não encontrado."}), 404

    cliente = clientes[idx]

    base_path, base_err = _configured_download_base_path()
    if base_path is None:
        return jsonify({"ok": False, "erro": base_err}), 400

    # Evita novas consultas durante janela de cooldown (cStat 656).
    em_cooldown, cooldown_until_dt, cooldown_restante = _get_cliente_cooldown_state(cliente)
    if em_cooldown:
        cooldown_until_iso = cooldown_until_dt.replace(microsecond=0).isoformat() + "Z"
        return jsonify({
            "ok": False,
            "cooldown": True,
            "cooldown_until": cooldown_until_iso,
            "cooldown_remaining_minutes": cooldown_restante,
            "notas_baixadas": 0,
            "ult_nsu": cliente.get("ult_nsu", "0"),
            "erros": [
                (
                    "Consulta temporariamente bloqueada para este CNPJ (SEFAZ cStat=656 recente). "
                    f"Tente novamente em aproximadamente {cooldown_restante} minuto(s)."
                )
            ],
            "avisos": [
                f"Cooldown ativo ate {cooldown_until_iso}.",
            ],
            "arquivos": [],
        }), 429

    if not _cert_store_has(cnpj):
        return jsonify({"ok": False, "erro": "Certificado digital não cadastrado no banco para este cliente."}), 400

    data     = request.get_json(force=True)
    senha    = str(data.get("cert_senha", "")).strip()
    if not senha:
        senha = _decrypt_cert_password(str(cliente.get("cert_password_enc", "")))
    if not senha:
        return jsonify({"ok": False, "erro": "Senha do certificado não informada e não cadastrada para este cliente."}), 400
    mes_ano  = data.get("mes_ano", "").strip()   # "YYYY-MM" ou ""
    ult_nsu  = _resolve_month_scan_nsu(cliente, mes_ano) if mes_ano else cliente.get("ult_nsu", "0")
    tp_amb   = cliente.get("tp_amb", "1")

    # Pasta de destino usa estrutura global: pasta_base/CNPJ/YYYY-MM
    pasta = base_path / _only_digits(cnpj)
    if mes_ano:
        pasta = pasta / str(mes_ano).strip()
    pasta.mkdir(parents=True, exist_ok=True)
    pasta_nfe = pasta / "nfe" if mes_ano else pasta
    pasta_nfe.mkdir(parents=True, exist_ok=True)

    pfx_runtime_path, pfx_erro = _materialize_cert_path_from_db(cnpj)
    if not pfx_runtime_path:
        return jsonify({"ok": False, "erro": f"Falha ao carregar certificado do banco: {pfx_erro or 'erro desconhecido'}"}), 500

    result = baixar_nfes(
        cnpj=cnpj,
        uf=cliente.get("uf", "SP"),
        pfx_path=pfx_runtime_path,
        pfx_password=senha,
        output_dir=str(pasta),
        ult_nsu=ult_nsu,
        tp_amb=tp_amb,
        mes_ano=mes_ano,
        organizar_por_mes_emissao=True,
    )

    notas_exec = int(result.get("notas_baixadas") or 0)
    arquivos_exec = result.get("arquivos", []) or []
    arquivos_confirmados = _count_existing_files(arquivos_exec)
    pasta_destino_existe = pasta_nfe.exists()
    xmls_na_pasta = _count_xml_files_shallow(pasta_nfe)

    result["pasta_destino"] = str(pasta_nfe)
    result["pasta_destino_exists"] = bool(pasta_destino_existe)
    result["arquivos_confirmados"] = int(arquivos_confirmados)
    result["xmls_na_pasta"] = int(xmls_na_pasta)

    if notas_exec > 0 and arquivos_confirmados == 0:
        result["ok"] = False
        erros_result = list(result.get("erros") or [])
        erros_result.append(
            "Inconsistencia detectada: o SEFAZ retornou NF-e, mas nenhum XML foi confirmado na pasta destino desta execução."
        )
        result["erros"] = erros_result

    alterou_cliente = False

    # Persistir janela de cooldown quando SEFAZ retorna 656.
    if result.get("cooldown"):
        cooldown_until_iso, cooldown_minutes = _set_cliente_cooldown(cliente, _sefaz_cooldown_minutes())
        result["cooldown_until"] = cooldown_until_iso
        result["cooldown_remaining_minutes"] = cooldown_minutes
        alterou_cliente = True
    else:
        # Se houve consulta normal, limpa cooldown vencido/antigo.
        if cliente.get("sefaz_cooldown_until"):
            _clear_cliente_cooldown(cliente)
            alterou_cliente = True

    # Sempre atualiza NSU para permitir continuidade automática.
    if result.get("ult_nsu"):
        novo_ult_nsu = _normalizar_nsu(result["ult_nsu"])
        if _normalizar_nsu(cliente.get("ult_nsu", "0")) != novo_ult_nsu:
            clientes[idx]["ult_nsu"] = novo_ult_nsu
            alterou_cliente = True

    # No modo mensal, salva cursor para retomada sem reiniciar em NSU 0.
    if mes_ano and result.get("ult_nsu"):
        cliente["month_scan_state"] = _build_month_scan_state(mes_ano, result["ult_nsu"])
        alterou_cliente = True
        if result.get("scan_completo") and not result.get("cooldown"):
            cliente["month_scan_state"] = {}
            alterou_cliente = True

    if alterou_cliente:
        _save_clients(clientes)

    _append_download_trace("baixar_xml", {
        "cnpj": cnpj,
        "mes_ano": mes_ano,
        "pasta_destino": str(pasta_nfe),
        "pasta_destino_exists": bool(pasta_destino_existe),
        "notas_baixadas": int(notas_exec),
        "arquivos_confirmados": int(arquivos_confirmados),
        "xmls_na_pasta": int(xmls_na_pasta),
        "ok": bool(result.get("ok")),
        "cooldown": bool(result.get("cooldown")),
        "ult_nsu": str(result.get("ult_nsu", "")),
        "erros": list(result.get("erros") or []),
    })

    return jsonify(result)


@app.route("/api/clientes/baixar-lote", methods=["POST"])
@require_permission("sefaz.download")
def baixar_xml_lote():
    data = request.get_json(force=True) or {}
    base_path, base_err = _configured_download_base_path()
    if base_path is None:
        return jsonify({
            "ok": False,
            "erro": base_err,
            "processados": 0,
            "ignorados": [],
            "resultados": [],
        }), 400

    senha_lote = str(data.get("cert_senha", "")).strip()
    mes_ano    = str(data.get("mes_ano", "")).strip()   # "YYYY-MM" ou ""
    escopo     = str(data.get("escopo", "todos")).strip().lower() or "todos"
    clientes_cnpj = data.get("clientes_cnpj", [])
    if not isinstance(clientes_cnpj, list):
        clientes_cnpj = []
    clientes_cnpj = [_only_digits(c) for c in clientes_cnpj if _only_digits(c)]

    apenas_ativos = bool(data.get("apenas_ativos", True))
    clientes = _load_clients()

    alvo_idx: list[int] = []
    ignorados: list[dict] = []
    if escopo == "selecionados":
        if not clientes_cnpj:
            return jsonify({
                "ok": False,
                "erro": "Nenhum cliente selecionado para o lote.",
                "processados": 0,
                "ignorados": [],
                "resultados": [],
            }), 400

        selecionados = set(clientes_cnpj)
        encontrados: set[str] = set()
        for idx, c in enumerate(clientes):
            cnpj_cli = _only_digits(c.get("cnpj", ""))
            if cnpj_cli and cnpj_cli in selecionados:
                alvo_idx.append(idx)
                encontrados.add(cnpj_cli)

        faltantes = sorted(selecionados - encontrados)
        for cnpj_faltante in faltantes:
            ignorados.append({"cnpj": cnpj_faltante, "motivo": "cliente_nao_encontrado"})
    else:
        alvo_idx = list(range(len(clientes)))

    elegiveis_idx: list[int] = []
    for idx in alvo_idx:
        c = clientes[idx]
        cnpj_cli = _only_digits(c.get("cnpj", ""))
        if not cnpj_cli or not _cert_store_has(cnpj_cli):
            ignorados.append({"cnpj": c.get("cnpj"), "motivo": "sem_certificado"})
            continue
        if apenas_ativos and c.get("ativo") is False:
            ignorados.append({"cnpj": c.get("cnpj"), "motivo": "cliente_inativo"})
            continue
        elegiveis_idx.append(idx)

    if not elegiveis_idx:
        return jsonify({
            "ok": False,
            "erro": "Nenhum cliente elegível para download em lote.",
            "processados": 0,
            "ignorados": ignorados,
            "resultados": [],
        }), 400

    resultados: list[dict] = []
    total_notas = 0
    sucessos = 0
    falhas = 0
    cooldowns = 0
    motivo_counts: dict[str, int] = {}

    for idx in elegiveis_idx:
        cliente = clientes[idx]
        cnpj = cliente.get("cnpj", "")

        em_cooldown, cooldown_until_dt, cooldown_restante = _get_cliente_cooldown_state(cliente)
        if em_cooldown:
            pasta_cooldown = base_path / _only_digits(cnpj)
            if mes_ano:
                pasta_cooldown = pasta_cooldown / str(mes_ano).strip()
            pasta_cooldown_nfe = pasta_cooldown / "nfe" if mes_ano else pasta_cooldown
            pasta_cooldown_nfe.mkdir(parents=True, exist_ok=True)

            cooldowns += 1
            motivo_counts["cooldown"] = motivo_counts.get("cooldown", 0) + 1
            cooldown_until_iso = cooldown_until_dt.replace(microsecond=0).isoformat() + "Z"
            resultados.append({
                "cnpj": cnpj,
                "razao_social": cliente.get("razao_social", ""),
                "pasta_destino": str(pasta_cooldown_nfe),
                "pasta_destino_exists": pasta_cooldown_nfe.exists(),
                "ok": False,
                "cooldown": True,
                "cooldown_until": cooldown_until_iso,
                "cooldown_remaining_minutes": cooldown_restante,
                "notas_baixadas": 0,
                "ult_nsu": cliente.get("ult_nsu", "0"),
                "erros": [f"Cooldown ativo para este CNPJ. Tente novamente em aproximadamente {cooldown_restante} minuto(s)."],
                "avisos": [f"Cooldown ativo ate {cooldown_until_iso}."],
                "arquivos": [],
            })
            _append_download_trace("baixar_lote", {
                "cnpj": cnpj,
                "razao_social": cliente.get("razao_social", ""),
                "mes_ano": mes_ano,
                "pasta_destino": str(pasta_cooldown_nfe),
                "ok": False,
                "cooldown": True,
                "notas_baixadas": 0,
                "arquivos_confirmados": 0,
                "xmls_na_pasta": _count_xml_files_shallow(pasta_cooldown_nfe),
                "erros": [f"Cooldown ativo para este CNPJ. Tente novamente em aproximadamente {cooldown_restante} minuto(s)."],
            })
            continue

        pasta = base_path / _only_digits(cnpj)
        if mes_ano:
            pasta = pasta / str(mes_ano).strip()
        pasta.mkdir(parents=True, exist_ok=True)
        pasta_nfe = pasta / "nfe" if mes_ano else pasta
        pasta_nfe.mkdir(parents=True, exist_ok=True)

        senha_cliente = senha_lote or _decrypt_cert_password(str(cliente.get("cert_password_enc", "")))
        if not senha_cliente:
            falhas += 1
            motivo_counts["senha"] = motivo_counts.get("senha", 0) + 1
            resultados.append({
                "cnpj": cnpj,
                "razao_social": cliente.get("razao_social", ""),
                "pasta_destino": str(pasta_nfe),
                "pasta_destino_exists": pasta_nfe.exists(),
                "ok": False,
                "cooldown": False,
                "notas_baixadas": 0,
                "ult_nsu": cliente.get("ult_nsu", "0"),
                "erros": ["Senha do certificado nao cadastrada para este cliente."],
                "avisos": [],
                "arquivos": [],
            })
            _append_download_trace("baixar_lote", {
                "cnpj": cnpj,
                "razao_social": cliente.get("razao_social", ""),
                "mes_ano": mes_ano,
                "pasta_destino": str(pasta_nfe),
                "ok": False,
                "cooldown": False,
                "notas_baixadas": 0,
                "arquivos_confirmados": 0,
                "xmls_na_pasta": _count_xml_files_shallow(pasta_nfe),
                "erros": ["Senha do certificado nao cadastrada para este cliente."],
            })
            continue

        ult_nsu_base = _resolve_month_scan_nsu(cliente, mes_ano) if mes_ano else cliente.get("ult_nsu", "0")

        pfx_runtime_path, pfx_erro = _materialize_cert_path_from_db(cnpj)
        if not pfx_runtime_path:
            falhas += 1
            motivo_counts["certificado"] = motivo_counts.get("certificado", 0) + 1
            resultados.append({
                "cnpj": cnpj,
                "razao_social": cliente.get("razao_social", ""),
                "pasta_destino": str(pasta_nfe),
                "pasta_destino_exists": pasta_nfe.exists(),
                "ok": False,
                "cooldown": False,
                "notas_baixadas": 0,
                "ult_nsu": cliente.get("ult_nsu", "0"),
                "erros": [f"Certificado indisponivel no banco: {pfx_erro or 'erro desconhecido'}"],
                "avisos": [],
                "arquivos": [],
            })
            _append_download_trace("baixar_lote", {
                "cnpj": cnpj,
                "razao_social": cliente.get("razao_social", ""),
                "mes_ano": mes_ano,
                "pasta_destino": str(pasta_nfe),
                "ok": False,
                "cooldown": False,
                "notas_baixadas": 0,
                "arquivos_confirmados": 0,
                "xmls_na_pasta": _count_xml_files_shallow(pasta_nfe),
                "erros": [f"Certificado indisponivel no banco: {pfx_erro or 'erro desconhecido'}"],
            })
            continue

        result = baixar_nfes(
            cnpj=cnpj,
            uf=cliente.get("uf", "SP"),
            pfx_path=pfx_runtime_path,
            pfx_password=senha_cliente,
            output_dir=str(pasta),
            ult_nsu=ult_nsu_base,
            tp_amb=cliente.get("tp_amb", "1"),
            mes_ano=mes_ano,
            organizar_por_mes_emissao=not bool(mes_ano),
        )

        notas = int(result.get("notas_baixadas") or 0)
        total_notas += notas

        arquivos_exec = result.get("arquivos", []) or []
        arquivos_confirmados = _count_existing_files(arquivos_exec)
        pasta_destino_existe = pasta_nfe.exists()
        xmls_na_pasta = _count_xml_files_shallow(pasta_nfe)

        if notas > 0 and arquivos_confirmados == 0:
            erros_exec = list(result.get("erros") or [])
            erros_exec.append(
                "Inconsistencia detectada: o SEFAZ retornou NF-e, mas nenhum XML foi confirmado na pasta destino desta execução."
            )
            result["erros"] = erros_exec
            result["ok"] = False

        if result.get("cooldown"):
            cooldown_until_iso, cooldown_minutes = _set_cliente_cooldown(cliente, _sefaz_cooldown_minutes())
            result["cooldown_until"] = cooldown_until_iso
            result["cooldown_remaining_minutes"] = cooldown_minutes
        else:
            if cliente.get("sefaz_cooldown_until"):
                _clear_cliente_cooldown(cliente)

        if result.get("ult_nsu"):
            novo_ult_nsu = _normalizar_nsu(result["ult_nsu"])
            if _normalizar_nsu(cliente.get("ult_nsu", "0")) != novo_ult_nsu:
                clientes[idx]["ult_nsu"] = novo_ult_nsu

        if mes_ano and result.get("ult_nsu"):
            cliente["month_scan_state"] = _build_month_scan_state(mes_ano, result["ult_nsu"])
            if result.get("scan_completo") and not result.get("cooldown"):
                cliente["month_scan_state"] = {}

        ok_cliente = bool(result.get("ok"))
        if bool(result.get("cooldown")):
            cooldowns += 1
            motivo_counts["cooldown"] = motivo_counts.get("cooldown", 0) + 1
        elif ok_cliente:
            sucessos += 1
        else:
            falhas += 1
            motivo_counts[_lote_motivo_key(result)] = motivo_counts.get(_lote_motivo_key(result), 0) + 1

        resultados.append({
            "cnpj": cnpj,
            "razao_social": cliente.get("razao_social", ""),
            "pasta_destino": str(pasta_nfe),
            "pasta_destino_exists": bool(pasta_destino_existe),
            "ok": ok_cliente,
            "cooldown": bool(result.get("cooldown")),
            "cooldown_until": result.get("cooldown_until", ""),
            "cooldown_remaining_minutes": int(result.get("cooldown_remaining_minutes") or 0),
            "notas_baixadas": notas,
            "arquivos_confirmados": int(arquivos_confirmados),
            "xmls_na_pasta": int(xmls_na_pasta),
            "ult_nsu": result.get("ult_nsu", cliente.get("ult_nsu", "0")),
            "erros": result.get("erros", []) or [],
            "avisos": result.get("avisos", []) or [],
            "arquivos": result.get("arquivos", []) or [],
        })
        _append_download_trace("baixar_lote", {
            "cnpj": cnpj,
            "razao_social": cliente.get("razao_social", ""),
            "mes_ano": mes_ano,
            "pasta_destino": str(pasta_nfe),
            "pasta_destino_exists": bool(pasta_destino_existe),
            "ok": bool(ok_cliente),
            "cooldown": bool(result.get("cooldown")),
            "notas_baixadas": int(notas),
            "arquivos_confirmados": int(arquivos_confirmados),
            "xmls_na_pasta": int(xmls_na_pasta),
            "ult_nsu": str(result.get("ult_nsu", cliente.get("ult_nsu", "0"))),
            "erros": list(result.get("erros") or []),
        })

    _save_clients(clientes)

    return jsonify({
        "ok": falhas == 0,
        "processados": len(elegiveis_idx),
        "sucessos": sucessos,
        "falhas": falhas,
        "cooldowns": cooldowns,
        "motivos": motivo_counts,
        "total_notas_baixadas": total_notas,
        "ignorados": ignorados,
        "resultados": resultados,
    })


@app.route("/api/clientes/baixar-lote/iniciar", methods=["POST"])
@require_permission("sefaz.download")
def baixar_xml_lote_iniciar():
    data = request.get_json(force=True) or {}
    job_id = uuid.uuid4().hex
    now_iso = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"

    job = {
        "id": job_id,
        "status": "running",
        "ok": False,
        "erro": "",
        "started_at": now_iso,
        "finished_at": "",
        "percentual": 0,
        "processados": 0,
        "total_clientes": 0,
        "sucessos": 0,
        "falhas": 0,
        "cooldowns": 0,
        "total_notas_baixadas": 0,
        "cliente_atual": None,
        "ignorados": [],
        "resultados": [],
    }

    with _lote_jobs_lock:
        _lote_jobs[job_id] = job
        _lote_job_write(job_id, job)

    worker = threading.Thread(
        target=_run_baixar_xml_lote_job,
        args=(job_id, data),
        daemon=True,
    )
    worker.start()

    return jsonify({"ok": True, "job_id": job_id})


@app.route("/api/clientes/baixar-lote/status/<job_id>", methods=["GET"])
@require_permission("sefaz.download")
def baixar_xml_lote_status(job_id: str):
    job = _lote_job_get(job_id)
    if not job:
        return jsonify({"ok": False, "erro": "Lote não encontrado."}), 404
    return jsonify({"ok": True, "job": job})


# ── limpar XMLs de saída ──────────────────────────────────────────────────────
@app.route("/api/clientes/<cnpj>/limpar-xmls-saida", methods=["POST"])
@require_permission("sefaz.download")
def limpar_xmls_saida(cnpj: str):
    """Remove XMLs de SAÍDA (cliente como emitente) do diretório do cliente."""
    cnpj = _only_digits(cnpj)
    
    if not cnpj:
        return jsonify({"ok": False, "message": "CNPJ inválido."}), 400
    
    # Localiza diretório do cliente
    clientes = _load_clients()
    cliente = next((c for c in clientes if _only_digits(c.get("cnpj", "")) == cnpj), None)
    
    if not cliente:
        return jsonify({"ok": False, "message": "Cliente não encontrado."}), 404
    
    xml_dir = Path(cliente.get("pasta_xml", ""))
    if not xml_dir.exists():
        return jsonify({"ok": False, "message": "Pasta de XMLs não encontrada."}), 404
    
    # Limpa XMLs saída
    result = _limpar_xmls_saida(str(xml_dir), cnpj)
    
    return jsonify({
        "ok": True,
        "message": f"Removidos {result['removidos']} XMLs de saída. {result['mantidos']} XMLs de entrada mantidos.",
        "removidos": result["removidos"],
        "mantidos": result["mantidos"],
        "erros": result["erros"],
    })


# ── pick-folder (seletor nativo de pasta) ────────────────────────────────────

# Diretórios usados como atalho no navegador de pastas (cross-platform).
_SHORTCUT_DIRS = (
    "/mnt",
    "/media",
    "/Volumes",
    "/opt",
    "/srv",
    "/data",
    "/home",
    "/root",
    "/Users",
)


def _folder_suggestions() -> list:
    """Pastas existentes no servidor para atalho no navegador de pastas.

    Inclui pontos de montagem de rede (cifs/smbfs/nfs) para que o usuário
    encontre rapidamente os volumes da rede local onde ficam os XMLs.
    """
    candidates: list[str] = list(_SHORTCUT_DIRS)

    try:
        candidates.append(str(Path.home()))
    except Exception:
        pass

    # Subpastas de diretórios de montagem (ex.: /mnt/sjudas-onedrive)
    for parent in ("/mnt", "/media", "/Volumes"):
        try:
            candidates.extend(str(child) for child in Path(parent).iterdir() if child.is_dir())
        except OSError:
            continue

    # Pontos de montagem de rede ativos (Linux)
    try:
        with open("/proc/mounts", "r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 3 and parts[1].startswith("/") and parts[2] in {
                    "cifs", "smbfs", "smb3", "nfs", "nfs4", "fuse.sshfs", "davfs",
                }:
                    candidates.append(parts[1])
    except OSError:
        pass

    seen: set[str] = set()
    out: list[dict] = []
    for path in candidates:
        if not path or path in seen:
            continue
        seen.add(path)
        try:
            resolved = Path(path)
            if not resolved.is_dir():
                continue
            out.append({"path": str(resolved), "label": resolved.name or str(resolved)})
        except OSError:
            continue
    return out


@app.route("/api/utils/list-folders", methods=["POST"])
def list_folders():
    data = request.get_json(force=True) or {}
    raw_path = str(data.get("path", "")).strip()

    base_path = Path(raw_path).expanduser() if raw_path else Path("/")
    try:
        current = base_path.resolve(strict=True)
    except FileNotFoundError:
        return jsonify({
            "ok": False,
            "erro": f"Pasta nao encontrada no servidor: {raw_path}",
            "suggestions": _folder_suggestions(),
        }), 400
    except OSError as exc:
        return jsonify({
            "ok": False,
            "erro": str(exc),
            "suggestions": _folder_suggestions(),
        }), 400

    if not current.is_dir():
        return jsonify({
            "ok": False,
            "erro": f"Caminho nao e uma pasta: {current}",
            "suggestions": _folder_suggestions(),
        }), 400

    try:
        dirs = [
            {"name": child.name, "path": str(child)}
            for child in sorted(current.iterdir(), key=lambda item: _norm_text(item.name))
            if child.is_dir()
        ]
    except PermissionError:
        return jsonify({
            "ok": False,
            "erro": f"Sem permissao para acessar: {current}",
            "suggestions": _folder_suggestions(),
        }), 403
    except OSError as exc:
        return jsonify({
            "ok": False,
            "erro": str(exc),
            "suggestions": _folder_suggestions(),
        }), 400

    parent_path = "" if current == current.parent else str(current.parent)
    return jsonify({
        "ok": True,
        "current_path": str(current),
        "parent_path": parent_path,
        "dirs": dirs,
        "suggestions": _folder_suggestions(),
    })

@app.route("/api/utils/pick-folder", methods=["POST"])
@require_permission("util.pick_folder")
def pick_folder():
    """Seletor de pasta nativo do servidor.

    Em maquinas com interface grafica (macOS, Windows, Linux desktop) abre o
    dialogo nativo do sistema. Em servidores headless (VPS) nao existe dialogo
    nativo, entao a resposta orienta o uso do navegador de pastas web, que
    funciona em qualquer sistema operacional.
    """
    import subprocess
    import sys

    data = request.get_json(force=True) or {}
    initial_path = str(data.get("path", "")).strip()

    def _resposta_headless(motivo: str):
        return jsonify({
            "ok": False,
            "headless": True,
            "erro": motivo,
            "suggestions": _folder_suggestions(),
        })

    try:
        if sys.platform == "darwin":
            script = 'POSIX path of (choose folder with prompt "Selecione a pasta de destino dos XMLs")'
            r = subprocess.run(["osascript", "-e", script],
                               capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                return jsonify({"ok": False, "erro": "Seleção cancelada."})
            return jsonify({"ok": True, "pasta": r.stdout.strip()})

        if sys.platform == "win32":
            cmd = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$f = New-Object System.Windows.Forms.FolderBrowserDialog; "
                "$f.Description = 'Selecione a pasta de destino dos XMLs'; "
                "$null = $f.ShowDialog(); "
                "$f.SelectedPath"
            )
            r = subprocess.run(["powershell", "-Command", cmd],
                               capture_output=True, text=True, timeout=60)
            path = r.stdout.strip()
            if not path:
                return jsonify({"ok": False, "erro": "Seleção cancelada."})
            return jsonify({"ok": True, "pasta": path})

        # Linux: exige display grafico. Em VPS headless nao ha como abrir dialogo.
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            return _resposta_headless(
                "Este servidor nao possui interface grafica. Use o navegador de pastas abaixo."
            )

        for cmd in (
            ["zenity", "--file-selection", "--directory", "--title=Selecione a pasta de destino"],
            ["kdialog", "--getexistingdirectory", "/"],
        ):
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                if r.returncode == 0 and r.stdout.strip():
                    return jsonify({"ok": True, "pasta": r.stdout.strip()})
            except FileNotFoundError:
                continue

        return _resposta_headless(
            "Nenhum seletor de pasta nativo disponivel. Use o navegador de pastas abaixo."
        )

    except subprocess.TimeoutExpired:
        return jsonify({"ok": False, "erro": "Tempo esgotado ao aguardar selecao."})
    except Exception as e:
        return jsonify({"ok": False, "erro": str(e)})


# ── rotas settings ────────────────────────────────────────────────────────────

@app.route("/api/settings", methods=["GET"])
@require_permission("settings.read")
def get_settings():
    """Retorna configurações globais do sistema."""
    settings = _load_settings()
    return jsonify({"ok": True, "settings": settings})


@app.route("/api/settings", methods=["POST"])
@require_permission("settings.write")
def update_settings():
    """Atualiza configurações globais do sistema."""
    data = request.get_json(force=True)
    settings = _load_settings()

    def _validate_existing_local_dir(path_value: str, require_write: bool) -> tuple[Path | None, str]:
        if os.name != "nt" and re.match(r"^[A-Za-z]:[\\/]", path_value):
            return None, (
                "Caminho de drive do Windows detectado. Informe um caminho local da máquina "
                "onde o sistema está rodando (ex.: /Volumes/Servidor/XMLS)."
            )

        try:
            path_obj = _resolve_existing_path(path_value)
            if path_obj is None:
                path_obj = Path(path_value).expanduser()
            if not path_obj.exists() or not path_obj.is_dir():
                return None, (
                    "Pasta base não encontrada nesta instância. "
                    "Monte o servidor local mapeado e informe um caminho existente."
                )

            ok_volume, volume_err = _validate_mapped_volume_path(path_obj)
            if not ok_volume:
                return None, volume_err

            perm = os.W_OK if require_write else os.R_OK
            if not os.access(path_obj, perm):
                if require_write:
                    return None, "Sem permissão de escrita na pasta base informada."
                return None, "Sem permissão de leitura na pasta base informada."

            return path_obj, ""
        except Exception as e:
            return None, f"Erro ao validar pasta: {str(e)}"
    
    pasta_base = str(data.get("pasta_base_downloads", "")).strip()
    if pasta_base:
        path_obj, err = _validate_existing_local_dir(pasta_base, require_write=True)
        if path_obj is None:
            return jsonify({"ok": False, "erro": err}), 400
        settings["pasta_base_downloads"] = str(path_obj)

        if "pasta_base_certificados" in data:
            pasta_base_cert = str(data.get("pasta_base_certificados", "")).strip()
            if pasta_base_cert:
                cert_obj, cert_err = _validate_existing_local_dir(pasta_base_cert, require_write=False)
                if cert_obj is None:
                    return jsonify({"ok": False, "erro": cert_err}), 400
                settings["pasta_base_certificados"] = str(cert_obj)
            else:
                settings["pasta_base_certificados"] = ""

        _save_settings(settings)
        return jsonify({"ok": True, "settings": settings})
    else:
        return jsonify({"ok": False, "erro": "Pasta base não informada."}), 400


# ── startup ──────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import threading
    import webbrowser

    host = os.environ.get("NFE_HOST", "127.0.0.1")
    port = int(os.environ.get("NFE_PORT", "5050"))
    debug = os.environ.get("NFE_DEBUG", "0").strip().lower() in {"1", "true", "yes", "on"}
    open_browser = os.environ.get("NFE_OPEN_BROWSER", "1").strip().lower() in {"1", "true", "yes", "on"}

    print(f"\n{'═' * 50}")
    print(f"  NF-e → Domínio  │  http://{host}:{port}")
    print(f"{'═' * 50}\n")
    if open_browser and host in {"127.0.0.1", "localhost", "::1"}:
        threading.Timer(1.2, lambda: webbrowser.open(f"http://{host}:{port}")).start()
    app.run(debug=debug, port=port, host=host)
