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
import os
import re
import shutil
import uuid
import unicodedata
import base64
import hashlib
from functools import wraps
from pathlib import Path

from flask import Flask, jsonify, render_template, request, send_file, session, g
from werkzeug.security import generate_password_hash, check_password_hash
from cryptography.fernet import Fernet, InvalidToken

# ── path setup ──────────────────────────────────────────────────────────────
import sys
sys.path.insert(0, str(Path(__file__).parent))

from src.nfe_parser import ItemNFe, NotaFiscal, parse_nfe_xml
from src.rules_engine import RulesEngine
from src.dominio_generator import gerar_txt
from src.sefaz_downloader import baixar_nfes, verificar_certificado
from src.ia_feedback_store import IAFeedbackStore
from datetime import datetime, timedelta
import urllib.request
import urllib.error

# ── Flask app ────────────────────────────────────────────────────────────────
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024   # 200 MB
app.secret_key = os.environ.get("NFE_SECRET_KEY", "trocar-esta-chave-em-producao")

RULES_PATH   = Path(__file__).parent / "config" / "regras.json"
CLIENTS_PATH = Path(__file__).parent / "config" / "clientes.json"
USERS_PATH   = Path(__file__).parent / "config" / "usuarios.json"
CERTS_DIR    = Path(__file__).parent / "certs"
TMP_DIR      = Path(__file__).parent / ".tmp"
TMP_DIR.mkdir(exist_ok=True)
CERTS_DIR.mkdir(exist_ok=True)
# Permissão restritiva no diretório raiz de certificados
try:
    os.chmod(CERTS_DIR, 0o700)
except OSError:
    pass

_recent: list = []   # in-memory recent results (last 20)
_feedback_store = IAFeedbackStore(str(TMP_DIR / "ia_feedback.jsonl"))

# ── .env loader ─────────────────────────────────────────────────────────────
def _load_dotenv(path: Path) -> None:
    """Carrega .env sem dependência externa."""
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

OLLAMA_BASE: str = os.environ.get("OLLAMA_URL", "http://localhost:11434")

# GitHub Models
GH_URL:     str = os.environ.get("GITHUB_MODELS_BASE_URL", "https://models.github.ai/inference")
GH_TOKEN:   str = os.environ.get("GITHUB_MODELS_TOKEN", "")
GH_MODEL:   str = os.environ.get("GITHUB_MODELS_MODEL", "openai/gpt-4.1")
GH_TIMEOUT: int = int(os.environ.get("GITHUB_MODELS_TIMEOUT_SECONDS", "60"))


# ── helpers ──────────────────────────────────────────────────────────────────

def _only_digits(s: str) -> str:
    return re.sub(r"\D", "", str(s or ""))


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
    ],
    "consulta": [
        "dashboard.view",
        "regras.read",
        "clientes.read",
    ],
}


def _load_users() -> list:
    try:
        raw = json.loads(USERS_PATH.read_text(encoding="utf-8"))
        users = raw.get("usuarios", [])
        return users if isinstance(users, list) else []
    except Exception:
        return []


def _save_users(users: list) -> None:
    USERS_PATH.write_text(
        json.dumps({"usuarios": users}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _ensure_default_admin() -> None:
    users = _load_users()
    if users:
        return

    admin_user = os.environ.get("NFE_ADMIN_USER", "admin").strip() or "admin"
    admin_pass = os.environ.get("NFE_ADMIN_PASS", "Admin@123").strip() or "Admin@123"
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
    custom = user.get("permissions") or []
    if isinstance(custom, list):
        perms.update(str(p).strip() for p in custom if str(p).strip())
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
    user = _current_user()
    if not user:
        return jsonify({"ok": False, "erro": "Nao autenticado."}), 401
    g.current_user = user
    return None


_ensure_default_admin()


def _load_rules() -> dict:
    with open(RULES_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def _save_rules(data: dict) -> None:
    existing = _load_rules()
    # Preserve documentation-only fields
    for key in ("_instrucoes",):
        if key in existing:
            data.setdefault(key, existing[key])
    with open(RULES_PATH, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


def _resolve_txt_output_dir(source_dir: str) -> Path:
    """Resolve pasta de saída do TXT a partir da pasta de XML.

    Regra principal:
      .../nfe  -> .../txt
    Fallback:
      .../<origem> -> .../<origem>/txt
    """
    base = Path(str(source_dir or "")).expanduser()
    if not str(base).strip():
        return TMP_DIR

    try:
        base = base.resolve()
    except Exception:
        base = base

    if base.name.lower() == "nfe":
        return base.parent / "txt"

    return base / "txt"


def _build_txt_filename(source_dir: str, cliente_cnpj: str, uid: str) -> str:
    """Monta um nome legível para o TXT salvo.

    Preferência:
      importacao_<YYYY-MM>_<CNPJ>.txt
    Fallbacks:
      importacao_<pasta>_<CNPJ>.txt
      importacao_<uid>.txt
    """
    cnpj = _only_digits(cliente_cnpj)
    uid = "".join(c for c in str(uid or "") if c.isalnum())[:10] or uuid.uuid4().hex[:10]

    base = Path(str(source_dir or "")).expanduser()
    if not str(base).strip():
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
        return f"importacao_{month_hint}_{cnpj}.txt"
    if month_hint:
        return f"importacao_{month_hint}.txt"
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
    notas, erros = [], []

    for xml_file in sorted(xml_files):
        try:
            nf = parse_nfe_xml(str(xml_file))
            notas.append(nf)
        except Exception as exc:
            erros.append({"arquivo": Path(xml_file).name, "erro": str(exc)})

    if not notas:
        raise ValueError("Nenhuma nota fiscal válida encontrada nos arquivos XML.")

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
                itens_sem_regra_unicos[:120],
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

            if _github_available():
                try:
                    raw = _github_generate(prompt, GH_MODEL)
                    match = re.search(r"\[.*\]", raw, re.DOTALL)
                    if not match:
                        raise ValueError("GitHub Models não retornou JSON array válido")
                    sugestoes = json.loads(match.group())
                    modo = "github"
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
                sugestoes = _sugestoes_heuristicas(itens_sem_regra_unicos[:120], regras_ctx)
                modo = "heuristica"

            ia_auto["modo"] = modo
            ia_auto["itens_analisados"] = min(len(itens_sem_regra_unicos), 120)
            if erro_ia and modo == "heuristica":
                ia_auto["aviso"] = erro_ia

            adicionadas = _apply_ai_suggestions_to_rules(
                _rules,
                sugestoes,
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
        "itens_sem_regra": itens_sem_regra_unicos[:60],
        "ia_auto":        ia_auto,
    }


# ── routes ───────────────────────────────────────────────────────────────────

@app.get("/")
def index():
    return render_template("index.html")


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
            "permissions": u.get("permissions", []),
        })
    return jsonify({"ok": True, "usuarios": users})


@app.post("/api/usuarios")
@require_permission("usuarios.manage")
def api_users_create():
    data = request.get_json(force=True) or {}
    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))
    role = str(data.get("role", "consulta")).strip().lower() or "consulta"
    permissions = data.get("permissions", [])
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
        "permissions": permissions if isinstance(permissions, list) else [],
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
    idx = next((i for i, u in enumerate(users) if u.get("id") == user_id), None)
    if idx is None:
        return jsonify({"ok": False, "erro": "Usuario nao encontrado."}), 404

    role = data.get("role")
    if role is not None:
        role = str(role).strip().lower()
        if role not in ROLE_PERMISSIONS:
            return jsonify({"ok": False, "erro": "Role invalida."}), 400
        users[idx]["role"] = role

    if "permissions" in data and isinstance(data.get("permissions"), list):
        users[idx]["permissions"] = data.get("permissions")
    if "ativo" in data:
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
    auto_ai_rules = bool(data.get("auto_ai_rules", True))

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


@app.post("/api/processar/upload")
@require_permission("processar.execute")
def api_processar_upload():
    encoding = request.form.get("encoding", "cp1252")
    cliente_cnpj = _only_digits(request.form.get("cliente_cnpj", ""))
    auto_ai_rules = str(request.form.get("auto_ai_rules", "true")).strip().lower() not in {"0", "false", "no", "off"}
    files = request.files.getlist("xmls")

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
        download_name=f"importacao_{uid}.txt",
        mimetype="application/octet-stream",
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


# ── GitHub Models ─────────────────────────────────────────────────────────

def _github_available() -> bool:
    return bool(GH_TOKEN)


def _github_generate(prompt: str, model: str = "") -> str:
    """Chama GitHub Models API (OpenAI-compatible)."""
    if not GH_TOKEN:
        raise RuntimeError("GITHUB_MODELS_TOKEN não configurado")
    payload = json.dumps({
        "model":       model or GH_MODEL,
        "messages":    [{"role": "user", "content": prompt}],
        "temperature": 0.1,
    }).encode()
    req = urllib.request.Request(
        f"{GH_URL}/chat/completions",
        data=payload,
        headers={
            "Content-Type":  "application/json",
            "Authorization": f"Bearer {GH_TOKEN}",
        },
    )
    with urllib.request.urlopen(req, timeout=GH_TIMEOUT) as r:
        data = json.loads(r.read().decode())
        return data["choices"][0]["message"]["content"]


def _acum_context(regras: dict) -> str:
    """Describe configured accumulators (for the LLM prompt)."""
    acums: dict = {}
    for rule in regras.get("regras_por_cfop", []):
        a = rule.get("acumulador")
        desc = rule.get("descricao", "")
        if a is not None:
            entry = acums.setdefault(a, {"descs": [], "cfops": []})
            if desc:
                entry["descs"].append(desc)
            entry["cfops"].extend(rule.get("cfop", []))
    if not acums:
        return "(Nenhum acumulador configurado — use o julgamento fiscal)"
    lines = []
    for a in sorted(acums):
        e = acums[a]
        desc  = e["descs"][0] if e["descs"] else "sem descrição"
        cfops = ", ".join(e["cfops"][:6])
        lines.append(f"  Acumulador {a}: {desc}  [CFOPs: {cfops}]")
    return "\n".join(lines)


def _infer_profile_from_cnaes(cliente: dict) -> dict:
    """Inferencia simples de perfil (revenda x uso/consumo) baseada nos CNAEs do cliente."""
    principal_cod = str(cliente.get("cnae_principal_codigo", "")).strip()
    principal_desc = str(cliente.get("cnae_principal_descricao", "")).strip().lower()
    secundarios = cliente.get("cnaes_secundarios", []) or []

    textos = [principal_desc]
    for s in secundarios:
        if isinstance(s, dict):
            textos.append(str(s.get("descricao", "")).strip().lower())
    texto = " | ".join(t for t in textos if t)

    kws_revenda = [
        "comercio", "varej", "atacad", "revenda", "loja", "mercadoria",
        "supermerc", "distribui", "autopec", "papelaria", "e-commerce", "ecommerce",
    ]
    kws_consumo = [
        "servico", "prestacao", "consultoria", "contabil", "escritorio", "advoc",
        "tecnologia", "informatica", "manutenc", "engenharia", "clinica", "hospital",
    ]

    score_revenda = sum(1 for k in kws_revenda if k in texto)
    score_consumo = sum(1 for k in kws_consumo if k in texto)

    if principal_cod.startswith(("46", "47", "45")):
        score_revenda += 2
    if principal_cod.startswith(("62", "63", "69", "70", "71", "74", "82", "86")):
        score_consumo += 2

    if score_revenda >= score_consumo + 2:
        perfil = "revenda"
    elif score_consumo >= score_revenda + 2:
        perfil = "uso_consumo"
    elif score_revenda > 0 or score_consumo > 0:
        perfil = "misto"
    else:
        perfil = "indefinido"

    return {
        "perfil": perfil,
        "score_revenda": score_revenda,
        "score_uso_consumo": score_consumo,
        "cnae_principal_codigo": principal_cod,
        "cnae_principal_descricao": principal_desc,
    }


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
    padrao    = regras.get("acumulador_padrao", 0)
    result    = []
    for i, it in enumerate(itens, 1):
        cfop = it.get("cfop", "")
        acum = cfop_acum.get(cfop, padrao)
        hint = CFOP_HINT.get(cfop, "sem classificação conhecida")
        cnpj_item = _only_digits(it.get("cnpj", ""))
        perfil_base = (perfis_por_cnpj or {}).get(cnpj_item, "indefinido")
        perfil_item = _perfil_hint_for_item(it, perfil_base)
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
    """Monta visão efetiva das regras para um cliente (cliente + atividade + global)."""
    cnpj = _only_digits(cliente_cnpj)
    perfil = str(perfil_atividade or "").strip().lower()

    por_atividade = regras.get("regras_por_atividade", {})
    cfg_act = por_atividade.get(perfil) if isinstance(por_atividade, dict) and perfil else None
    if not isinstance(cfg_act, dict):
        cfg_act = {}

    por_cliente = regras.get("regras_por_cliente", {})
    cfg_cli = por_cliente.get(cnpj) if isinstance(por_cliente, dict) and cnpj else None
    if not isinstance(cfg_cli, dict):
        cfg_cli = {}

    if not cfg_act and not cfg_cli:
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
        act = cfg_act.get(key, []) if isinstance(cfg_act.get(key, []), list) else []
        cli = cfg_cli.get(key, []) if isinstance(cfg_cli.get(key, []), list) else []
        regras_ctx[key] = cli + act + base

    if "acumulador_padrao" in cfg_act:
        regras_ctx["acumulador_padrao"] = cfg_act.get("acumulador_padrao", regras.get("acumulador_padrao", 0))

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
            existe = any(
                sorted([str(c) for c in r.get("cfop", [])]) == sorted(cfops)
                and sorted([str(n) for n in r.get("ncm", [])]) == sorted(ncms)
                for r in scope.get("regras_por_cfop_ncm", [])
            )
            if existe:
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
            existe = any(
                _only_digits(r.get("cnpj", "")) == cnpj
                and sorted([str(c) for c in r.get("cfop", [])]) == sorted(cfops)
                for r in scope.get("regras_por_fornecedor_cfop", [])
            )
            if existe:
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
            existe = any(
                _only_digits(r.get("cnpj", "")) == cnpj
                and sorted([str(n) for n in r.get("ncm", [])]) == sorted(ncms)
                for r in scope.get("regras_por_fornecedor_ncm", [])
            )
            if existe:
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
            existe = any(_only_digits(r.get("cnpj", "")) == cnpj for r in scope.get("regras_por_fornecedor", []))
            if existe:
                continue
            scope["regras_por_fornecedor"].append({
                "descricao": s.get("motivo", "Regra sugerida pela IA"),
                "cnpj": cnpj,
                "acumulador": acum,
            })
            adicionadas += 1

        elif tipo in ("fornecedor_cfop_ncm", "especifica", "especifica_forn") and s.get("cnpj") and s.get("cfops") and s.get("ncms"):
            cnpj = _only_digits(s.get("cnpj", ""))
            cfops = [str(c).strip() for c in s.get("cfops", []) if str(c).strip()]
            ncms = [str(n).strip() for n in s.get("ncms", []) if str(n).strip()]
            if not cnpj or not cfops or not ncms:
                continue
            existe = any(
                _only_digits(r.get("cnpj", "")) == cnpj
                and sorted([str(c) for c in r.get("cfop", [])]) == sorted(cfops)
                and sorted([str(n) for n in r.get("ncm", [])]) == sorted(ncms)
                for r in scope.get("regras_especificas", [])
            )
            if existe:
                continue
            scope["regras_especificas"].append({
                "descricao": s.get("motivo", "Regra sugerida pela IA"),
                "cnpj": cnpj,
                "cfop": cfops,
                "ncm": ncms,
                "acumulador": acum,
            })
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

        sugestao = {
            "item": item_idx,
            "acumulador": acumulador,
            "motivo": str(raw.get("motivo", "Regra sugerida pela IA")).strip()[:500],
            "tipo_regra": tipo,
            "cfops": cfops,
            "ncms": ncms,
            "cnpj": cnpj,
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
    """Gera sugestões de regras (IA/GitHub/Ollama/heurística) para itens sem regra."""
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

    # 1) GitHub Models preferencial
    if _github_available():
        try:
            raw = _github_generate(prompt, model if model and model.startswith("openai/") else GH_MODEL)
            match = re.search(r"\[.*\]", raw, re.DOTALL)
            if match:
                sugestoes = json.loads(match.group())
                return _normalizar_sugestoes_ia(sugestoes, itens_sem_regra), "github", ""
        except Exception as exc:
            github_error = str(exc)
        else:
            github_error = "GitHub Models nao retornou JSON array valido"
    else:
        github_error = ""

    # 2) Ollama fallback
    try:
        raw = _ollama_generate(prompt, model or GH_MODEL)
        match = re.search(r"\[.*\]", raw, re.DOTALL)
        if not match:
            raise ValueError("Ollama nao retornou JSON array valido")
        sugestoes = json.loads(match.group())
        return _normalizar_sugestoes_ia(sugestoes, itens_sem_regra), "ollama", github_error
    except Exception as exc:
        # 3) Heurística final
        perfis = {cnpj_cliente: perfil_info.get("perfil", "indefinido")}
        regras_base = _load_rules()
        sugestoes = _sugestoes_heuristicas(itens_sem_regra, regras_base, perfis_por_cnpj=perfis)
        aviso = str(exc) if str(exc) else github_error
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
    adicionadas = _apply_ai_suggestions_to_rules(regras, sugestoes, perfil_atividade=perfil)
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
    github_ok = _github_available()
    ollama_models: list = []
    ollama_ok = False
    try:
        ollama_models = _ollama_models()
        ollama_ok = True
    except Exception:
        pass

    modelos: list = []
    if github_ok:
        modelos.append(GH_MODEL)
    modelos.extend(ollama_models)

    return jsonify({
        "disponivel": github_ok or ollama_ok,
        "modelos":    modelos,
        "provedor":   "github" if github_ok else ("ollama" if ollama_ok else "nenhum"),
        "url":        GH_URL if github_ok else OLLAMA_BASE,
        "github":     {"disponivel": github_ok, "modelo": GH_MODEL, "url": GH_URL},
        "ollama":     {"disponivel": ollama_ok, "modelos": ollama_models, "url": OLLAMA_BASE},
    })


@app.post("/api/ia/sugerir")
@require_permission("ia.use")
def ia_sugerir():
    data  = request.get_json(force=True) or {}
    itens = data.get("itens", [])
    model = data.get("model", GH_MODEL)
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

    # 1. GitHub Models (preferencial quando token configurado)
    if _github_available():
        try:
            raw   = _github_generate(prompt, model if model == GH_MODEL or model.startswith("openai/") else GH_MODEL)
            match = re.search(r"\[.*\]", raw, re.DOTALL)
            if not match:
                raise ValueError("GitHub Models não retornou JSON array válido")
            sugestoes = json.loads(match.group())
            return jsonify({"ok": True, "sugestoes": sugestoes, "modo": "github", "itens_analisados": len(itens)})
        except Exception as exc:
            pass  # cai para Ollama ou heurística

    # 2. Ollama (fallback local)
    try:
        raw   = _ollama_generate(prompt, model)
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
    adicionadas = _apply_ai_suggestions_to_rules(regras, sugestoes, perfil_atividade=perfil)
    if adicionadas > 0:
        _save_rules(regras)

    xml_files = sorted(set(list(Path(pasta).rglob("*.xml")) + list(Path(pasta).rglob("*.XML"))))
    if not xml_files:
        return jsonify({"ok": False, "erro": "Nenhum XML encontrado na pasta do cliente."}), 400

    try:
        result = _run_processing(xml_files, encoding, cliente_cnpj=cnpj, source_dir=pasta)
    except ValueError as exc:
        return jsonify({"ok": False, "erro": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "erro": f"Erro interno: {exc}"}), 500

    _recent.append(result)
    if len(_recent) > 20:
        _recent.pop(0)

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
    model = str(data.get("model", GH_MODEL))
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

    # 1. GitHub Models
    if _github_available():
        try:
            raw = _github_generate(prompt, model if model.startswith("openai/") else GH_MODEL)
            match = re.search(r"\[.*\]", raw, re.DOTALL)
            if not match:
                raise ValueError("GitHub Models não retornou JSON array válido")
            sugestoes = json.loads(match.group())
            return jsonify({"ok": True, "sugestoes": sugestoes, "modo": "github",
                            "aviso": aviso, "itens_analisados": len(amostras)})
        except Exception:
            pass  # cai para Ollama ou heurística

    # 2. Ollama
    try:
        raw = _ollama_generate(prompt, model)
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
    status = 200 if result.get("ok") else 500
    return jsonify({
        "ok": bool(result.get("ok")),
        "salvos": int(result.get("saved", 0)),
        "backend": result.get("backend", "none"),
        "erros": result.get("errors", []),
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
    try:
        return json.loads(CLIENTS_PATH.read_text(encoding="utf-8")).get("clientes", [])
    except Exception:
        return []


def _save_clients(clientes: list) -> None:
    CLIENTS_PATH.write_text(
        json.dumps({"clientes": clientes}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _validate_cnpj(cnpj: str) -> bool:
    return bool(re.fullmatch(r"\d{14}", cnpj))


def _norm_text(v: str) -> str:
    if not v:
        return ""
    s = unicodedata.normalize("NFKD", str(v))
    s = s.encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", s).strip().lower()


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


def _find_certificate_folder(company_dir: Path) -> Path | None:
    direct_candidates = [
        company_dir / "13 - CERTIFICADO DIGITAL",
        company_dir / "13 - Certificado Digital",
        company_dir / "13 - CERTIFICADO",
    ]
    for c in direct_candidates:
        if c.is_dir():
            return c

    for root, dirs, _ in os.walk(company_dir):
        for d in dirs:
            nd = _norm_text(d)
            if "certificado digital" in nd or ("certificado" in nd and "digital" in nd):
                return Path(root) / d
    return None


def _file_creation_ts(path: Path) -> float:
    st = path.stat()
    return float(getattr(st, "st_birthtime", 0.0) or st.st_mtime)


def _find_latest_certificate_file(company_dir: Path) -> tuple[Path | None, Path | None]:
    cert_dir = _find_certificate_folder(company_dir)
    if cert_dir is None:
        return None, None

    cert_files = sorted(cert_dir.rglob("*.pfx")) + sorted(cert_dir.rglob("*.PFX"))
    cert_files += sorted(cert_dir.rglob("*.p12")) + sorted(cert_dir.rglob("*.P12"))

    if not cert_files:
        return cert_dir, None

    latest = max(cert_files, key=_file_creation_ts)
    return cert_dir, latest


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
        r"(?i)(?:senha|pass|pwd)\s*[:=_-]?\s*([A-Za-z0-9@#$%&*!?+=._-]{1,64})$",
        r"(?:\s+|[_-])([A-Za-z0-9@#$%&*!?+=._-]{3,64})$",
    ]
    blocked = {
        "cert", "certificado", "digital", "pfx", "p12", "arquivo", "novo", "latest",
    }

    for pat in patterns:
        m = re.search(pat, stem)
        if not m:
            continue
        pwd = (m.group(1) or "").strip(" .-_")
        if not pwd:
            continue
        if pwd.lower() in blocked:
            continue
        return pwd
    return ""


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


# ── rotas clientes ────────────────────────────────────────────────────────────

@app.route("/api/clientes", methods=["GET"])
@require_permission("clientes.read")
def list_clients():
    return jsonify({"ok": True, "clientes": _load_clients()})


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

    base_dir = Path(base_path)
    if not base_dir.is_dir():
        return jsonify({"ok": False, "erro": f"Pasta nao encontrada: {base_path}"}), 400

    empresas_root = base_dir / "03 - EMPRESAS ATIVAS"
    if not empresas_root.is_dir():
        empresas_root = base_dir

    existentes = {c.get("cnpj") for c in _load_clients()}
    candidatos = []
    cnpjs_varredura: set[str] = set()
    avisos = []

    for company_dir in sorted([p for p in empresas_root.iterdir() if p.is_dir()]):
        card_dir = _find_card_folder(company_dir)
        if card_dir is None:
            avisos.append(f"{company_dir.name}: pasta de Cartao CNPJ nao encontrada.")
            continue

        pdfs = sorted(card_dir.rglob("*.pdf")) + sorted(card_dir.rglob("*.PDF"))
        if not pdfs:
            avisos.append(f"{company_dir.name}: nenhum PDF encontrado em {card_dir}.")
            continue

        pdf_path = pdfs[0]
        try:
            text = _extract_text_from_pdf(pdf_path)
            info = _parse_cnpj_card_text(text, fallback_name=company_dir.name)
            # Log de diagnóstico CNAE
            cnae_dbg = info.get("cnae_principal_codigo", "") or "(não encontrado)"
            n_sec = len(info.get("cnaes_secundarios", []))
            txt_len = len(text.strip())
            print(f"[SCAN] {company_dir.name[:40]}: texto={txt_len}chars | cnae_principal={cnae_dbg} | secundarios={n_sec}")
            if txt_len == 0:
                avisos.append(f"{company_dir.name}: PDF sem texto extraível (pode ser imagem escaneada).")
        except Exception as exc:
            avisos.append(f"{company_dir.name}: erro ao ler PDF ({exc}).")
            continue

        if not _validate_cnpj(info.get("cnpj", "")):
            avisos.append(f"{company_dir.name}: CNPJ nao identificado no PDF {pdf_path.name}.")
            continue

        if info["cnpj"] in cnpjs_varredura:
            avisos.append(f"{company_dir.name}: CNPJ {info['cnpj']} ja apareceu nesta varredura (pasta duplicada).")
            continue

        cnpjs_varredura.add(info["cnpj"])

        cert_dir, cert_file = _find_latest_certificate_file(company_dir)
        if cert_dir is not None and cert_file is None:
            avisos.append(f"{company_dir.name}: pasta de certificado encontrada, mas sem .pfx/.p12.")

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
            "fonte_pdf": str(pdf_path),
            "cert_encontrado": cert_file is not None,
            "cert_arquivo": str(cert_file) if cert_file else "",
            "cert_senha": _extract_password_from_cert_filename(cert_file) if cert_file else "",
        })

    return jsonify({
        "ok": True,
        "clientes": candidatos,
        "avisos": avisos,
        "base_utilizada": str(empresas_root),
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
        subpasta_destino = "/".join(partes)

    if not isinstance(itens, list) or not itens:
        return jsonify({"ok": False, "erro": "Nenhum cliente informado para importacao."}), 400

    clientes = _load_clients()
    existentes = {c.get("cnpj") for c in clientes}
    vistos_lote: set[str] = set()
    criados = []
    ignorados = []
    cert_importados = 0
    cert_atualizados = 0
    cert_falhas = []

    for item in itens:
        cnpj = _only_digits(item.get("cnpj", ""))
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
                        ignorados.append({"cnpj": cnpj, "motivo": "Certificado encontrado sem senha no nome do arquivo"})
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
                                clientes[idx_exist]["cert_path"] = cert_path_salvo
                                clientes[idx_exist]["cert_password_enc"] = _encrypt_cert_password(cert_senha_item)
                                cert_atualizados += 1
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
                    ignorados.append({"cnpj": cnpj, "motivo": "Certificado encontrado sem senha no nome do arquivo"})
                    cert_src = ""
            if cert_src:
                cert_path_salvo, cert_erro = _import_cert_file_for_cnpj(cnpj, cert_src)
                if cert_path_salvo:
                    info_cert = verificar_certificado(cert_path_salvo, cert_senha_item)
                    if not info_cert.get("ok"):
                        try:
                            Path(cert_path_salvo).unlink(missing_ok=True)
                        except OSError:
                            pass
                        cert_path_salvo = None
                        cert_falhas.append({"cnpj": cnpj, "arquivo": cert_src, "erro": f"Senha inválida para o certificado: {info_cert.get('erro', 'erro desconhecido')}"})
                    else:
                        cert_importados += 1
                        cert_password_enc = _encrypt_cert_password(cert_senha_item)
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
            "cert_path": cert_path_salvo,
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

    return jsonify({
        "ok": True,
        "criados": len(criados),
        "ignorados": ignorados,
        "cert_importados": cert_importados,
        "cert_atualizados": cert_atualizados,
        "cert_falhas": cert_falhas,
        "cert_obs": "Certificados importados somente quando senha foi detectada no final do nome do arquivo; senha armazenada de forma criptografada.",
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

    # Atualiza path e armazena senha criptografada para uso automatico posterior.
    clientes[idx]["cert_path"] = str(cert_path)
    clientes[idx]["cert_password_enc"] = _encrypt_cert_password(str(senha))
    _save_clients(clientes)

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
    clientes[idx]["cert_path"] = None
    clientes[idx]["cert_password_enc"] = ""
    _save_clients(clientes)
    return jsonify({"ok": True})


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

    if not cliente.get("cert_path") or not Path(cliente["cert_path"]).exists():
        return jsonify({"ok": False, "erro": "Certificado digital não cadastrado para este cliente."}), 400

    data     = request.get_json(force=True)
    senha    = str(data.get("cert_senha", "")).strip()
    if not senha:
        senha = _decrypt_cert_password(str(cliente.get("cert_password_enc", "")))
    if not senha:
        return jsonify({"ok": False, "erro": "Senha do certificado não informada e não cadastrada para este cliente."}), 400
    mes_ano  = data.get("mes_ano", "").strip()   # "YYYY-MM" ou ""
    ult_nsu  = _resolve_month_scan_nsu(cliente, mes_ano) if mes_ano else cliente.get("ult_nsu", "0")
    tp_amb   = cliente.get("tp_amb", "1")

    # Pasta de destino: usa a cadastrada, senão cria uma padrão
    pasta = cliente.get("pasta_destino", "")
    if not pasta:
        pasta = str(TMP_DIR / "xmls" / cnpj)

    # Quando filtrando por mês, a sub-pasta fica separada para não misturar
    if mes_ano:
        pasta = str(Path(pasta) / mes_ano)

    result = baixar_nfes(
        cnpj=cnpj,
        uf=cliente.get("uf", "SP"),
        pfx_path=cliente["cert_path"],
        pfx_password=senha,
        output_dir=pasta,
        ult_nsu=ult_nsu,
        tp_amb=tp_amb,
        mes_ano=mes_ano,
    )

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

    return jsonify(result)


@app.route("/api/clientes/baixar-lote", methods=["POST"])
@require_permission("sefaz.download")
def baixar_xml_lote():
    data = request.get_json(force=True) or {}
    senha_lote = str(data.get("cert_senha", "")).strip()
    mes_ano    = str(data.get("mes_ano", "")).strip()   # "YYYY-MM" ou ""

    apenas_ativos = bool(data.get("apenas_ativos", True))
    clientes = _load_clients()

    elegiveis_idx: list[int] = []
    ignorados: list[dict] = []
    for idx, c in enumerate(clientes):
        cert_path = str(c.get("cert_path") or "")
        if not cert_path:
            ignorados.append({"cnpj": c.get("cnpj"), "motivo": "sem_certificado"})
            continue
        if not Path(cert_path).exists():
            ignorados.append({"cnpj": c.get("cnpj"), "motivo": "certificado_nao_encontrado"})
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
        }), 400

    resultados: list[dict] = []
    total_notas = 0
    sucessos = 0
    falhas = 0

    for idx in elegiveis_idx:
        cliente = clientes[idx]
        cnpj = cliente.get("cnpj", "")

        em_cooldown, cooldown_until_dt, cooldown_restante = _get_cliente_cooldown_state(cliente)
        if em_cooldown:
            falhas += 1
            cooldown_until_iso = cooldown_until_dt.replace(microsecond=0).isoformat() + "Z"
            resultados.append({
                "cnpj": cnpj,
                "razao_social": cliente.get("razao_social", ""),
                "pasta_destino": cliente.get("pasta_destino", ""),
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
            continue

        pasta = cliente.get("pasta_destino", "")
        if not pasta:
            pasta = str(TMP_DIR / "xmls" / cnpj)
        if mes_ano:
            pasta = str(Path(pasta) / mes_ano)

        senha_cliente = senha_lote or _decrypt_cert_password(str(cliente.get("cert_password_enc", "")))
        if not senha_cliente:
            falhas += 1
            resultados.append({
                "cnpj": cnpj,
                "razao_social": cliente.get("razao_social", ""),
                "pasta_destino": pasta,
                "ok": False,
                "cooldown": False,
                "notas_baixadas": 0,
                "ult_nsu": cliente.get("ult_nsu", "0"),
                "erros": ["Senha do certificado nao cadastrada para este cliente."],
                "avisos": [],
                "arquivos": [],
            })
            continue

        ult_nsu_base = _resolve_month_scan_nsu(cliente, mes_ano) if mes_ano else cliente.get("ult_nsu", "0")

        result = baixar_nfes(
            cnpj=cnpj,
            uf=cliente.get("uf", "SP"),
            pfx_path=cliente["cert_path"],
            pfx_password=senha_cliente,
            output_dir=pasta,
            ult_nsu=ult_nsu_base,
            tp_amb=cliente.get("tp_amb", "1"),
            mes_ano=mes_ano,
        )

        notas = int(result.get("notas_baixadas") or 0)
        total_notas += notas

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
        if ok_cliente:
            sucessos += 1
        else:
            falhas += 1

        resultados.append({
            "cnpj": cnpj,
            "razao_social": cliente.get("razao_social", ""),
            "pasta_destino": pasta,
            "ok": ok_cliente,
            "cooldown": bool(result.get("cooldown")),
            "cooldown_until": result.get("cooldown_until", ""),
            "cooldown_remaining_minutes": int(result.get("cooldown_remaining_minutes") or 0),
            "notas_baixadas": notas,
            "ult_nsu": result.get("ult_nsu", cliente.get("ult_nsu", "0")),
            "erros": result.get("erros", []) or [],
            "avisos": result.get("avisos", []) or [],
            "arquivos": result.get("arquivos", []) or [],
        })

    _save_clients(clientes)

    return jsonify({
        "ok": falhas == 0,
        "processados": len(elegiveis_idx),
        "sucessos": sucessos,
        "falhas": falhas,
        "total_notas_baixadas": total_notas,
        "ignorados": ignorados,
        "resultados": resultados,
    })


# ── pick-folder (seletor nativo de pasta) ────────────────────────────────────

@app.route("/api/utils/pick-folder", methods=["POST"])
@require_permission("util.pick_folder")
def pick_folder():
    import subprocess, sys
    try:
        if sys.platform == "darwin":
            script = 'POSIX path of (choose folder with prompt "Selecione a pasta de destino dos XMLs")'
            r = subprocess.run(["osascript", "-e", script],
                               capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                return jsonify({"ok": False, "erro": "Seleção cancelada."})
            return jsonify({"ok": True, "pasta": r.stdout.strip()})

        elif sys.platform == "win32":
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

        else:
            # Linux – tenta zenity, depois kdialog
            for cmd in [
                ["zenity", "--file-selection", "--directory", "--title=Selecione a pasta de destino"],
                ["kdialog", "--getexistingdirectory", "/"],
            ]:
                try:
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                    if r.returncode == 0 and r.stdout.strip():
                        return jsonify({"ok": True, "pasta": r.stdout.strip()})
                except FileNotFoundError:
                    continue
            return jsonify({"ok": False, "erro": "Nenhum seletor de pasta disponível no sistema."})

    except subprocess.TimeoutExpired:
        return jsonify({"ok": False, "erro": "Tempo esgotado ao aguardar seleção."})
    except Exception as e:
        return jsonify({"ok": False, "erro": str(e)})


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
