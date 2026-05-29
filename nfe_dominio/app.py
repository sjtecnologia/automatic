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
from datetime import datetime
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


def _run_processing(xml_files: list, encoding: str) -> dict:
    engine = RulesEngine(str(RULES_PATH))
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
    out = TMP_DIR / f"importacao_{uid}.txt"

    stats = gerar_txt(
        notas=notas,
        rules_engine=engine,
        output_path=str(out),
        encoding=encoding,
        incluir_cabecalho=True,
        verbose=False,
    )

    # Collect unique unmatched item combos for AI rule suggestion
    _rules   = _load_rules()
    _padrao  = int(_rules.get("acumulador_padrao", 0))
    _seen: set = set()
    itens_sem_regra: list = []
    for _nf in notas:
        if _nf.situacao != 0:
            continue
        for _it in _nf.itens:
            if engine.get_accumulator(_nf, _it) == _padrao:
                _key = (_it.cfop, _it.ncm)
                if _key not in _seen:
                    _seen.add(_key)
                    itens_sem_regra.append({
                        "cfop":         _it.cfop,
                        "ncm":          _it.ncm,
                        "x_prod":       _it.x_prod,
                        "cnpj":         _nf.cnpj_emit,
                        "razao_social": _nf.razao_social_emit,
                    })

    return {
        "ok": True,
        "uid": uid,
        "notas":          stats["notas_processadas"],
        "itens":          stats["itens_gerados"],
        "canceladas":     stats["notas_canceladas"],
        "alertas":        stats["alertas"],
        "erros":          erros,
        "arquivo":        f"importacao_{uid}.txt",
        "itens_sem_regra": itens_sem_regra[:60],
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
        result = _run_processing(xml_files, encoding)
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
            result = _run_processing(xml_files, encoding)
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
    filepath = TMP_DIR / f"importacao_{uid}.txt"
    if not filepath.exists():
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
        f"{bloco_prompt}"
        "ITENS A CLASSIFICAR:\n" + "\n".join(linhas) + "\n\n"
        "Responda SOMENTE com JSON array válido (sem texto adicional):\n"
        '[{"item":1,"acumulador":1,"motivo":"explicação",'
        '"tipo_regra":"cfop","cfops":["1102"],"ncms":[],"cnpj":""}]'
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
        f"Qtd. CNAEs secundarios: {len(cliente.get('cnaes_secundarios', []) or [])}",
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


def _apply_ai_suggestions_to_rules(regras: dict, sugestoes: list) -> int:
    adicionadas = 0
    if not isinstance(sugestoes, list):
        return adicionadas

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
                if not any(c in r.get("cfop", []) for r in regras.get("regras_por_cfop", []))
            ]
            if cfops_novos:
                regras["regras_por_cfop"].append({
                    "descricao": s.get("motivo", "Regra sugerida pela IA"),
                    "cfop": cfops_novos,
                    "acumulador": acum,
                })
                adicionadas += 1

        elif tipo == "cfop_ncm" and s.get("cfops") and s.get("ncms"):
            regras["regras_por_cfop_ncm"].append({
                "descricao": s.get("motivo", "Regra sugerida pela IA"),
                "cfop": [str(c).strip() for c in s.get("cfops", []) if str(c).strip()],
                "ncm": [str(n).strip() for n in s.get("ncms", []) if str(n).strip()],
                "acumulador": acum,
            })
            adicionadas += 1

        elif tipo in ("fornecedor_cfop", "forn_cfop") and s.get("cnpj") and s.get("cfops"):
            cnpj = _only_digits(s.get("cnpj", ""))
            if not cnpj:
                continue
            regras["regras_por_fornecedor_cfop"].append({
                "descricao": s.get("motivo", "Regra sugerida pela IA"),
                "cnpj": cnpj,
                "cfop": [str(c).strip() for c in s.get("cfops", []) if str(c).strip()],
                "acumulador": acum,
            })
            adicionadas += 1

    return adicionadas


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
    ctx    = _acum_context(regras)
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
    adicionadas = _apply_ai_suggestions_to_rules(regras, sugestoes)
    if adicionadas > 0:
        _save_rules(regras)

    xml_files = sorted(set(list(Path(pasta).rglob("*.xml")) + list(Path(pasta).rglob("*.XML"))))
    if not xml_files:
        return jsonify({"ok": False, "erro": "Nenhum XML encontrado na pasta do cliente."}), 400

    try:
        result = _run_processing(xml_files, encoding)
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
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError("Biblioteca 'pypdf' nao instalada.") from exc

    reader = PdfReader(str(pdf_path))
    chunks = []
    for page in reader.pages[:3]:
        chunks.append(page.extract_text() or "")
    return "\n".join(chunks)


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


def _parse_cnpj_card_text(text: str, fallback_name: str = "") -> dict:
    cnpj_match = re.search(r"\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b", text)
    cnpj = _only_digits(cnpj_match.group(0)) if cnpj_match else ""

    razao = ""
    patterns_razao = [
        r"NOME EMPRESARIAL\s*\n\s*([^\n]+)",
        r"RAZAO SOCIAL\s*\n\s*([^\n]+)",
    ]
    for p in patterns_razao:
        m = re.search(p, text, flags=re.IGNORECASE)
        if m:
            razao = re.sub(r"\s+", " ", m.group(1)).strip(" -\t")
            break
    if not razao:
        razao = fallback_name.strip()

    uf = "SP"
    m_uf = re.search(r"\b([A-Z]{2})\b\s*$", text, flags=re.MULTILINE)
    if m_uf:
        uf_candidate = m_uf.group(1).upper()
        if uf_candidate in {
            "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA",
            "MT", "MS", "MG", "PA", "PB", "PR", "PE", "PI", "RJ", "RN",
            "RS", "RO", "RR", "SC", "SP", "SE", "TO",
        }:
            uf = uf_candidate

    municipio = ""
    m_mun = re.search(r"MUNICIPIO\s*\n\s*([^\n]+)", text, flags=re.IGNORECASE)
    if m_mun:
        municipio = re.sub(r"\s+", " ", m_mun.group(1)).strip()

    def _format_cnae(cnae_raw: str) -> str:
        digits = re.sub(r"\D", "", cnae_raw or "")
        if len(digits) == 7:
            return f"{digits[:2]}.{digits[2:4]}-{digits[4]}/{digits[5:]}"
        return re.sub(r"\s+", " ", str(cnae_raw or "")).strip()

    def _parse_cnae_line(line: str) -> tuple[str, str] | None:
        clean = re.sub(r"\s+", " ", str(line or "")).strip(" -\t")
        if not clean:
            return None
        m_line = re.search(r"(\d{2}\.?\d{2}[-\.]?\d[\/-]?\d{2})\s*[-–—:]?\s*(.*)", clean)
        if not m_line:
            return None
        codigo = _format_cnae(m_line.group(1))
        descricao = re.sub(r"\s+", " ", m_line.group(2)).strip(" -\t")
        return codigo, descricao

    texto_norm = text.replace("\r", "")
    cnae_principal_codigo = ""
    cnae_principal_descricao = ""
    cnaes_secundarios: list[dict] = []

    m_pri = re.search(
        r"ATIVIDADE\s+ECON[OÔ]MICA\s+PRINCIPAL\s*\n\s*([^\n]+)",
        texto_norm,
        flags=re.IGNORECASE,
    )
    if m_pri:
        parsed = _parse_cnae_line(m_pri.group(1))
        if parsed:
            cnae_principal_codigo, cnae_principal_descricao = parsed

    m_sec = re.search(
        r"ATIVIDADES?\s+ECON[OÔ]MICAS?\s+SECUND[AÁ]RIAS\s*(.*?)"
        r"(?:\n\s*(?:QUADRO\s+E\s+SOCIOS|NATUREZA\s+JURIDICA|LOGRADOURO|NUMERO|COMPLEMENTO|"
        r"CEP|MUNICIPIO|UF|ENDERECO\s+ELETRONICO|TELEFONE)\b|$)",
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

    # Remove duplicados por codigo+descricao preservando ordem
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
    if not cliente.get("cert_path") or not Path(cliente["cert_path"]).exists():
        return jsonify({"ok": False, "erro": "Certificado digital não cadastrado para este cliente."}), 400

    data     = request.get_json(force=True)
    senha    = str(data.get("cert_senha", "")).strip()
    if not senha:
        senha = _decrypt_cert_password(str(cliente.get("cert_password_enc", "")))
    if not senha:
        return jsonify({"ok": False, "erro": "Senha do certificado não informada e não cadastrada para este cliente."}), 400
    mes_ano  = data.get("mes_ano", "").strip()   # "YYYY-MM" ou ""
    ult_nsu  = cliente.get("ult_nsu", "0")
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

    # Só persiste NSU quando NÃO está filtrando por mês
    # (filtro por mês faz scan desde 0, não queremos sobrescrever a posição)
    if not mes_ano and result.get("ult_nsu"):
        clientes[idx]["ult_nsu"] = result["ult_nsu"]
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

        result = baixar_nfes(
            cnpj=cnpj,
            uf=cliente.get("uf", "SP"),
            pfx_path=cliente["cert_path"],
            pfx_password=senha_cliente,
            output_dir=pasta,
            ult_nsu=cliente.get("ult_nsu", "0"),
            tp_amb=cliente.get("tp_amb", "1"),
            mes_ano=mes_ano,
        )

        notas = int(result.get("notas_baixadas") or 0)
        total_notas += notas

        if not mes_ano and result.get("ult_nsu"):
            clientes[idx]["ult_nsu"] = result["ult_nsu"]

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
