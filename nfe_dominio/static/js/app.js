/**
 * app.js – Alpine.js data function for NF-e → Domínio web interface.
 * Must be loaded BEFORE alpinejs cdn.min.js (which uses defer).
 */

function app() {
  return {
    // ── Navigation ─────────────────────────────────────────────
    page: 'dashboard',          // 'dashboard' | 'regras' | 'processar' | 'simulador'
    tab:  'cfop',               // active rules tab
    processTab: 'pasta',        // 'pasta' | 'upload'

    // ── Dashboard ──────────────────────────────────────────────
    stats:  { cfop: '…', forn: '…', esp: '…', padrao: '…' },
    recent: [],

    // ── Rules ──────────────────────────────────────────────────
    rules:       null,
    rulesLoaded: false,
    savingRules: false,
    saveMsg:     '',
    saveOk:      false,
    rawJson:     '',
    jsonError:   '',

    // ── Rule add-forms ─────────────────────────────────────────
    formCfop:     { descricao: '', cfop: '', acumulador: '' },
    formFornCfop: { descricao: '', cnpj: '', cfop: '', acumulador: '' },
    formForn:     { descricao: '', cnpj: '', acumulador: '' },
    formCfopNcm:  { descricao: '', cfop: '', ncm: '', acumulador: '' },
    formEsp:      { descricao: '', cnpj: '', cfop: '', ncm: '', acumulador: '' },

    // ── Processing ─────────────────────────────────────────────
    pastaXml:   '',
    encoding:   'cp1252',
    processing: false,
    result:     null,
    dragOver:   false,

    // ── Simulator ──────────────────────────────────────────────
    simCnpj:    '',
    simCfop:    '',
    simNcm:     '',
    simResult:  null,
    simLoading: false,
    // ── IA ────────────────────────────────────────────────────────────────
    iaStatus:    null,      // { disponivel, modelos, url, provedor }
    iaModel:     'openai/gpt-4.1',  // selected model (GitHub Models default)
    iaItens:     [],        // items without rules from last processing
    iaSugestoes: [],        // AI suggestions
    iaModo:      null,      // 'github' | 'ollama' | 'heuristica'
    iaAviso:     '',
    iaLoading:   false,
    iaSalvoMsg:  '',
    iaManualCfop: '',
    iaManualNcm:  '',
    iaManualDesc: '',

    // ══════════════════════════════════════════════════════════
    // Init
    // ══════════════════════════════════════════════════════════

    async init() {
      await this.loadStats();
      this.loadIaStatus();   // non-blocking
    },


    // ══════════════════════════════════════════════════════════
    // Dashboard
    // ══════════════════════════════════════════════════════════

    async loadStats() {
      try {
        const [s, r] = await Promise.all([
          fetch('/api/stats').then(r => r.json()),
          fetch('/api/recent').then(r => r.json()),
        ]);
        this.stats  = s;
        this.recent = r;
      } catch (e) {
        console.error('loadStats:', e);
      }
    },


    // ══════════════════════════════════════════════════════════
    // Rules
    // ══════════════════════════════════════════════════════════

    async loadRules() {
      if (this.rulesLoaded) return;
      this.rules = null;
      try {
        const data = await fetch('/api/regras').then(r => r.json());
        this._cleanRules(data);
        this.rules       = data;
        this.rawJson     = JSON.stringify(data, null, 2);
        this.rulesLoaded = true;
      } catch (e) {
        console.error('loadRules:', e);
      }
    },

    async forceReloadRules() {
      this.rulesLoaded = false;
      this.rules       = null;
      await this.loadRules();
    },

    /** Remove example / disabled entries that come from the default JSON. */
    _cleanRules(data) {
      const keys = [
        'regras_por_cfop', 'regras_por_cfop_ncm',
        'regras_por_fornecedor', 'regras_por_fornecedor_cfop',
        'regras_por_fornecedor_ncm', 'regras_especificas',
      ];
      for (const k of keys) {
        if (Array.isArray(data[k])) {
          data[k] = data[k].filter(r => r._ativo !== false && !r._exemplo);
        } else {
          data[k] = [];
        }
      }
    },

    syncRawJson() {
      this.rawJson  = JSON.stringify(this.rules, null, 2);
      this.jsonError = '';
    },

    applyRawJson() {
      try {
        const parsed  = JSON.parse(this.rawJson);
        this.rules    = parsed;
        this.jsonError = '';
        this._showMsg(true, 'JSON aplicado! Clique em "Salvar Regras" para persistir.');
      } catch (e) {
        this.jsonError = 'JSON inválido: ' + e.message;
      }
    },

    async saveRules() {
      this.savingRules = true;
      this.saveMsg     = '';
      try {
        const r = await fetch('/api/regras', {
          method:  'POST',
          headers: { 'Content-Type': 'application/json' },
          body:    JSON.stringify(this.rules),
        }).then(r => r.json());
        this._showMsg(r.ok, r.message);
        if (r.ok) await this.loadStats();
      } catch (e) {
        this._showMsg(false, 'Erro ao salvar: ' + e.message);
      } finally {
        this.savingRules = false;
      }
    },

    _showMsg(ok, msg) {
      this.saveOk  = ok;
      this.saveMsg = msg;
      setTimeout(() => this.saveMsg = '', 4000);
    },

    // ── Helper: split comma-separated string into trimmed array ──
    toArr(str) {
      return (str || '').split(',').map(s => s.trim()).filter(Boolean);
    },

    // ── Add rule helpers ──────────────────────────────────────

    addCfopRule() {
      const f = this.formCfop;
      if (!f.cfop || !f.acumulador) return;
      this.rules.regras_por_cfop.push({
        descricao:   f.descricao,
        cfop:        this.toArr(f.cfop),
        acumulador:  parseInt(f.acumulador),
      });
      this.formCfop = { descricao: '', cfop: '', acumulador: '' };
    },

    addFornCfopRule() {
      const f = this.formFornCfop;
      if (!f.cnpj || !f.cfop || !f.acumulador) return;
      this.rules.regras_por_fornecedor_cfop.push({
        descricao:  f.descricao,
        cnpj:       f.cnpj.replace(/\D/g, ''),
        cfop:       this.toArr(f.cfop),
        acumulador: parseInt(f.acumulador),
      });
      this.formFornCfop = { descricao: '', cnpj: '', cfop: '', acumulador: '' };
    },

    addFornRule() {
      const f = this.formForn;
      if (!f.cnpj || !f.acumulador) return;
      this.rules.regras_por_fornecedor.push({
        descricao:  f.descricao,
        cnpj:       f.cnpj.replace(/\D/g, ''),
        acumulador: parseInt(f.acumulador),
      });
      this.formForn = { descricao: '', cnpj: '', acumulador: '' };
    },

    addCfopNcmRule() {
      const f = this.formCfopNcm;
      if (!f.cfop || !f.ncm || !f.acumulador) return;
      this.rules.regras_por_cfop_ncm.push({
        descricao:  f.descricao,
        cfop:       this.toArr(f.cfop),
        ncm:        this.toArr(f.ncm),
        acumulador: parseInt(f.acumulador),
      });
      this.formCfopNcm = { descricao: '', cfop: '', ncm: '', acumulador: '' };
    },

    addEspRule() {
      const f = this.formEsp;
      if (!f.cnpj || !f.cfop || !f.ncm || !f.acumulador) return;
      this.rules.regras_especificas.push({
        descricao:  f.descricao,
        cnpj:       f.cnpj.replace(/\D/g, ''),
        cfop:       this.toArr(f.cfop),
        ncm:        this.toArr(f.ncm),
        acumulador: parseInt(f.acumulador),
      });
      this.formEsp = { descricao: '', cnpj: '', cfop: '', ncm: '', acumulador: '' };
    },

    deleteRule(type, idx) {
      if (!confirm('Remover esta regra?')) return;
      this.rules[type].splice(idx, 1);
    },


    // ══════════════════════════════════════════════════════════
    // Processing
    // ══════════════════════════════════════════════════════════

    async processar() {
      if (!this.pastaXml.trim()) return;
      this.processing = true;
      this.result     = null;
      try {
        this.result = await fetch('/api/processar', {
          method:  'POST',
          headers: { 'Content-Type': 'application/json' },
          body:    JSON.stringify({ pasta_xml: this.pastaXml, encoding: this.encoding }),
        }).then(r => r.json());
        if (this.result.ok) await this.loadStats();
      } catch (e) {
        this.result = { ok: false, message: 'Erro de conexão: ' + e.message };
      } finally {
        this.processing = false;
      }
    },

    async processarUpload(event) {
      const files = event.target.files;
      if (!files || files.length === 0) return;
      await this._uploadFiles(files);
      event.target.value = '';   // reset input so same files can be re-selected
    },

    handleDrop(event) {
      this.dragOver = false;
      const files = [...event.dataTransfer.files].filter(f => f.name.toLowerCase().endsWith('.xml'));
      if (files.length === 0) return;
      this._uploadFiles(files);
    },

    async _uploadFiles(files) {
      this.processing = true;
      this.result     = null;
      const fd = new FormData();
      for (const f of files) fd.append('xmls', f);
      fd.append('encoding', this.encoding);
      try {
        this.result = await fetch('/api/processar/upload', { method: 'POST', body: fd }).then(r => r.json());
        if (this.result.ok) await this.loadStats();
      } catch (e) {
        this.result = { ok: false, message: 'Erro de conexão: ' + e.message };
      } finally {
        this.processing = false;
      }
    },


    // ══════════════════════════════════════════════════════════
    // Simulator
    // ══════════════════════════════════════════════════════════

    async testar() {
      if (!this.simCfop.trim()) return;
      this.simLoading = true;
      this.simResult  = null;
      try {
        this.simResult = await fetch('/api/testar', {
          method:  'POST',
          headers: { 'Content-Type': 'application/json' },
          body:    JSON.stringify({ cnpj: this.simCnpj, cfop: this.simCfop, ncm: this.simNcm }),
        }).then(r => r.json());
      } catch (e) {
        this.simResult = { acumulador: '?', motivo: 'Erro: ' + e.message };
      } finally {
        this.simLoading = false;
      }
    },


    // ══════════════════════════════════════════════════════════
    // IA
    // ════════════════════════════════════════════════════════

    async loadIaStatus() {
      try {
        const s = await fetch('/api/ia/status').then(r => r.json());
        this.iaStatus = s;
        // Prefere GitHub Models; senão pega o primeiro disponível
        if (s.disponivel) {
          if (s.github && s.github.disponivel) {
            this.iaModel = s.github.modelo;
          } else if (s.modelos.length > 0) {
            this.iaModel = s.modelos[0];
          }
        }
      } catch (e) {
        this.iaStatus = { disponivel: false, modelos: [], provedor: 'nenhum' };
      }
    },

    async iaAnalisar() {
      if (!this.iaItens.length) return;
      this.iaLoading   = true;
      this.iaSugestoes = [];
      this.iaModo      = null;
      this.iaAviso     = '';
      try {
        const r = await fetch('/api/ia/sugerir', {
          method:  'POST',
          headers: { 'Content-Type': 'application/json' },
          body:    JSON.stringify({ itens: this.iaItens, model: this.iaModel }),
        }).then(r => r.json());

        if (r.ok) {
          // Mark all suggestions as pending
          this.iaSugestoes = r.sugestoes.map(s => ({ ...s, _aceito: false, _rejeitado: false }));
          this.iaModo      = r.modo;
          this.iaAviso     = r.aviso || '';
        } else {
          this.iaAviso = r.message || 'Erro desconhecido';
        }
      } catch (e) {
        this.iaAviso = 'Erro de conexão: ' + e.message;
      } finally {
        this.iaLoading = false;
      }
    },

    iaAceitar(idx) {
      const s = this.iaSugestoes[idx];
      s._aceito = true;
    },

    iaRejeitar(idx) {
      this.iaSugestoes[idx]._rejeitado = true;
    },

    iaAceitarTodas() {
      this.iaSugestoes.forEach(s => {
        if (!s._rejeitado) s._aceito = true;
      });
    },

    async iaSalvarRegras() {
      // Ensure rules are loaded
      if (!this.rulesLoaded) await this.loadRules();

      const aceitas = this.iaSugestoes.filter(s => s._aceito);
      if (!aceitas.length) return;

      for (const s of aceitas) {
        const tipo = s.tipo_regra || 'cfop';
        const acum = parseInt(s.acumulador);

        if (tipo === 'cfop' && s.cfops && s.cfops.length > 0) {
          // Check if CFOPs already covered by existing rule
          const cfopsNovos = s.cfops.filter(
            c => !this.rules.regras_por_cfop.some(r => r.cfop.includes(c))
          );
          if (cfopsNovos.length > 0) {
            this.rules.regras_por_cfop.push({
              descricao:  s.motivo,
              cfop:       cfopsNovos,
              acumulador: acum,
            });
          }

        } else if (tipo === 'cfop_ncm' && s.cfops && s.ncms) {
          this.rules.regras_por_cfop_ncm.push({
            descricao:  s.motivo,
            cfop:       s.cfops,
            ncm:        s.ncms,
            acumulador: acum,
          });

        } else if ((tipo === 'fornecedor_cfop' || tipo === 'forn_cfop') && s.cnpj && s.cfops) {
          this.rules.regras_por_fornecedor_cfop.push({
            descricao:  s.motivo,
            cnpj:       s.cnpj.replace(/\D/g, ''),
            cfop:       s.cfops,
            acumulador: acum,
          });
        }
      }

      await this.saveRules();
      this.iaSalvoMsg = `${aceitas.length} regra(s) adicionada(s) e salvas!`;
      setTimeout(() => this.iaSalvoMsg = '', 4000);
      // Clear accepted suggestions
      this.iaSugestoes = this.iaSugestoes.filter(s => !s._aceito);
      // Reload itens_sem_regra from recent
      this._carregarItensIa();
    },

    _carregarItensIa() {
      // Load unmatched items from the most recent processing result
      if (this.recent.length > 0) {
        this.iaItens = this.recent[0].itens_sem_regra || [];
      }
    },

    iaAdicionarManual() {
      if (!this.iaManualCfop.trim()) return;
      this.iaItens.push({
        cfop:         this.iaManualCfop.trim(),
        ncm:          this.iaManualNcm.trim(),
        x_prod:       this.iaManualDesc.trim(),
        cnpj:         '',
        razao_social: '',
      });
      this.iaManualCfop  = '';
      this.iaManualNcm   = '';
      this.iaManualDesc  = '';
    },


    // ════════════════════════════════════════════════════════
    // Navigation
    // ════════════════════════════════════════════════════════

    setPage(p) {
      this.page = p;
      if (p === 'regras') this.loadRules();
      if (p === 'ia') {
        this.loadIaStatus();
        this._carregarItensIa();
      }
    },

    setTab(t) {
      this.tab = t;
      if (t === 'json' && this.rules) this.syncRawJson();
    },
  };
}
