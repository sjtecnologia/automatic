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

    // ── Auth ───────────────────────────────────────────────
    authUser: null,
    authUsername: '',
    authPassword: '',
    authErr: '',
    authLoading: false,

    // ── Dashboard ──────────────────────────────────────────────
    stats:  { cfop: '…', forn: '…', esp: '…', padrao: '…' },
    recent: [],
    iaMetricasLoading: false,
    iaMetricasDays: 30,
    iaMetricasCnpj: '',
    iaMetricas: {
      total: 0,
      decididas: 0,
      aceitos: 0,
      rejeitados: 0,
      pendentes: 0,
      taxa_aceite: 0,
      top_cfop: [],
      top_clientes: [],
      serie: [],
    },
    iaChartSeries: {
      aceitos: true,
      rejeitados: true,
      pendentes: false,
    },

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
    processClienteCnpj: '',
    pickingPastaXml: false,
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
    iaPromptLivre: '',
    iaContextoLivre: '',
    iaClientesSelecionados: [],
    iaFiltrarPorClientes: false,
    iaClienteContextCnpj: '',
    iaClienteContextLoading: false,
    iaClienteContextInfo: null,
    iaClienteContextoAuto: '',
    iaPipelineLoading: false,
    iaPipelineResult: null,
    iaGerarPromptLoading: false,
    iaGerarPromptTexto: '',
    iaGerarPromptCliente: '',
    iaGerarPromptNomeArquivo: '',
    iaGerarRegrasLoading: false,

    // ── Clientes ──────────────────────────────────────────────
    clientes:      [],
    clienteForm:   {
      id: null,
      cnpj: '',
      razao_social: '',
      uf: 'SP',
      municipio: '',
      cnae_principal_codigo: '',
      cnae_principal_descricao: '',
      cnaes_secundarios_texto: '',
      tp_amb: '1',
      pasta_destino: '',
      ativo: true,
    },
    clienteSaving: false,
    clienteErr:    '',
    certFileNovo:  null,   // cert a enviar ao criar/editar cliente
    certSenhaNovo: '',
    pickingFolder: false,
    importBasePath: '',
    importPickLoading: false,
    importScanning: false,
    importApplying: false,
    importCandidates: [],
    importWarnings: [],
    importBaseUsed: '',
    importErr: '',
    importInfo: '',
    importCertificados: true,
    importUpdateExistingCerts: true,
    importUseSubfolder: true,
    importSubfolder: 'XML/NF-e',

    // ── Certificado ───────────────────────────────────────────
    certCnpj:    '',
    certFile:    null,
    certSenha:   '',
    certSaving:  false,
    certErr:     '',
    certOkMsg:   '',
    certInfo:    null,    // { titular, valido_ate, expirado }
    certTemCert: false,

    // ── Baixar SEFAZ ──────────────────────────────────────────
    baixarCnpj:   '',
    baixarSenha:  '',
    baixarModo:   'continuar',  // 'continuar' | 'mes'
    baixarMesAno: '',           // "YYYY-MM"
    baixarCooldownUntil: '',
    baixandoXml:  false,
    baixarResult: null,
    baixandoXmlLote: false,
    baixarLoteSenha: '',
    baixarLoteModo: 'continuar',
    baixarLoteMesAno: '',
    baixarLoteResult: null,
    baixarLoteTimeoutMs: 900000, // 15 min

    // ══════════════════════════════════════════════════════════
    // Init
    // ══════════════════════════════════════════════════════════

    async init() {
      await this.authCheck();
      if (!this.authUser) return;
      this.loadUiPrefs();
      await this.loadStats();
      this.loadIaStatus();   // non-blocking
      this.loadClientes();   // non-blocking
    },

    async authCheck() {
      try {
        const r = await fetch('/api/auth/me').then(x => x.json());
        this.authUser = r.ok ? (r.user || null) : null;
      } catch (e) {
        this.authUser = null;
      }
    },

    async authLogin() {
      if (!this.authUsername.trim() || !this.authPassword) return;
      this.authLoading = true;
      this.authErr = '';
      try {
        const r = await fetch('/api/auth/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ username: this.authUsername.trim(), password: this.authPassword }),
        }).then(x => x.json());
        if (!r.ok) {
          this.authErr = r.erro || 'Falha no login.';
          return;
        }
        this.authUser = r.user || null;
        this.authPassword = '';
        this.loadUiPrefs();
        await this.loadStats();
        this.loadIaStatus();
        this.loadClientes();
      } catch (e) {
        this.authErr = String(e);
      } finally {
        this.authLoading = false;
      }
    },

    async authLogout() {
      await fetch('/api/auth/logout', { method: 'POST' });
      this.authUser = null;
      this.authPassword = '';
      this.authErr = '';
    },

    uiPrefsStorageKey() {
      const user = (this.authUser && this.authUser.username) ? String(this.authUser.username) : 'anon';
      return `nfe_dominio_ui_prefs_${user}`;
    },

    loadUiPrefs() {
      const key = this.uiPrefsStorageKey();
      let raw = '';
      try {
        raw = localStorage.getItem(key) || '';
      } catch (e) {
        // fallback silencioso para sessionStorage
      }
      if (!raw) {
        try {
          raw = sessionStorage.getItem(key) || '';
        } catch (e) {
          raw = '';
        }
      }
      if (!raw) return;

      try {
        const prefs = JSON.parse(raw);
        if (prefs && typeof prefs === 'object') {
          const s = prefs.iaChartSeries || {};
          this.iaChartSeries.aceitos = s.aceitos !== undefined ? !!s.aceitos : this.iaChartSeries.aceitos;
          this.iaChartSeries.rejeitados = s.rejeitados !== undefined ? !!s.rejeitados : this.iaChartSeries.rejeitados;
          this.iaChartSeries.pendentes = s.pendentes !== undefined ? !!s.pendentes : this.iaChartSeries.pendentes;

          if (prefs.iaMetricasDays !== undefined) {
            const d = parseInt(prefs.iaMetricasDays, 10);
            if ([7, 30, 90, 180].includes(d)) this.iaMetricasDays = d;
          }
        }
      } catch (e) {
        // ignora preferências inválidas
      }
    },

    saveUiPrefs() {
      const key = this.uiPrefsStorageKey();
      const payload = {
        iaChartSeries: {
          aceitos: !!this.iaChartSeries.aceitos,
          rejeitados: !!this.iaChartSeries.rejeitados,
          pendentes: !!this.iaChartSeries.pendentes,
        },
        iaMetricasDays: this.iaMetricasDays,
      };
      const raw = JSON.stringify(payload);
      try {
        localStorage.setItem(key, raw);
      } catch (e) {
        // fallback silencioso
      }
      try {
        sessionStorage.setItem(key, raw);
      } catch (e) {
        // sem storage disponível
      }
    },

    resetUiPrefs() {
      const key = this.uiPrefsStorageKey();

      this.iaMetricasDays = 30;
      this.iaChartSeries.aceitos = true;
      this.iaChartSeries.rejeitados = true;
      this.iaChartSeries.pendentes = false;

      try {
        localStorage.removeItem(key);
      } catch (e) {
        // ignora
      }
      try {
        sessionStorage.removeItem(key);
      } catch (e) {
        // ignora
      }

      this.saveUiPrefs();
      this.loadIaMetricas();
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
        this.loadIaMetricas();
      } catch (e) {
        console.error('loadStats:', e);
      }
    },

    async loadIaMetricas() {
      this.iaMetricasLoading = true;
      try {
        const params = new URLSearchParams();
        params.set('days', String(this.iaMetricasDays || 30));
        if (this.iaMetricasCnpj) params.set('cnpj', this.iaMetricasCnpj);
        const r = await fetch(`/api/ia/metricas?${params.toString()}`).then(x => x.json());
        if (r.ok && r.metricas) {
          this.iaMetricas = r.metricas;
        }
        this.saveUiPrefs();
      } catch (e) {
        console.error('loadIaMetricas:', e);
      } finally {
        this.iaMetricasLoading = false;
      }
    },

    iaSerieDias() {
      return Array.isArray(this.iaMetricas?.serie) ? this.iaMetricas.serie : [];
    },

    iaChartActiveFields() {
      const fields = [];
      if (this.iaChartSeries.aceitos) fields.push('aceitos');
      if (this.iaChartSeries.rejeitados) fields.push('rejeitados');
      if (this.iaChartSeries.pendentes) fields.push('pendentes');
      return fields;
    },

    iaChartMaxY() {
      const serie = this.iaSerieDias();
      if (!serie.length) return 1;
      const fields = this.iaChartActiveFields();
      if (!fields.length) return 1;
      const maxVal = Math.max(...serie.map((d) => Math.max(...fields.map((f) => Number(d[f] || 0)))));
      return Math.max(1, maxVal);
    },

    iaChartPath(field) {
      if (!this.iaChartSeries[field]) return '';
      const serie = this.iaSerieDias();
      if (!serie.length) return '';

      const w = 1000;
      const h = 220;
      const left = 40;
      const right = 20;
      const top = 15;
      const bottom = 25;
      const plotW = w - left - right;
      const plotH = h - top - bottom;
      const maxY = this.iaChartMaxY();

      const step = serie.length > 1 ? (plotW / (serie.length - 1)) : 0;
      const points = serie.map((d, i) => {
        const x = left + (step * i);
        const raw = Number(d[field] || 0);
        const y = top + (plotH - ((raw / maxY) * plotH));
        return `${i === 0 ? 'M' : 'L'} ${x.toFixed(2)} ${y.toFixed(2)}`;
      });
      return points.join(' ');
    },

    iaChartPoints(field) {
      if (!this.iaChartSeries[field]) return [];
      const serie = this.iaSerieDias();
      if (!serie.length) return [];

      const w = 1000;
      const h = 220;
      const left = 40;
      const right = 20;
      const top = 15;
      const bottom = 25;
      const plotW = w - left - right;
      const plotH = h - top - bottom;
      const maxY = this.iaChartMaxY();

      const step = serie.length > 1 ? (plotW / (serie.length - 1)) : 0;
      return serie.map((d, i) => {
        const x = left + (step * i);
        const raw = Number(d[field] || 0);
        const y = top + (plotH - ((raw / maxY) * plotH));
        return {
          x: x.toFixed(2),
          y: y.toFixed(2),
          valor: raw,
          dia: d.dia,
        };
      });
    },

    iaChartLabelStart() {
      const serie = this.iaSerieDias();
      if (!serie.length) return '';
      return String(serie[0].dia || '');
    },

    iaChartLabelEnd() {
      const serie = this.iaSerieDias();
      if (!serie.length) return '';
      return String(serie[serie.length - 1].dia || '');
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
      if (!this.processClienteCnpj) {
        this.result = { ok: false, message: 'Selecione um cliente para processar os XMLs.' };
        return;
      }
      if (!this.pastaXml.trim()) return;
      this.processing = true;
      this.result     = null;
      try {
        this.result = await fetch('/api/processar', {
          method:  'POST',
          headers: { 'Content-Type': 'application/json' },
          body:    JSON.stringify({
            pasta_xml: this.pastaXml,
            encoding: this.encoding,
            cliente_cnpj: this.processClienteCnpj || '',
            auto_ai_rules: true,
          }),
        }).then(r => r.json());
        if (this.result.ok) await this.loadStats();
      } catch (e) {
        this.result = { ok: false, message: 'Erro de conexão: ' + e.message };
      } finally {
        this.processing = false;
      }
    },

    async aplicarPastaClienteProcesso() {
      const c = this.clientes.find(x => x.cnpj === this.processClienteCnpj);
      if (c && c.pasta_destino) {
        this.pastaXml = c.pasta_destino;
        return;
      }
      this.pastaXml = '';
      if (this.processClienteCnpj) {
        await this.pickPastaXml();
      }
    },

    async pickPastaXml() {
      this.pickingPastaXml = true;
      try {
        const r = await fetch('/api/utils/pick-folder', { method: 'POST' }).then(r => r.json());
        if (r.ok) this.pastaXml = r.pasta;
      } catch (e) {
        console.error('pickPastaXml:', e);
      } finally {
        this.pickingPastaXml = false;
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
      fd.append('cliente_cnpj', this.processClienteCnpj || '');
      fd.append('auto_ai_rules', 'true');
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
        const clientesSelecionados = this.iaFiltrarPorClientes
          ? this.iaClientesSelecionados
          : [];

        const r = await fetch('/api/ia/sugerir', {
          method:  'POST',
          headers: { 'Content-Type': 'application/json' },
          body:    JSON.stringify({
            itens: this.iaItens,
            model: this.iaModel,
            prompt_usuario: this.iaPromptLivre,
            contexto_usuario: this.iaContextoLivre,
            contexto_cliente_auto: this.iaClienteContextoAuto,
            clientes_cnpj: clientesSelecionados,
          }),
        }).then(r => r.json());

        if (r.ok) {
          // Mark all suggestions as pending
          this.iaSugestoes = r.sugestoes.map(s => ({ ...s, _aceito: false, _rejeitado: false }));
          this.iaModo      = r.modo;
          this.iaAviso     = r.aviso || '';
          if (r.itens_analisados !== undefined) {
            const msgItens = `${r.itens_analisados} item(ns) analisado(s).`;
            this.iaAviso = this.iaAviso ? `${msgItens} ${this.iaAviso}` : msgItens;
          }
        } else {
          this.iaAviso = r.message || 'Erro desconhecido';
        }
      } catch (e) {
        this.iaAviso = 'Erro de conexão: ' + e.message;
      } finally {
        this.iaLoading = false;
      }
    },

    async iaCarregarContextoCliente() {
      if (!this.iaClienteContextCnpj) {
        this.iaAviso = 'Selecione um cliente para carregar contexto.';
        return;
      }
      this.iaClienteContextLoading = true;
      this.iaAviso = '';
      try {
        const r = await fetch(`/api/ia/contexto-cliente/${this.iaClienteContextCnpj}`).then(x => x.json());
        if (!r.ok) {
          this.iaAviso = r.erro || 'Erro ao carregar contexto do cliente.';
          return;
        }
        this.iaClienteContextInfo = r;
        this.iaClienteContextoAuto = r.contexto || '';

        if (!this.iaFiltrarPorClientes) this.iaFiltrarPorClientes = true;
        if (!this.iaClientesSelecionados.includes(this.iaClienteContextCnpj)) {
          this.iaClientesSelecionados = [...this.iaClientesSelecionados, this.iaClienteContextCnpj];
        }
      } catch (e) {
        this.iaAviso = String(e);
      } finally {
        this.iaClienteContextLoading = false;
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
      await this.iaRegistrarFeedback('ia_salvar_regras_ui');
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

    async iaSalvarRegrasEGerarTxt() {
      if (!this.iaClienteContextCnpj) {
        this.iaAviso = 'Selecione um cliente para gerar TXT.';
        return;
      }
      const aceitas = this.iaSugestoes.filter(s => s._aceito);
      this.iaPipelineLoading = true;
      this.iaPipelineResult = null;
      this.iaAviso = '';
      try {
        const r = await fetch('/api/ia/aplicar-gerar', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            cnpj: this.iaClienteContextCnpj,
            sugestoes: aceitas,
            encoding: this.encoding,
          }),
        }).then(x => x.json());

        if (!r.ok) {
          this.iaAviso = r.erro || 'Falha ao aplicar regras e gerar TXT.';
          return;
        }

        this.iaPipelineResult = r.resultado || null;
        await this.iaRegistrarFeedback('ia_aplicar_gerar');
        this.iaSalvoMsg = `${r.regras_adicionadas || 0} regra(s) aplicada(s). TXT gerado com sucesso.`;
        setTimeout(() => this.iaSalvoMsg = '', 5000);
        await this.loadStats();
      } catch (e) {
        this.iaAviso = String(e);
      } finally {
        this.iaPipelineLoading = false;
      }
    },

    async iaGerarRegrasContexto() {
      if (!this.iaClienteContextCnpj) {
        this.iaAviso = 'Selecione e carregue o contexto de um cliente antes de gerar regras.';
        return;
      }
      this.iaGerarRegrasLoading = true;
      this.iaSugestoes = [];
      this.iaModo = null;
      this.iaAviso = '';
      try {
        const r = await fetch('/api/ia/gerar-regras-contexto', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            cnpj: this.iaClienteContextCnpj,
            model: this.iaModel,
            contexto_usuario: this.iaContextoLivre,
            instrucoes_usuario: this.iaPromptLivre,
          }),
        }).then(x => x.json());
        if (!r.ok) {
          this.iaAviso = r.erro || 'Erro ao gerar regras.';
          return;
        }
        this.iaSugestoes = (r.sugestoes || []).map(s => ({ ...s, _aceito: false, _rejeitado: false }));
        this.iaModo = r.modo;
        this.iaAviso = r.aviso || '';
        if (r.itens_analisados !== undefined) {
          const msg = `${r.itens_analisados} amostra(s) de XML analisada(s).`;
          this.iaAviso = this.iaAviso ? `${msg} ${this.iaAviso}` : msg;
        }
        if (!this.iaSugestoes.length) {
          this.iaAviso = (this.iaAviso ? this.iaAviso + ' ' : '') + 'Nenhuma sugestão gerada. Tente adicionar itens manualmente.';
        }
      } catch (e) {
        this.iaAviso = 'Erro de conexão: ' + e.message;
      } finally {
        this.iaGerarRegrasLoading = false;
      }
    },

    async iaGerarPromptClassificacao() {
      if (!this.iaClienteContextCnpj) {
        this.iaAviso = 'Selecione um cliente antes de gerar o prompt.';
        return;
      }
      this.iaGerarPromptLoading = true;
      this.iaAviso = '';
      try {
        const r = await fetch('/api/ia/gerar-prompt-classificacao', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            cnpj: this.iaClienteContextCnpj,
            contexto_usuario: this.iaContextoLivre,
            instrucoes_usuario: this.iaPromptLivre,
          }),
        }).then(x => x.json());

        if (!r.ok) {
          this.iaAviso = r.erro || 'Erro ao gerar prompt.';
          return;
        }
        this.iaGerarPromptTexto = r.prompt_texto || '';
        this.iaGerarPromptCliente = r.cliente || '';
        this.iaGerarPromptNomeArquivo = r.nome_arquivo || 'prompt_classificacao.txt';
        bootstrap.Modal.getOrCreateInstance(document.getElementById('modalPromptClassificacao')).show();
      } catch (e) {
        this.iaAviso = 'Erro de conexão: ' + e.message;
      } finally {
        this.iaGerarPromptLoading = false;
      }
    },

    iaGerarPromptCopiar() {
      if (!this.iaGerarPromptTexto) return;
      navigator.clipboard.writeText(this.iaGerarPromptTexto).then(() => {
        this.iaSalvoMsg = 'Prompt copiado para a área de transferência!';
        setTimeout(() => this.iaSalvoMsg = '', 3000);
      }).catch(() => {
        // fallback para navegadores sem clipboard API
        const el = document.querySelector('#modalPromptClassificacao textarea');
        if (el) { el.select(); document.execCommand('copy'); }
      });
    },

    iaGerarPromptDownloadUrl() {
      if (!this.iaGerarPromptTexto) return '#';
      const blob = new Blob([this.iaGerarPromptTexto], { type: 'text/plain;charset=utf-8' });
      return URL.createObjectURL(blob);
    },

    async iaRegistrarFeedback(origem = 'ui') {
      const cnpj = this.iaClienteContextCnpj || this.processClienteCnpj || '';
      if (!cnpj || !this.iaSugestoes.length) return;

      const decisoes = this.iaSugestoes.map(s => ({
        ...s,
        decisao: s._aceito ? 'aceito' : (s._rejeitado ? 'rejeitado' : 'pendente'),
      }));

      try {
        await fetch('/api/ia/feedback', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            cnpj,
            origem,
            decisoes,
            contexto: {
              modo_ia: this.iaModo,
              model: this.iaModel,
              itens_total: this.iaItens.length,
              sugestoes_total: this.iaSugestoes.length,
              timestamp: new Date().toISOString(),
            },
          }),
        });
      } catch (e) {
        // Nao interrompe fluxo principal quando feedback falha.
      }
    },


    // ════════════════════════════════════════════════════════
    // Clientes
    // ════════════════════════════════════════════════════════

    async loadClientes() {
      try {
        const r = await fetch('/api/clientes').then(r => r.json());
        this.clientes = r.clientes || [];
      } catch (e) {
        console.error('loadClientes:', e);
      }
    },

    clienteFormAbrir(c) {
      this.clienteErr    = '';
      this.certFileNovo  = null;
      this.certSenhaNovo = '';
      if (c) {
        this.clienteForm = {
          id:            c.id,
          cnpj:          c.cnpj,
          razao_social:  c.razao_social || '',
          uf:            c.uf || 'SP',
          municipio:     c.municipio || '',
          cnae_principal_codigo: c.cnae_principal_codigo || '',
          cnae_principal_descricao: c.cnae_principal_descricao || '',
          cnaes_secundarios_texto: Array.isArray(c.cnaes_secundarios)
            ? c.cnaes_secundarios
                .map(x => `${x.codigo || ''}${x.descricao ? ' - ' + x.descricao : ''}`.trim())
                .filter(Boolean)
                .join('\n')
            : '',
          tp_amb:        c.tp_amb || '1',
          pasta_destino: c.pasta_destino || '',
          ativo:         c.ativo !== false,
        };
      } else {
        this.clienteForm = {
          id: null,
          cnpj: '',
          razao_social: '',
          uf: 'SP',
          municipio: '',
          cnae_principal_codigo: '',
          cnae_principal_descricao: '',
          cnaes_secundarios_texto: '',
          tp_amb: '1',
          pasta_destino: '',
          ativo: true,
        };
      }
      const modal = bootstrap.Modal.getOrCreateInstance(document.getElementById('modalCliente'));
      modal.show();
    },

    async pickFolder() {
      this.pickingFolder = true;
      try {
        const r = await fetch('/api/utils/pick-folder', { method: 'POST' }).then(r => r.json());
        if (r.ok) this.clienteForm.pasta_destino = r.pasta;
        else if (r.erro && r.erro !== 'Seleção cancelada.') this.clienteErr = r.erro;
      } catch (e) {
        console.error('pickFolder:', e);
      } finally {
        this.pickingFolder = false;
      }
    },

    async saveCliente() {
      this.clienteErr    = '';
      this.clienteSaving = true;
      const cnpj = this.clienteForm.cnpj.replace(/\D/g, '');
      try {
        const isEdit = !!this.clienteForm.id;
        const url    = isEdit ? `/api/clientes/${cnpj}` : '/api/clientes';
        const method = isEdit ? 'PUT' : 'POST';
        const cnaes_secundarios = (this.clienteForm.cnaes_secundarios_texto || '')
          .split('\n')
          .map(l => l.trim())
          .filter(Boolean)
          .map(l => {
            const partes = l.split(' - ');
            const codigo = (partes.shift() || '').trim();
            const descricao = partes.join(' - ').trim();
            return { codigo, descricao };
          });

        const body = {
          ...this.clienteForm,
          cnpj,
          cnaes_secundarios,
        };
        const r      = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        const data   = await r.json();
        if (!data.ok) { this.clienteErr = data.erro || 'Erro ao salvar.'; return; }

        // Se selecionou um certificado, faz o upload junto
        if (this.certFileNovo) {
          const fd = new FormData();
          fd.append('cert',  this.certFileNovo);
          fd.append('senha', this.certSenhaNovo);
          const rc = await fetch(`/api/clientes/${cnpj}/cert`, { method: 'POST', body: fd });
          const dc = await rc.json();
          if (!dc.ok) { this.clienteErr = `Cliente salvo, mas erro no certificado: ${dc.erro}`; await this.loadClientes(); return; }
        }

        await this.loadClientes();
        bootstrap.Modal.getInstance(document.getElementById('modalCliente'))?.hide();
      } catch (e) {
        this.clienteErr = String(e);
      } finally {
        this.clienteSaving = false;
      }
    },

    importModalAbrir() {
      this.importBasePath   = '';
      this.importPickLoading = false;
      this.importScanning   = false;
      this.importApplying   = false;
      this.importCandidates = [];
      this.importWarnings   = [];
      this.importBaseUsed   = '';
      this.importErr        = '';
      this.importInfo       = '';
      this.importCertificados = true;
      this.importUpdateExistingCerts = true;
      this.importUseSubfolder = true;
      this.importSubfolder  = 'XML/NF-e';
      const modal = bootstrap.Modal.getOrCreateInstance(document.getElementById('modalImportClientes'));
      modal.show();
    },

    async importPickBasePath() {
      this.importPickLoading = true;
      try {
        const r = await fetch('/api/utils/pick-folder', { method: 'POST' }).then(x => x.json());
        if (r.ok) this.importBasePath = r.pasta;
      } catch (e) {
        this.importErr = String(e);
      } finally {
        this.importPickLoading = false;
      }
    },

    async importScanClientes() {
      if (!this.importBasePath.trim()) return;
      this.importErr = '';
      this.importInfo = '';
      this.importWarnings = [];
      this.importCandidates = [];
      this.importScanning = true;
      try {
        const r = await fetch('/api/clientes/importar/scan', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ base_path: this.importBasePath }),
        }).then(x => x.json());

        if (!r.ok) {
          this.importErr = r.erro || 'Erro ao varrer pastas.';
          return;
        }

        this.importCandidates = (r.clientes || []).map(c => ({ ...c }));
        this.importWarnings = r.avisos || [];
        this.importBaseUsed = r.base_utilizada || '';
        this.importInfo = `${this.importCandidates.length} cliente(s) encontrado(s).`;
      } catch (e) {
        this.importErr = String(e);
      } finally {
        this.importScanning = false;
      }
    },

    importToggleAllCandidatos(v) {
      this.importCandidates.forEach(c => {
        if (!c.ja_cadastrado) c.selecionado = v;
      });
    },

    async importAplicarClientes() {
      const selecionadosNovos = this.importCandidates.filter(c => c.selecionado && !c.ja_cadastrado);
      const existentesParaAtualizar = this.importUpdateExistingCerts
        ? this.importCandidates.filter(c => c.ja_cadastrado && c.cert_encontrado)
        : [];
      const candidatosEnvio = [...selecionadosNovos, ...existentesParaAtualizar];

      if (!candidatosEnvio.length) {
        this.importErr = 'Nenhum cliente novo selecionado ou certificado existente para atualizar.';
        return;
      }

      this.importApplying = true;
      this.importErr = '';
      try {
        const r = await fetch('/api/clientes/importar/aplicar', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            clientes: candidatosEnvio,
            importar_certificados: this.importCertificados,
            atualizar_certificados_existentes: this.importUpdateExistingCerts,
            usar_subpasta_destino: this.importUseSubfolder,
            subpasta_destino: this.importSubfolder,
          }),
        }).then(x => x.json());

        if (!r.ok) {
          this.importErr = r.erro || 'Erro ao importar clientes.';
          return;
        }

        const ignorados = (r.ignorados || []).length;
        const certs = (r.cert_importados || 0);
        const certsAtualizados = (r.cert_atualizados || 0);
        this.importInfo = `${r.criados || 0} cliente(s) importado(s). ${ignorados} ignorado(s). Certificados importados: ${certs}. Certificados atualizados em cadastrados: ${certsAtualizados}.`;
        if ((r.cert_falhas || []).length > 0) {
          this.importWarnings = [
            ...this.importWarnings,
            ...r.cert_falhas.map(f => `${f.cnpj}: falha ao copiar certificado (${f.erro}).`),
          ];
        }
        await this.loadClientes();
        this.importCandidates = this.importCandidates.map(c => {
          if (selecionadosNovos.some(s => s.cnpj === c.cnpj)) {
            return { ...c, selecionado: false, ja_cadastrado: true };
          }
          return c;
        });
      } catch (e) {
        this.importErr = String(e);
      } finally {
        this.importApplying = false;
      }
    },

    async deleteCliente(cnpj) {
      if (!confirm(`Remover cliente ${cnpj}?`)) return;
      await fetch(`/api/clientes/${cnpj}`, { method: 'DELETE' });
      await this.loadClientes();
    },

    async limparTodosClientes() {
      if (!confirm('ATENCAO: isso vai apagar todos os clientes cadastrados. Deseja continuar?')) return;
      if (!confirm('Confirme novamente para limpar toda a tabela de clientes.')) return;
      try {
        const r = await fetch('/api/clientes/limpar', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ confirmar: true }),
        }).then(x => x.json());

        if (!r.ok) {
          alert(r.erro || 'Falha ao limpar clientes.');
          return;
        }

        this.iaClientesSelecionados = [];
        this.iaClienteContextCnpj = '';
        this.iaClienteContextInfo = null;
        this.iaClienteContextoAuto = '';
        await this.loadClientes();
        alert('Tabela de clientes limpa com sucesso.');
      } catch (e) {
        alert(String(e));
      }
    },

    // ── Certificado ──────────────────────────────────────────

    certModalAbrir(c) {
      this.certCnpj   = c.cnpj;
      this.certFile   = null;
      this.certSenha  = '';
      this.certErr    = '';
      this.certOkMsg  = '';
      this.certInfo   = null;
      this.certTemCert = !!c.cert_path;
      const modal = bootstrap.Modal.getOrCreateInstance(document.getElementById('modalCert'));
      modal.show();
    },

    async uploadCert() {
      if (!this.certFile) return;
      this.certErr    = '';
      this.certOkMsg  = '';
      this.certSaving = true;
      try {
        const fd = new FormData();
        fd.append('cert',  this.certFile);
        fd.append('senha', this.certSenha);
        const r    = await fetch(`/api/clientes/${this.certCnpj}/cert`, { method: 'POST', body: fd });
        const data = await r.json();
        if (!data.ok) { this.certErr = data.erro || 'Erro ao enviar certificado.'; return; }
        this.certInfo    = { titular: data.titular, valido_ate: data.valido_ate, expirado: data.expirado };
        this.certTemCert = true;
        this.certOkMsg   = `Certificado carregado. Válido até ${data.valido_ate}.`;
        this.certFile    = null;
        await this.loadClientes();
      } catch (e) {
        this.certErr = String(e);
      } finally {
        this.certSaving = false;
      }
    },

    async deleteCert() {
      if (!confirm('Remover o certificado digital deste cliente?')) return;
      await fetch(`/api/clientes/${this.certCnpj}/cert`, { method: 'DELETE' });
      this.certTemCert = false;
      this.certOkMsg   = 'Certificado removido.';
      await this.loadClientes();
    },

    // ── Baixar NF-e do SEFAZ ─────────────────────────────────

    baixarModalAbrir(c) {
      this.baixarCnpj   = c.cnpj;
      this.baixarSenha  = '';
      this.baixarModo   = 'continuar';
      this.baixarMesAno = '';
      this.baixarCooldownUntil = String((c && c.sefaz_cooldown_until) || '').trim();
      this.baixarResult = null;
      const pre = this.selectedCooldownPreview();
      if (pre) {
        this.baixarResult = pre;
      }
      this.baixandoXml  = false;
      const modal = bootstrap.Modal.getOrCreateInstance(document.getElementById('modalBaixar'));
      modal.show();
    },

    async baixarXml() {
      this.baixarResult = null;
      this.baixandoXml  = true;
      try {
        const payload = { cert_senha: this.baixarSenha };
        if (this.baixarModo === 'mes') {
          payload.mes_ano = this.baixarMesAno;
        }
        const r    = await fetch(`/api/clientes/${this.baixarCnpj}/baixar`, {
          method:  'POST',
          headers: { 'Content-Type': 'application/json' },
          body:    JSON.stringify(payload),
        });
        this.baixarResult = await r.json();
        if (this.baixarResult && this.baixarResult.cooldown_until) {
          this.baixarCooldownUntil = String(this.baixarResult.cooldown_until || '').trim();
        } else {
          this.baixarCooldownUntil = '';
        }
        await this.loadClientes();
      } catch (e) {
        this.baixarResult = { ok: false, erros: [String(e)] };
      } finally {
        this.baixandoXml = false;
      }
    },

    _cooldownInfoFromIso(isoValue) {
      const raw = String(isoValue || '').trim();
      if (!raw) return { active: false, iso: '', remaining: 0 };
      const dt = new Date(raw);
      if (Number.isNaN(dt.getTime())) return { active: false, iso: raw, remaining: 0 };
      const diffMs = dt.getTime() - Date.now();
      if (diffMs <= 0) return { active: false, iso: raw, remaining: 0 };
      const remaining = Math.max(1, Math.ceil(diffMs / 60000));
      return { active: true, iso: raw, remaining };
    },

    selectedCooldownPreview() {
      const info = this._cooldownInfoFromIso(this.baixarCooldownUntil);
      if (!info.active) return null;
      return {
        ok: false,
        cooldown: true,
        cooldown_until: info.iso,
        cooldown_remaining_minutes: info.remaining,
        notas_baixadas: 0,
        erros: [
          `Consulta temporariamente bloqueada para este CNPJ. Tente novamente em aproximadamente ${info.remaining} minuto(s).`,
        ],
        avisos: [],
        arquivos: [],
      };
    },

    selectedCooldownActive() {
      return this._cooldownInfoFromIso(this.baixarCooldownUntil).active;
    },

    selectedCooldownRemainingText() {
      const info = this._cooldownInfoFromIso(this.baixarCooldownUntil);
      if (!info.active) return '';
      return `${info.remaining} minuto(s)`;
    },

    formatCooldownUntil(isoValue) {
      const raw = String(isoValue || '').trim();
      if (!raw) return '';
      const dt = new Date(raw);
      if (Number.isNaN(dt.getTime())) return raw;
      return dt.toLocaleString('pt-BR');
    },

    cooldownRemainingText(result) {
      const minutos = Number((result && result.cooldown_remaining_minutes) || 0);
      if (!Number.isFinite(minutos) || minutos <= 0) return '';
      return `${minutos} minuto(s)`;
    },

    baixarLoteModalAbrir() {
      this.baixarLoteSenha = '';
      this.baixarLoteResult = null;
      this.baixandoXmlLote = false;
      this.baixarLoteModo = 'continuar';
      this.baixarLoteMesAno = '';
      const modalEl = document.getElementById('modalBaixarLote');
      const modal = bootstrap.Modal.getOrCreateInstance(modalEl);
      // Garante que fechar o modal sempre libera estado visual de processamento.
      modalEl.addEventListener('hidden.bs.modal', () => {
        this.baixandoXmlLote = false;
      }, { once: true });
      modal.show();
    },

    async baixarXmlLote() {
      if (this.baixandoXmlLote) return;
      this.baixandoXmlLote = true;
      this.baixarLoteResult = null;
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(), this.baixarLoteTimeoutMs);
      try {
        const resp = await fetch('/api/clientes/baixar-lote', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          signal: controller.signal,
          body: JSON.stringify({
            cert_senha: this.baixarLoteSenha,
            apenas_ativos: true,
            mes_ano: this.baixarLoteModo === 'mes' ? this.baixarLoteMesAno : '',
          }),
        });

        let r = null;
        const contentType = resp.headers.get('content-type') || '';
        if (contentType.includes('application/json')) {
          r = await resp.json();
        } else {
          const txt = await resp.text();
          r = { ok: false, erro: txt || `Resposta inesperada (HTTP ${resp.status}).`, processados: 0, resultados: [] };
        }

        if (!resp.ok && (!r || typeof r !== 'object')) {
          r = { ok: false, erro: `Falha HTTP ${resp.status}`, processados: 0, resultados: [] };
        }

        this.baixarLoteResult = r;
        if (r && (r.processados || 0) > 0) {
          await this.loadClientes();
        }
      } catch (e) {
        const msg = (e && e.name === 'AbortError')
          ? 'Tempo limite excedido no lote. O botão foi liberado; verifique os logs e tente novamente.'
          : String(e);
        this.baixarLoteResult = { ok: false, erro: msg, processados: 0, resultados: [] };
      } finally {
        clearTimeout(timeoutId);
        this.baixandoXmlLote = false;
      }
    },

    pastaLabel(pasta) {
      const labels = {
        nfe: 'NF-e completas',
        resumo_nfe: 'Resumos de NF-e',
        evento_resumo: 'Eventos (resumo)',
        evento_processo: 'Eventos (processo completo)',
        outros: 'Outros documentos',
      };
      return labels[pasta] || pasta || 'Sem pasta';
    },

    arquivosBaixadosPorPasta() {
      const arquivos = (this.baixarResult && this.baixarResult.arquivos) || [];
      const grupos = {};
      for (const f of arquivos) {
        const partes = String(f).split('/').filter(Boolean);
        const pasta = partes.length >= 2 ? partes[partes.length - 2] : 'outros';
        if (!grupos[pasta]) grupos[pasta] = [];
        grupos[pasta].push(f);
      }

      const ordem = ['nfe', 'resumo_nfe', 'evento_resumo', 'evento_processo', 'outros'];
      const saida = [];

      for (const pasta of ordem) {
        if (grupos[pasta] && grupos[pasta].length) {
          saida.push({ pasta, label: this.pastaLabel(pasta), arquivos: grupos[pasta] });
          delete grupos[pasta];
        }
      }

      for (const pasta of Object.keys(grupos).sort()) {
        saida.push({ pasta, label: this.pastaLabel(pasta), arquivos: grupos[pasta] });
      }

      return saida;
    },

    // ════════════════════════════════════════════════════════
    // Navigation
    // ════════════════════════════════════════════════════════

    setPage(p) {
      if (!this.authUser) return;
      this.page = p;
      if (p === 'regras') this.loadRules();
      if (p === 'ia') {
        this.loadIaStatus();
        this.loadClientes();
        this._carregarItensIa();
      }
      if (p === 'clientes') this.loadClientes();
      if (p === 'processar') {
        this.loadClientes().then(() => {
          if (!this.processClienteCnpj && this.clientes.length === 1) {
            this.processClienteCnpj = this.clientes[0].cnpj;
            return this.aplicarPastaClienteProcesso();
          }
          return null;
        });
      }
    },

    setTab(t) {
      this.tab = t;
      if (t === 'json' && this.rules) this.syncRawJson();
    },
  };
}
