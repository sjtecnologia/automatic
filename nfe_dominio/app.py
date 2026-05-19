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
from pathlib import Path

from flask import Flask, jsonify, render_template, request, send_file

# ── path setup ──────────────────────────────────────────────────────────────
import sys
sys.path.insert(0, str(Path(__file__).parent))

from src.nfe_parser import ItemNFe, NotaFiscal, parse_nfe_xml
from src.rules_engine import RulesEngine
from src.dominio_generator import gerar_txt
from datetime import datetime
import urllib.request
import urllib.error

# ── Flask app ────────────────────────────────────────────────────────────────
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024   # 200 MB

RULES_PATH = Path(__file__).parent / "config" / "regras.json"
TMP_DIR    = Path(__file__).parent / ".tmp"
TMP_DIR.mkdir(exist_ok=True)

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


@app.get("/api/stats")
def api_stats():
    r = _load_rules()
    forn = sum(
        len(r.get(k, []))
        for k in ("regras_por_fornecedor", "regras_por_fornecedor_cfop", "regras_por_fornecedor_ncm")
    )
    return jsonify({
        "cfop":   len(r.get("regras_por_cfop", [])),
        "forn":   forn,
        "esp":    len(r.get("regras_especificas", [])),
        "padrao": r.get("acumulador_padrao", 0),
    })


@app.get("/api/recent")
def api_recent():
    return jsonify(_recent[-10:][::-1])


@app.get("/api/regras")
def api_regras_get():
    return jsonify(_load_rules())


@app.post("/api/regras")
def api_regras_post():
    data = request.get_json(force=True)
    try:
        _save_rules(data)
        return jsonify({"ok": True, "message": "Regras salvas com sucesso!"})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500


@app.post("/api/testar")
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


def _prompt_sugerir(itens: list, acum_ctx: str) -> str:
    linhas = [
        f'{i}. CFOP={it.get("cfop","?")}  NCM={it.get("ncm","?")}  '
        f'Produto="{it.get("x_prod","")}"  Fornecedor="{it.get("razao_social","")}"'
        for i, it in enumerate(itens, 1)
    ]
    return (
        "Você é especialista em escrita fiscal brasileira. Determine o acumulador correto "
        "do Domínio Contábil para cada item de NF-e abaixo.\n\n"
        f"ACUMULADORES CONFIGURADOS:\n{acum_ctx}\n\n"
        "GUIA DE CFOPs: 1102/2102=mercadoria revenda, 1101/2101=matéria-prima, "
        "1551/2551=ativo imobilizado, 1556/2556/1403/2403=uso e consumo, "
        "1201/2201=devolução, 3xxx=importação.\n\n"
        "ITENS A CLASSIFICAR:\n" + "\n".join(linhas) + "\n\n"
        "Responda SOMENTE com JSON array válido (sem texto adicional):\n"
        '[{"item":1,"acumulador":1,"motivo":"explicação",'
        '"tipo_regra":"cfop","cfops":["1102"],"ncms":[],"cnpj":""}]'
    )


def _sugestoes_heuristicas(itens: list, regras: dict) -> list:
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
        result.append({
            "item":       i,
            "acumulador": acum,
            "motivo":     f"Heurística | CFOP {cfop}: {hint}",
            "tipo_regra": "cfop",
            "cfops":      [cfop] if cfop else [],
            "ncms":       [it.get("ncm", "")] if it.get("ncm") else [],
            "cnpj":       "",
            "confianca":  "media" if cfop in cfop_acum else "baixa",
        })
    return result


@app.get("/api/ia/status")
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
def ia_sugerir():
    data  = request.get_json(force=True)
    itens = data.get("itens", [])
    model = data.get("model", GH_MODEL)

    if not itens:
        return jsonify({"ok": False, "message": "Nenhum item para analisar."}), 400

    regras = _load_rules()
    ctx    = _acum_context(regras)
    prompt = _prompt_sugerir(itens, ctx)

    # 1. GitHub Models (preferencial quando token configurado)
    if _github_available():
        try:
            raw   = _github_generate(prompt, model if model == GH_MODEL or model.startswith("openai/") else GH_MODEL)
            match = re.search(r"\[.*\]", raw, re.DOTALL)
            if not match:
                raise ValueError("GitHub Models não retornou JSON array válido")
            sugestoes = json.loads(match.group())
            return jsonify({"ok": True, "sugestoes": sugestoes, "modo": "github"})
        except Exception as exc:
            pass  # cai para Ollama ou heurística

    # 2. Ollama (fallback local)
    try:
        raw   = _ollama_generate(prompt, model)
        match = re.search(r"\[.*\]", raw, re.DOTALL)
        if not match:
            raise ValueError("Ollama não retornou JSON array válido")
        sugestoes = json.loads(match.group())
        return jsonify({"ok": True, "sugestoes": sugestoes, "modo": "ollama"})
    except Exception as exc:
        # 3. Heurística pura
        sugestoes = _sugestoes_heuristicas(itens, regras)
        return jsonify({"ok": True, "sugestoes": sugestoes,
                        "modo": "heuristica", "aviso": str(exc)})


# ── startup ──────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import threading
    import webbrowser

    port = 5050
    print(f"\n{'═' * 50}")
    print(f"  NF-e → Domínio  │  http://localhost:{port}")
    print(f"{'═' * 50}\n")
    threading.Timer(1.2, lambda: webbrowser.open(f"http://localhost:{port}")).start()
    app.run(debug=False, port=port, host="127.0.0.1")
