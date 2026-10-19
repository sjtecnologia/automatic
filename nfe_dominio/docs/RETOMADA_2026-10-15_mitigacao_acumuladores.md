# Retomada — Mitigação de itens sem acumulador na prévia do lote

**Data:** 2026-10-15
**Contexto:** sessão interrompida por reinício de máquina (retomar depois).
**Objetivo:** reduzir a quantidade de itens com acumulador ausente/`[Padrão]=0` no
fluxo de XMLs em lote, minimizando intervenção humana, **sem afrouxar as travas
fiscais**.

---

## 1. Objetivo e decisões (originais)

O usuário recusou prosseguir com a finalização do TXT ("não quero que prossiga") e
pediu:

> "quero que ajuste o sistema para mitigar a quantidade de itens sem acumuladores
> ou com o acumulador padrão 0, para evitar ao máximo a intervenção humana neste
> processo."

Restrições explícitas:
- Usar a pasta base de Configurações: `/mnt/sjudas-onedrive/08 - XMLS`.
- **NÃO** modificar `config/settings.json` nem `config/regras.json`.

Decisões tomadas (via ferramenta de perguntas):
| Tema | Decisão |
|---|---|
| Transferências | Rota coringa por **empresa + CFOP** |
| Finalidade | Mapeamento **natureza → acumulador** configurável |
| Mitigações seguras | Todas as 3: remover teto `max_items=120`; não truncar `itens_sem_regra`; cachear `_load_clients()`/`_load_rules()` |

**Decisão fiscal pendente do usuário:** os *valores* de acumulador (transferências e
natureza) são decisão do contador — não foram escolhidos pelo agente. O
comportamento estrito segue como padrão.

---

## 2. Análise da prévia `2026-10` (base)

- 5.242 itens, 957 pendências; após auto-fill restaram **710 sem acumulador**:
  - `TRANSFERENCIA_SEM_REGRA`: **596**
  - `FINALIDADE_OBRIGATORIA`: **114**
- As 596 transferências colapsam em **38 rotas distintas**, todas **intra-empresa**
  (mesma raiz de CNPJ de 8 dígitos). Com coringa "empresa-raiz + CFOP de entrada"
  → **exatamente 4 regras**:
  | empresa (raiz) | CFOP entrada | itens |
  |---|---|---|
  | `04437575` | `1152` | 451 |
  | `52087749` | `1152` | 86 |
  | `01562725` | `2151` | 33 |
  | `51993192` | `1152` | 26 |
- Os 114 `FINALIDADE_OBRIGATORIA` (CFOPs 5105, 5106, 5901/5910, 1909 sem regra
  contextual) mapeiam para as naturezas:

  | CFOP saída | CFOP entrada | natureza |
  |---|---|---|
  | 5105 | 1105 | `industrializacao` |
  | 5106 | 1106 | `compra_comercializacao` |
  | 5901 | 1901 | `remessa_retorno` |
  | 1909 | 1909 | `remessa_retorno` |
  | 5910 | 1910 | `bonificacao` |

  (1152/2151 → `transferencia`: resolvem por **rota**, não por natureza.)

---

## 3. O que foi implementado

### 3.1 `src/transferencias.py` — rotas com coringa
- `_match_cnpj(padrao, valor) -> int`: `""` = qualquer (score 0); exato (score 2);
  raiz de 8 dígitos casa filial de 14 dígitos (score 1); `-1` = não casa.
- `_match_cfop`, `_especificidade_rota` (soma de scores; `-1` = não casa).
- `buscar_rota` reescrito: escolhe a rota **mais específica** ativa; rotas inativas
  são ignoradas, mas retorna a inativa mais específica apenas para erro informativo.
- Docstring atualizada com a regra dos coringas.
- `registrar_rota` **já** aceitava origem/destino vazios (nada a mudar).

### 3.2 `config/rotas_transferencia.json` (NOVO)
Arquivo de rotas com `rotas: []` e `_instrucoes` documentando o formato coringa.

### 3.3 `config/natureza_acumulador.json` (NOVO)
Mapa opt-in `natureza → acumulador`, com `mapa: {}` e `_instrucoes`. `transferencia`
é ignorada de propósito.

### 3.4 `app.py`
- `NATUREZA_ACUM_PATH` + import de `_validar_compatibilidade` e
  `_NATUREZA_TRANSFERENCIA` (de `src.natureza_fiscal`).
- Cache JSON por **mtime/tamanho** (`_read_json_cached`, retorna `deepcopy`),
  reaproveitado por `_load_rules`/`_load_clients`.
- `_load_natureza_acumulador()` — normaliza `mapa` para `{str: int}`, ignora inválidos.
- `_sugestao_por_natureza(natureza, cfop, cfop_entrada="")` — retorna `dict` ou `None`.
  Descartada se: natureza vazia, `transferencia`, sem mapeamento, código inexistente/
  inativo/inválido, ou incompatível com o CFOP (`_validar_compatibilidade`).
- `_sugerir_ajuste_revisao(...)`: novos kwargs `natureza`, `cfop_entrada`, `regras`,
  `clientes`, `engine`; **curto-circuito** da natureza ANTES da IA.
- `_auto_fill_review_rows_with_ai(...)`: `max_items=0` (default) = analisa TODAS as
  pendências; compartilha um único `RulesEngine` e contexto de clientes.
- Removidos truncamentos de `itens_sem_regra` (o limite restante vale só para o
  *prompt* da IA: `_IA_PROMPT_MAX_ITENS` / env `NFE_IA_PROMPT_MAX_ITENS`, default 120).
- Prévia do lote passa a expor `transferencias_sem_rota` (agrupado por empresa+CFOP).
- Endpoints `GET/POST /api/rotas-transferencia` existem e validam via catálogo oficial.

### 3.5 `src/rules_engine.py`
- Cache de config módulo-nível `_load_config_shared` (mtime/tamanho, retorna
  `deepcopy`); `RulesEngine._load` usa esse cache.

### 3.6 Bug real corrigido (`app.py:~8778`)
`/api/clientes/<cnpj>/limpar-xmls-saida` chamava **`_load_clientes()`** (inexistente)
→ `NameError` → HTTP 500. Corrigido para **`_load_clients()`**. `ruff --select F821`
agora passa limpo.

---

## 4. Testes

- `tests/test_natureza_acumulador.py` (**NOVO**, 29 testes): loader, cache/
  revalidação, `_sugestao_por_natureza` (mapeado, vazio, transferência ignorada,
  código inválido, incompatível, cfop_entrada explícito), curto-circuito da IA em
  `_sugerir_ajuste_revisao`, `_auto_fill_review_rows_with_ai` sem teto (>120) e com
  `max_items` explícito.
- `tests/test_fiscal_pipeline.py`: **+4** testes de rota coringa (raiz, exato>coringa,
  inativa ignorada, cfop divergente pendência).
- `tests/test_preview_review_rows.py`: **+2** — garante que a prévia NÃO reintroduz
  `max_items=120`; regressão do endpoint `limpar-xmls-saida`.
- **`python -m pytest -q` → 138 passed** (antes da sessão era 103; +4 wildcard já
  contabilizados, +29 natureza, +2 preview = 138).
- `ruff check app.py --select F821` → **All checks passed**.
- `ruff` global acusa ~209 avisos, quase todos legados em `app.py` (BLE001, DTZ003,
  etc.) — não introduzidos nesta sessão.

### Arquivos de teste não-rastreados que já existiam (NÃO foram criados nesta sessão)
- `tests/test_contexto_acumuladores.py` — regressão do loader de `acumuladores.json`
  (lista x formato legado) usado pela IA.
- `tests/test_infer_item_usage.py` — regressão do `NameError` de `cfop_consumo_prod`.

Ambos passam. Preservar.

---

## 5. Invariantes fiscais preservadas (NÃO quebrar)

- Transferência sem rota **deve** ficar pendente e **nunca** sugerir acumulador de
  compra.
- Conflito de regras de mesma prioridade **deve** ficar pendente.
- `fiscal_pipeline` rejeita `[Padrão]` (acumulador_padrao 0) como
  `FINALIDADE_OBRIGATORIA`; o mapeamento por natureza é o override opt-in.
- Frontend: `static/js/app.js` `reviewHasInvalidAccumulator()` bloqueia quando alguma
  linha tem `acumulador_novo <= 0`. O auto-fill preenche `acumulador_novo`.
- Não existe UI JS para `rotas-transferencia` (só API/arquivo).

---

## 6. Estado atual do repositório (não commitado)

Branch com mudanças **não commitadas** (nada commitado/pushado):
```
 M nfe_dominio/app.py
 M nfe_dominio/src/rules_engine.py
 M nfe_dominio/src/transferencias.py
 M nfe_dominio/tests/test_fiscal_pipeline.py
 M nfe_dominio/tests/test_preview_review_rows.py
?? nfe_dominio/config/natureza_acumulador.json
?? nfe_dominio/config/rotas_transferencia.json
?? nfe_dominio/tests/test_natureza_acumulador.py
?? nfe_dominio/tests/test_contexto_acumuladores.py   (pré-existente, preservar)
?? nfe_dominio/tests/test_infer_item_usage.py        (pré-existente, preservar)
```
Também aparecem modificados `__pycache__/*.pyc` e `.DS_Store` (ignorar).

Último commit: `f435462 Substitui GitHub Models por OpenRouter com modelos free`
(2026-10-08).

---

## 7. Como retomar / comandar

```bash
cd /Volumes/Projects/automatic/nfe_dominio

# Testes
python -m pytest -q                       # esperado: 138 passed

# Checagem de imports/NameError
python -c "import app"

# Lint de nomes indefinidos
ruff check app.py --select F821

# Prévia do lote (o artefato fica em .tmp/lote_previews/stage_*)
# Reexecutar a prévia de 2026-10 e ler o novo campo
# "transferencias_sem_rota" (empresa_cnpj, empresa_raiz, cfop_entrada, itens).
```

Artefato de prévia anterior (pode ter expirado — 24h):
- stage `nfe_dominio/.tmp/lote_previews/stage_c65ba41cffa5`, token `727a266e5615`
- saída completa: `/private/var/folders/9q/v9g13vps3jd91mt_37627_cr0000gn/T/opencode/preview_result.json`

---

## 8. Próximos passos (pendente)

1. **Definir os valores de acumulador** (decisão fiscal do contador):
   - Transferências → 4 rotas coringa (tabela da seção 2), cadastrar via
     `POST /api/rotas-transferencia` ou editando `config/rotas_transferencia.json`.
     O acumulador de transferência é o tipo `transferencia` (ex.: `3003`).
   - Natureza → preencher `mapa` em `config/natureza_acumulador.json`, ex.:
     ```json
     {"mapa": {"industrializacao": 0, "compra_comercializacao": 0,
                "remessa_retorno": 0, "bonificacao": 0}}
     ```
     (substituir `0` pelos códigos oficiais).
2. **Reexecutar a prévia de `2026-10`** e confirmar a queda das pendências; usar o
   campo `transferencias_sem_rota` para validar/regenerar a tabela de rotas.
3. (Opcional) Commit das mudanças.
4. (Opcional) UI para cadastro de rotas de transferência.

---

## 9. Notas de ambiente (macOS)

- `/mnt/sjudas-onedrive/08 - XMLS` **não existe no macOS**. O share SMB pode estar
  montado em:
  `/private/var/folders/9q/v9g13vps3jd91mt_37627_cr0000gn/T/opencode/sjudas_od`.
- Avisos em runtime são esperados e inofensivos: `NFE_SECRET_KEY não configurada` e
  `[CERT-MIGRATE] ...`.
- Avisos de `DeprecationWarning: datetime.utcnow()` vêm de `src/transferencias.py:241`
  (pré-existentes).

---

## 10. Arquivos-chave

| Arquivo | Papel |
|---|---|
| `src/transferencias.py` | `buscar_rota` com coringa, `registrar_rota`, `resolver_transferencia` |
| `app.py` | prévia do lote, `_sugerir_ajuste_revisao`, `_auto_fill_review_rows_with_ai`, `_sugestao_por_natureza`, `_load_natureza_acumulador`, `_read_json_cached`, `_load_rules`/`_load_clients`, `POST /api/rotas-transferencia` |
| `src/rules_engine.py` | `_load_config_shared`, `explain_accumulator*` (fallback `[Padrão]`) |
| `src/fiscal_pipeline.py` | `avaliar_item` (roteia transferências; `[Padrão]`→`FINALIDADE_OBRIGATORIA`) |
| `src/cfop_acumulador_validator.py` | `validar_compatibilidade`, `_MATRIZ` |
| `src/acumuladores_catalog.py` | `validar_acumulador`, `acumulador_permitido_para_cfop`, `tipo_de` |
| `src/natureza_fiscal.py` | `classificar_natureza`, constantes de natureza |
| `config/natureza_acumulador.json` | mapa opt-in natureza→acumulador |
| `config/rotas_transferencia.json` | rotas de transferência (coringa) |
| `config/regras.json` | **NÃO modificar** |
| `config/settings.json` | **NÃO modificar** |
| `tests/test_natureza_acumulador.py` | testes do mapeamento natureza |
| `tests/test_fiscal_pipeline.py` | invariantes fiscais + rotas coringa |
| `tests/test_preview_review_rows.py` | testes nível-app (auto-fill sem teto, endpoint) |
| `static/js/app.js` | gate `reviewHasInvalidAccumulator()` no frontend |
